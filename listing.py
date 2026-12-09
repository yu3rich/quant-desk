# -*- coding: utf-8 -*-
"""
QuantDesk · point-in-time 上市名单（as-of universe）

为什么需要它：
  旧口径的股票池是「今天还在交易的全 A」，把历史上退市 / 被借壳的票整体排除在外。
  用它回放历史（review.scorecard）等于只挑活到今天的样本，回放超额会系统性偏乐观
  —— 这就是幸存者偏差。vnpy 用「指数成分历史 + 成分起止区间」解决同一件事，
  这里用交易所级别的上市/退市日期做到同一目的，且不依赖指数成分（A 股指数成分
  历史不容易免费拿全）。

数据来源：baostock `query_stock_basic`（一次请求返回全量 9000+ 行，无需登录额度）
  字段：code / code_name / ipoDate / outDate / type / status
  type='1' 为股票，status='1' 在市、'0' 退市；outDate 为空表示尚未退市。

对外：
  sync(force)            刷新名单（当日缓存，force 强制）
  info(code)             单只的 ipo/out/status
  alive(code, date)      某只票在 date 当天是否在市（ipo <= date < out）
  as_of(date)            某一天在市的全集
  delisted()             已退市清单
  coverage()             退市股里有多少只本地有行情（决定回放能否真的纳入）
  prewarm_delisted()     后台补退市股行情
  window(codes)          批量给出 (ipo, out)，供回放做向量化过滤

纪律：这里的日期一律是交易所口径的自然日；比较时用 ISO 字符串，避免时区问题。
"""
from __future__ import annotations

import contextlib
import csv
import datetime as dt
import io
import json
import threading
import time
from pathlib import Path

from paths import BASE, DATA
DATA.mkdir(parents=True, exist_ok=True)
LISTING_PATH = DATA / "listing.csv"
FIELDS = ["code", "name", "ipo_date", "out_date", "status", "type", "market", "updated"]

_LOCK = threading.Lock()
_CACHE: dict = {"key": None, "rows": {}}          # 文件 mtime → 解析结果
_SYNC = {"running": False, "message": "", "at": ""}
_PREWARM = {"running": False, "done": 0, "total": 0, "ok": 0, "fail": 0,
            "last": "", "message": "未开始", "stop": False}
_PRE_LOCK = threading.Lock()


def _today() -> str:
    return dt.date.today().isoformat()


def _fresh(upd: str) -> bool:
    """名单是否到齐按交易日算，不按自然日。

    周末 / 长假名单停在最近一个交易日是正常的；用 ``updated == 今天`` 会天天
    误报「名单不新」，还会让 sync() 在周末重复拉一遍全量名单。日历不可用时
    才退回自然日判断（宁可多提示一次，也不假装最新）。
    """
    day = str(upd or "")[:10].replace("-", "")
    if not day:
        return False
    try:
        import pipeline
        exp = pipeline._expected_day()
        if exp:
            lag = pipeline._trade_lag(day, exp)
            if lag is not None:
                return lag == 0
    except Exception:
        pass
    return str(upd)[:10] == _today()


# --------------------------------------------------------------------------
# 读写
# --------------------------------------------------------------------------

def _read_raw() -> list[dict]:
    if not LISTING_PATH.exists():
        return []
    try:
        with LISTING_PATH.open("r", encoding="utf-8-sig", newline="") as f:
            return [r for r in csv.DictReader(f) if r.get("code")]
    except Exception:
        return []


