# -*- coding: utf-8 -*-
"""
spot.py — 全市场实时快照（腾讯批量行情，绕开东财 push2 限流）

为什么单独一层：
  - 东财 push2 对批量请求会限流（已实测触发），而名单/复权行情都一度依赖它
  - 腾讯 qt.gtimg.cn 支持一次批量查询多只，单只返回 现价/涨跌幅/开高低/成交额/换手率
  - 结果落 data/spot.csv，供「全 A 股名单」叠加最新价，不改变历史缓存的复权口径

对外：
  refresh(codes=None)   批量刷新并落盘，返回 {ok,count,updated}
  load()                读取最近一次快照 {code: {...}}
  status()              快照时间 / 条数 / 是否新鲜
"""
from __future__ import annotations

import concurrent.futures as cf
import csv
import datetime as dt
import json
import os
import time
from pathlib import Path

from paths import BASE, DATA
DATA.mkdir(parents=True, exist_ok=True)
SPOT_CSV = DATA / "spot.csv"
SPOT_META = DATA / "spot.json"
UNIVERSE = DATA / "universe.csv"
# prev_close 必须落盘：_fetch_chunk 一直在抓腾讯的字段 4（真实昨收），但早先没有
# 写进 FIELDS，于是 load() 读回来永远是空。它有两个用途：把快照价换算到后复权口径
# （见 real_close_of），以及判断「这份快照是不是当天的」。缺了它换算会静默回退，
# 页面上只表现为「价格对不上」，看不出是数据缺列。
#
# 打板要用的字段（2026-12-09 补）：腾讯一次返回 88 个字段，早先只取到前 39 个，
# 涨停价/买一量/流通市值这些明明在同一份响应里却没落盘，于是涨停页只能拿
# 「涨幅 ≥ 限幅 − 0.25」近似判定，也给不出封单强度。实测各字段位置（88 字段布局）：
#   [9] 买一价  [10] 买一量（手）  [44] 流通市值（亿）  [45] 总市值（亿）
#   [47] 涨停价  [48] 跌停价  [49] 量比
# 北交所（bj 前缀）返回 87 个字段，位置一致；停牌股 [47] 给 '-1'，要当缺失处理。
# 单位约定：*_mv 亿元，bid1_vol 手，价格元 —— 与 datasource 的 circ_mv 口径一致，
# 免得下游再换算一次（换算过一次就多一个错的地方）。
FIELDS = ["code", "name", "price", "pct", "prev_close", "open", "high", "low",
          "volume", "amount", "turnover", "time",
          "limit_up", "limit_down", "bid1", "bid1_vol", "circ_mv", "total_mv",
          "vol_ratio"]
HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"}

# 最近一次 refresh() 抓到的原始字段（code → 腾讯 "~" 分隔数组）。
# 同一份响应里既有行情也有 PE/PB/市值/换手/量比，而管线里「实时快照」与
# 「全市场估值」前后脚跑、都用 qt.gtimg.cn 每批 60 只 —— 各抓一遍等于把近百个
# 请求打两遍，还多占一份限流额度。这里留一份短时缓存给估值复用（见 recent_raw）。
_RAW: dict = {"at": 0.0, "by": {}}


def _prefix(code: str) -> str:
    from bulkdata import market_kind
    return {"sh": "sh", "sz": "sz", "bj": "bj"}.get(market_kind(code), "")


def _chunks(seq: list, n: int):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def _fld(p: list[str], i: int) -> str:
    """安全取腾讯第 i 个字段：越界、空、'-1' 一律返回空串。

    停牌/无数据的字段腾讯给 '-1'。直接落盘会让下游把 -1 当价格或市值算
    （封单额 = -1 × 100 × 价格 会变成负数），所以在这里一次性归一。
    """
    if i >= len(p):
        return ""
    v = (p[i] or "").strip()
    return "" if v in ("", "-1") else v


def _fetch_chunk(keys: list[str], keep: bool = False) -> dict[str, dict]:
    """抓一批（≤60 只）腾讯行情。keep=True 时把原始字段留在 _RAW 里给估值复用。"""
    url = "https://qt.gtimg.cn/q=" + ",".join(keys)
    r = __import__("requests").get(url, headers=HEADERS, timeout=10)
    txt = r.content.decode("gbk", errors="ignore")
    out: dict[str, dict] = {}
    for seg in txt.split(";"):
        seg = seg.strip()
        if not seg.startswith("v_"):
            continue
        try:
            _, val = seg.split("=", 1)
            p = val.strip().strip('"').split("~")
            code = p[2].strip() if len(p) > 2 else ""
            if len(code) == 6 and keep and len(p) >= 39:
                _RAW["by"][code] = p
            if len(p) < 39:
                continue
            if len(code) != 6:
                continue
            out[code] = {
                "code": code, "name": p[1].strip(), "price": p[3], "pct": p[32],
                "prev_close": p[4],
                "open": p[5], "high": p[33], "low": p[34],
                "volume": p[36], "amount": p[37], "turnover": p[38], "time": p[30],
                # 打板口径：涨停价/跌停价是交易所算好的真实价，比「昨收 × 限幅」更准
                # （后者要自己判板块和 ST，低价股还会四舍五入到分）；买一量给封单强度；
                # 流通市值给「封单占流通市值比」。
                "limit_up": _fld(p, 47), "limit_down": _fld(p, 48),
                "bid1": _fld(p, 9), "bid1_vol": _fld(p, 10),
                "circ_mv": _fld(p, 44), "total_mv": _fld(p, 45),
                "vol_ratio": _fld(p, 49),
            }
        except Exception:
            continue
    return out


def _codes() -> list[str]:
    if not UNIVERSE.exists():
        return []
    try:
        with UNIVERSE.open("r", encoding="utf-8-sig", newline="") as f:
            return [r["code"] for r in csv.DictReader(f) if r.get("code")]
    except Exception:
        return []