def _write_raw(rows: list[dict]):
    tmp = LISTING_PATH.with_suffix(".csv.tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in FIELDS})
    tmp.replace(LISTING_PATH)


def _rows() -> dict[str, dict]:
    """code → 行；按文件 mtime 缓存，回放时要按日期查上万次，不能每次都读盘。"""
    try:
        mt = LISTING_PATH.stat().st_mtime if LISTING_PATH.exists() else 0
    except Exception:
        mt = 0
    if _CACHE["key"] == mt and _CACHE["rows"]:
        return _CACHE["rows"]
    out = {}
    for r in _read_raw():
        c = str(r.get("code") or "").zfill(6)
        out[c] = r
    _CACHE.update(key=mt, rows=out)
    return out


def info(code: str) -> dict:
    return _rows().get(str(code).zfill(6)) or {}


def _canon_date(v) -> str:
    s = str(v or "").strip()[:10]
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        return s
    if len(s) == 8 and s.isdigit():                       # 20240131
        return "%s-%s-%s" % (s[:4], s[4:6], s[6:8])
    return ""


# --------------------------------------------------------------------------
# 同步
# --------------------------------------------------------------------------

def status() -> dict:
    rows = _rows()
    listed = sum(1 for r in rows.values() if str(r.get("status")) == "1")
    out = sorted((r for r in rows.values() if str(r.get("status")) != "1"),
                 key=lambda r: str(r.get("out_date") or ""))
    upd = ""
    try:
        upd = str(next(iter(rows.values())).get("updated") or "") if rows else ""
    except Exception:
        pass
    return {"ok": True, "total": len(rows), "listed": listed,
            "delisted": len(out), "updated": upd,
            "fresh": _fresh(upd),
            "file": str(LISTING_PATH),
            "sync": {k: v for k, v in _SYNC.items()},
            "prewarm": {k: v for k, v in _PREWARM.items() if k != "stop"}}


def _fetch_baostock() -> list[dict]:
    """一次请求拿全量名单。baostock 的 query_stock_basic 不传 code 时返回所有证券。"""
    import universe
    import baostock as bs
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        lg = bs.login()
    if lg.error_code != "0":
        raise RuntimeError("baostock 登录失败：%s" % lg.error_msg)
    try:
        rs = bs.query_stock_basic()
        if rs.error_code != "0":
            raise RuntimeError("query_stock_basic 失败：%s" % rs.error_msg)
        got = []
        while rs.next():
            r = rs.get_row_data()
            if len(r) < 6:
                continue
            full, name, ipo, out, typ, st = r[0], r[1], r[2], r[3], r[4], r[5]
            if str(typ) != "1":                    # 只要股票：剔除指数/ETF/可转债
                continue
            code = str(full).split(".")[-1]
            if len(code) != 6 or not code.isdigit():
                continue
            mk = universe.market_of(code)
            if mk == "其他":                        # B 股等不在研究范围内
                continue
            got.append({"code": code, "name": str(name or code).strip().replace(" ", ""),
                        "ipo_date": _canon_date(ipo), "out_date": _canon_date(out),
                        "status": "1" if str(st) == "1" else "0",
                        "type": str(typ), "market": mk, "updated": _today()})
        return got
    finally:
        with contextlib.redirect_stdout(buf):
            bs.logout()


def sync(force: bool = False) -> dict:
    """刷新上市名单。当日已同步且非 force 时直接返回缓存。"""
    st = status()
    if not force and st["fresh"] and st["total"] > 3000:
        return {**st, "skipped": True, "message": "今日已同步"}
    with _LOCK:
        _SYNC.update(running=True, message="正在拉取上市名单…")
        try:
            rows = _fetch_baostock()
            if len(rows) < 3000:
                _SYNC.update(running=False, message="名单不完整（%d 行），保留旧文件" % len(rows))
                return {**status(), "ok": False,
                        "error": "名单不完整（仅 %d 行），已保留旧文件" % len(rows)}
            # 手工修正优先：本地已有的 out_date 若与 baostock 不同，以已有非空值为准
            # （baostock 偶有延迟，退市当天仍返回 status=1），避免「退市了还当在市」。
            old = _rows()
            for r in rows:
                o = old.get(r["code"]) or {}
                if not r["out_date"] and o.get("out_date"):
                    r["out_date"] = o["out_date"]
                    r["status"] = "0"
            rows.sort(key=lambda x: x["code"])
            _write_raw(rows)
            _CACHE.update(key=None, rows={})
            n_out = sum(1 for r in rows if r["status"] != "1")
            _SYNC.update(running=False, at=time.strftime("%Y-%m-%d %H:%M:%S"),
                         message="完成：在市 %d 只，退市 %d 只" % (len(rows) - n_out, n_out))
            return {**status(), "ok": True,
                    "message": "已同步 %d 只（退市 %d 只）" % (len(rows), n_out)}
        except Exception as e:                     # noqa: BLE001
            _SYNC.update(running=False, message="失败：%s" % str(e)[:160])
            return {**status(), "ok": False, "error": str(e)[:200]}


def sync_async(force: bool = True) -> dict:
    if _SYNC.get("running"):
        return {"ok": True, "started": False, "message": "同步正在进行中"}
    threading.Thread(target=sync, kwargs={"force": force}, daemon=True,
                     name="listing-sync").start()
    return {"ok": True, "started": True, "message": "后台同步已启动"}


# --------------------------------------------------------------------------
# as-of 查询
# --------------------------------------------------------------------------

def alive(code: str, date: str) -> bool:
    """某只票在 date 当天是否在市。名单里没有的代码一律放行（未知不误杀）。"""
    r = info(code)
    if not r:
        return True
    d = str(date)[:10]
    ipo = str(r.get("ipo_date") or "")[:10]
    out = str(r.get("out_date") or "")[:10]
    if ipo and d < ipo:
        return False
    if out and d >= out:
        return False
    return True


def as_of(date: str) -> set[str]:
    d = str(date)[:10]
    return {c for c in _rows() if alive(c, d)}


def window(code: str) -> tuple[str, str]:
    """(上市日, 退市日)；未退市的 out 为空串。"""
    r = info(code)
    return str(r.get("ipo_date") or "")[:10], str(r.get("out_date") or "")[:10]


def windows(codes: list[str]) -> dict[str, tuple[str, str]]:
    return {c: window(c) for c in codes}


def delisted() -> list[dict]:
    rows = [r for r in _rows().values() if str(r.get("status")) != "1"]
    rows.sort(key=lambda r: str(r.get("out_date") or ""), reverse=True)
    return rows


# --------------------------------------------------------------------------
# 回放窗口需要往前多久（决定退市股覆盖率的「分母」）
# --------------------------------------------------------------------------

# 自然日 / 交易日。250 交易日 ≈ 365 自然日，含长假与春节。只在交易日历不可用时兜底。
CAL_PER_TRADE = 1.46
# 回放的默认形状，与 review.walk_forward 的签名保持一致。参数一变这里会自己跟着变。
WF_DEFAULT = {"train_days": 250, "test_days": 60, "step": 60,
              "windows": 5, "horizon": 10}
DLIST_LEDGER = DATA / "screen" / "walk_forward.json"


def _last_wf_params() -> dict:
    """上一次真跑过的样本外参数。读不到就用默认值，绝不假装知道。

    这里只吞「文件不在 / 存的是半截 JSON」这类环境问题。**不要写成
    `except Exception`**：第一版就是这么写的，而 ``json`` 压根没 import，
    NameError 被一起吞了 —— 于是明明有验收记录，界面却一直显示「默认参数」，
    数字碰巧一样，谁也发现不了。
    """
    try:
        if not DLIST_LEDGER.exists():
            return {}
        d = json.loads(DLIST_LEDGER.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    p = d.get("params") if isinstance(d, dict) else None
    return dict(p) if isinstance(p, dict) else {}


def lookback(params: dict | None = None) -> dict:
    """回放要往前多少交易日 / 落到哪一天。

    「近两年」是个拍出来的数。默认参数（250 训练 + 5×60 测试 + 10 日标签 +
    12 日 embargo ≈ 332 个交易日）刚好落进两年，于是「近两年退市股已全部有
    行情」听起来能收工；但把窗口开到 8 段就是 250 + 8×60 + 22 ≈ 752 个交易日，
    两年远远不够，而界面上那句话一个字都不会变 —— 这种「数字没变但含义变了」
    最容易被当成已验收。

    所以分母从参数算：优先用本地存档里**上一次真跑过**的 params，
    没有才退回默认值，并在 detail 里写明用的是哪一套。
    """
    src = "最近一次样本外验收的参数"
    p = {**WF_DEFAULT, **(params or {})}
    if not params:
        last = _last_wf_params()
        if last:
            p = {**WF_DEFAULT, **{k: last[k] for k in WF_DEFAULT if k in last}}
        else:
            src = "默认参数（本地还没有样本外验收记录）"
    try:
        train = int(p.get("train_days") or 0)
        test = int(p.get("test_days") or 0)
        step = int(p.get("step") or test or 0)
        win = int(p.get("windows") or 0)
        hz = int(p.get("horizon") or 0)
    except Exception:
        train, test, step, win, hz = (WF_DEFAULT[k] for k in
                                      ("train_days", "test_days", "step",
                                       "windows", "horizon"))
    step = max(10, step or test)
    # embargo = horizon + 2（训练集最后一期的标签必须在测试期开始前兑现），
    # 再留 5 个交易日的余量：截面因子本身还要 warmup（60 日动量、20 日均线）
    trade_days = max(60, train + win * step + hz + 2 + 5)
    from_cal = ""
    how = "按 %.2f 自然日/交易日估算" % CAL_PER_TRADE
    try:
        import pipeline
        days = pipeline._market_days()
        if days and len(days) > trade_days:
            from_cal = "%s-%s-%s" % (days[-trade_days][:4], days[-trade_days][4:6],
                                     days[-trade_days][6:8])
            how = "按交易所交易日历倒数"
    except Exception:
        pass
    if not from_cal:
        from_cal = (dt.date.today() -
                    dt.timedelta(days=int(trade_days * CAL_PER_TRADE))).isoformat()
    return {"trade_days": trade_days, "from": from_cal, "how": how, "source": src,
            "detail": "训练 %d + %d 段×%d 测试 + %d 日标签 + embargo/预热 = %d 个交易日"
                      % (train, win, step, hz, trade_days)}


def coverage(need: dict | None = None) -> dict:
    """退市股里有多少只本地有行情 —— 回放能不能真的把它们算进来，取决于这个数。

    这里给两套口径，用途完全不同：
      · 全量（total / cached）—— 344 只退市股里本地有多少只，看着只有 20%
      · 窗口内（need_*）—— **落在回放窗口里的**退市股有多少只有行情

    只有后者能回答「回放会不会漏掉退市股」。老票（2009 年退市）本地没有行情
    完全不影响 2025 年的回放，但把 70/344 摆在一张卡片上，会让人以为数据烂了，
    或者反过来 —— 以为「近两年补齐了」就万事大吉，而实际窗口开到 8 段时两年
    根本不够。所以分母必须从参数算（见 ``lookback()``），不能写死。
    """
    import store
    cached = set(store.cached_codes())
    out = delisted()
    need = need or lookback()
    start = str(need.get("from") or "")[:10]

    def _in_window(r):
        # 退市日落在窗口起点之后 —— 这只票在回放区间里活着过，本地必须有权重
        return not start or str(r.get("out_date") or "")[:10] >= start

    have = [r for r in out if r["code"] in cached]
    miss = [r for r in out if r["code"] not in cached]
    win = [r for r in out if _in_window(r)]
    win_have = [r for r in win if r["code"] in cached]
    win_miss = [r for r in win if r["code"] not in cached]
    return {"ok": True, "total": len(out), "cached": len(have),
            "missing": len(miss), "cover": round(len(have) / len(out), 4) if out else None,
            "need": need, "need_from": start,
            "need_total": len(win), "need_cached": len(win_have),
            "need_missing": len(win_miss),
            "need_cover": round(len(win_have) / len(win), 4) if win else None,
            # 兼容旧字段：前端曾经只认「近两年」这个死写死的窗口
            "recent_2y": len(win), "recent_cached": len(win_have),
            "recent_missing": len(win_miss),
            "missing_sample": [{"code": r["code"], "name": r.get("name"),
                                "out_date": r.get("out_date")} for r in win_miss[:30]
                               or miss[:30]]}



# --------------------------------------------------------------------------
# 退市股行情补全（串行、可停）
# --------------------------------------------------------------------------

def prewarm_status() -> dict:
    return {"ok": True, **{k: v for k, v in _PREWARM.items() if k != "stop"},
            "coverage": coverage()}


def _prewarm_worker(codes: list[str]):
    import bulkdata
    import contextlib as _ctx
    import io as _io
    import store
    cfg = bulkdata._cfg()
    raw = str(cfg.get("cache_start", "20180101")).replace("-", "")
    cache_start = "%s-%s-%s" % (raw[:4], raw[4:6], raw[6:8])
    end = _today()
    _PREWARM.update(running=True, done=0, total=len(codes), ok=0, fail=0,
                    last="", stop=False, message="正在补退市股行情")
    buf = _io.StringIO()
    bs = None
    try:
        import baostock
        with _ctx.redirect_stdout(buf):
            lg = baostock.login()
        if lg.error_code != "0":
            _PREWARM.update(message="baostock 登录失败：%s" % lg.error_msg)
            return
        bs = baostock
        for c in codes:
            if _PREWARM["stop"]:
                _PREWARM.update(message="已手动停止")
                break
            try:
                res, n, err = bulkdata._process_hs(bs, c, "full", cache_start, end)
                if res == "ok":
                    _PREWARM["ok"] += 1
                else:
                    _PREWARM["fail"] += 1
            except Exception:
                _PREWARM["fail"] += 1
            _PREWARM["done"] += 1
            _PREWARM["last"] = c
            time.sleep(0.12)
        else:
            _PREWARM.update(message="本批完成")
    finally:
        if bs is not None:
            with _ctx.redirect_stdout(buf):
                bs.logout()
        _PREWARM["running"] = False
        try:
            store.log("listing", "退市股行情补全结束：成功 %d / 失败 %d / 共 %d" %
                      (_PREWARM["ok"], _PREWARM["fail"], _PREWARM["total"]),
                      level="info", act="prewarm")
        except Exception:
            pass


def prewarm_delisted(limit: int = 0) -> dict:
    """给缺行情的退市股补历史 K 线。没有它们，as-of 过滤只是一句口号。

    排序按「回放窗口」而不是死写的两年：窗口内的先补（不补就会漏），
    窗口外的后补（补了也只是让全量覆盖率好看）。
    """
    if _PREWARM["running"]:
        return {**prewarm_status(), "message": "补全正在进行中"}
    import store
    cached = set(store.cached_codes())
    need = lookback()
    start = str(need.get("from") or "")[:10]
    todo = [r["code"] for r in delisted() if r["code"] not in cached]
    win = [c for c in todo if str(info(c).get("out_date") or "")[:10] >= start]
    old = [c for c in todo if c not in set(win)]
    todo = win + old
    if limit:
        todo = todo[:int(limit)]
    if not todo:
        return {**prewarm_status(), "started": 0,
                "message": "退市股行情已全部补齐" if not delisted() else "没有待补的退市股"}
    threading.Thread(target=_prewarm_worker, args=(todo,), daemon=True,
                     name="listing-prewarm").start()
    return {"ok": True, "started": len(todo),
            "message": "后台补全已启动：%d 只（窗口内 %d 只先补，窗口起点 %s）"
                       % (len(todo), len(win), start)}


def prewarm_stop() -> dict:
    _PREWARM["stop"] = True
    return {"ok": True, "message": "已发送停止信号，当前这只跑完就停"}