def refresh(codes: list[str] | None = None, workers: int = 4, merge: bool = False) -> dict:
    """刷新快照。merge=True 时保留未参与本次刷新的旧行（只补一部分代码时用）。"""
    codes = codes or _codes()
    keys = [f"{_prefix(c)}{c}" for c in codes if _prefix(c)]
    keys = list(dict.fromkeys(keys))
    if not keys:
        return {"ok": False, "error": "没有可刷新的股票代码"}
    got: dict[str, dict] = {}
    # 每轮重新累积，避免上一轮的残行混进本轮估值（本轮失败时 at 不更新，缓存自然失效）
    _RAW["by"] = {}
    try:
        with cf.ThreadPoolExecutor(max_workers=max(1, int(workers))) as ex:
            futs = [ex.submit(_fetch_chunk, ch, True) for ch in _chunks(keys, 60)]
            for fu in cf.as_completed(futs):
                try:
                    got.update(fu.result())
                except Exception:
                    continue
    except Exception as e:
        return {"ok": False, "error": str(e)[:120]}
    if not got:
        return {"ok": False, "error": "腾讯行情返回为空，可能网络被拦截，稍后重试"}
    rows = list(got.values())
    if merge:
        # 只刷新了部分代码时，别把全市场快照覆盖成几条
        rows = [v for k, v in load().items() if k not in got] + rows
    rows.sort(key=lambda x: x["code"])
    # 先写临时文件再原子替换：否则写盘那几十毫秒里，行业/名单/快照线程读到的是
    # 半截 CSV，现价整列变空，全链路静默降级成「无实时价」。
    tmp_csv = SPOT_CSV.with_suffix(".csv.tmp")
    with tmp_csv.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in FIELDS})
    os.replace(tmp_csv, SPOT_CSV)
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    tmp_meta = SPOT_META.with_suffix(".json.tmp")
    tmp_meta.write_text(json.dumps({"updated": now, "count": len(rows),
                                    "source": "腾讯行情"}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp_meta, SPOT_META)
    _RAW["at"] = time.time()      # 这份原始字段从现在起可被估值复用（见 recent_raw）
    return {"ok": True, "count": len(rows), "updated": now,
            "up": sum(1 for r in rows if _f(r["pct"]) > 0),
            "down": sum(1 for r in rows if _f(r["pct"]) < 0)}


def recent_raw(ttl: float = 240) -> dict[str, list[str]]:
    """最近一次 refresh() 的原始字段（code → 腾讯 "~" 数组）；过期或没抓过返回空。

    给「全市场估值」复用：同一份响应里就有 PE/PB/市值/换手/量比，没必要为同一批
    5600 只再打近百个请求。返回副本，调用方改不到缓存。
    """
    if not _RAW["by"] or (time.time() - float(_RAW["at"] or 0)) > ttl:
        return {}
    return dict(_RAW["by"])


def _f(v):
    try:
        return float(v)
    except Exception:
        return 0.0


def prev_closes(codes: list[str]) -> dict[str, dict]:
    """批量取「真实昨收 / 现价 / 行情日期」。

    腾讯字段 4 = 昨收（真实价，未复权），字段 3 = 现价，字段 30 = 行情时间
    （yyyymmddHHMMSS）。拿这三个数就能把本地后复权价换算回真实价：
    复权因子 = 真实昨收 ÷ 后复权收盘（同一交易日），两次除权之间因子不变。
    返回 {code: {"prev_close": float, "price": float, "qdate": "yyyymmdd"}}。
    """
    keys = [f"{_prefix(c)}{c}" for c in codes if _prefix(c)]
    keys = list(dict.fromkeys(keys))
    out: dict[str, dict] = {}
    if not keys:
        return out
    try:
        with cf.ThreadPoolExecutor(max_workers=4) as ex:
            futs = [ex.submit(_fetch_chunk, ch) for ch in _chunks(keys, 60)]
            for fu in cf.as_completed(futs):
                try:
                    got = fu.result()
                except Exception:
                    continue
                for code, r in got.items():
                    pc, px, qt = _f(r.get("prev_close")), _f(r.get("price")), str(r.get("time") or "")
                    if pc <= 0 and px <= 0:
                        continue
                    out[code] = {"prev_close": pc if pc > 0 else None,
                                 "price": px if px > 0 else None,
                                 "qdate": qt[:8] if len(qt) >= 8 else ""}
    except Exception:
        return out
    return out


def real_price(hfq_close: float, hfq_last: float, last_date: str, q: dict | None) -> float | None:
    """把某日的后复权收盘换算成该日的真实成交价。

    hfq_last / last_date 是本地缓存的最新一根已收盘 bar；q 是 prev_closes 的一条。
    行情日期等于缓存最新日时用现价（收盘后现价≈定盘价），否则用昨收
    （昨收正好是「缓存最新日」的真实收盘 —— 盘中昨收不会变成当天）。
    两次除权之间因子恒定，因此对更早的历史日期同样成立。
    """
    if not q or not hfq_close or not hfq_last or hfq_last <= 0:
        return None
    ref = None
    qd = str(q.get("qdate") or "")
    ld = str(last_date or "").replace("-", "")
    if qd and ld and qd == ld:
        # 同一天的快照如果是盘中抓的，price 是「当时价」而不是收盘价；
        # 用它换算会把当日收盘价算错，宁可不换算（展示层回退后复权并标注）。
        if q.get("stale"):
            return None
        ref = q.get("price")
    if not ref:
        ref = q.get("prev_close")
    if not ref or ref <= 0:
        return None
    try:
        return round(float(hfq_close) * float(ref) / float(hfq_last), 2)
    except Exception:
        return None


def load() -> dict[str, dict]:
    if not SPOT_CSV.exists():
        return {}
    try:
        with SPOT_CSV.open("r", encoding="utf-8-sig", newline="") as f:
            return {r["code"]: r for r in csv.DictReader(f) if r.get("code")}
    except Exception:
        return {}


def status() -> dict:
    meta = {}
    if SPOT_META.exists():
        try:
            meta = json.loads(SPOT_META.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    fresh = False
    if meta.get("updated"):
        try:
            t = dt.datetime.strptime(meta["updated"], "%Y-%m-%d %H:%M:%S")
            fresh = (dt.datetime.now() - t).total_seconds() < 6 * 3600
        except Exception:
            fresh = False
    return {"ok": True, "updated": meta.get("updated", ""), "count": meta.get("count", 0),
            "fresh": fresh, "file": str(SPOT_CSV)}
