# -*- coding: utf-8 -*-
"""etfdata.py — ETF 当日资金流向（ETF 页用）

只做展示，不做轮动策略、不做回测。

口径：
  涨跌     现价对昨收
  规模     腾讯快照的流通市值（元），即 份额 × 现价。单位换算成亿元。
  份额     腾讯 f72（份）。份额 × 净值 才是资金真正进出的规模 ——
           个股资金流是按成交单大小推算的，ETF 份额是登记在册的，更硬。
  份额变化 今日份额 − 昨日份额。**历史份额没有任何公开源**，只能自己每天落一份
           累积（见 store.etf_share）。所以上线第一天这一列必然是「—」，
           要等两个交易日才有值。页面空态必须写清楚，否则会被当成坏了。
  申赎净流入 份额变化 × IOPV。份额变化只是「份」，乘上净值才是「钱」。
           这是本页最硬的一列：ETF 的申赎是真金白银打到基金公司的，
           不像二级市场成交额，同一笔钱当天可以来回倒好几次。
  主动买卖差 外盘 − 内盘，按当日均价折成钱。这只是**二级市场成交的方向分布**，
           不是申赎 —— 有人卖就有人买，净额永远对得上，它衡量的是
           「主动买的人多还是主动卖的人多」，别当成资金净流入。
  折溢价   (现价 − IOPV) / IOPV。溢价高说明有人抢着买，也可能是在追高；
           折价大可能是恐慌，也可能是流动性差 —— 不能单独当信号。
  换手率   成交额 / 规模。跨境 ETF 的 T+0 会让换手率天然偏高，横向比要分组比。

f85 到底是不是 IOPV —— 这个必须验证，验错了整列都是错的（腾讯没有文档）：
  均价（VWAP）必然落在当日 [最低, 最高] 区间内，IOPV 是算出来的公允价值，可以越界。
  实测 2026-12-04：sh511990 / sh510500 / sz159915 的 f85 都越出了当日高低区间
  （例如 510500 当日最低 6.445，f85 = 6.438），且与「成交额 ÷ 成交量」自算的 VWAP
  相差 0.005~0.11。所以 f85 不是均价，是 IOPV。这个判据比「看起来差不多」可靠。

数据源：腾讯 qt.gtimg.cn 批量快照（每批 ≤60 只，一次请求拿全池）
"""
from __future__ import annotations

import threading
import time
from collections import Counter

import requests

import store

HDR = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"),
    "Referer": "https://gu.qq.com/",
}
SNAP = "https://qt.gtimg.cn/q="

# 每组 5~10 只。同质 ETF（都跟沪深300）留流动性最好的那只即可，
# 否则一张表里三行说的是同一件事，看着热闹其实只有一个信息。
POOL: dict[str, list[tuple[str, str]]] = {
    "wide": [
        ("510300", "沪深300ETF"),
        ("510050", "上证50ETF"),
        ("510500", "中证500ETF"),
        ("512100", "中证1000ETF"),
        ("588000", "科创50ETF"),
        ("159915", "创业板ETF"),
        ("159919", "沪深300ETF嘉实"),
        ("510880", "红利ETF"),
    ],
    "industry": [
        ("512880", "证券ETF"),
        ("512480", "半导体ETF"),
        ("512010", "医药ETF"),
        ("515790", "光伏ETF"),
        ("512690", "酒ETF"),
        ("515030", "新能源车ETF"),
        ("512170", "医疗ETF"),
        ("512660", "军工ETF"),
        ("159928", "消费ETF"),
        ("512800", "银行ETF"),
    ],
    "crossborder": [
        ("513100", "纳指ETF"),
        ("513180", "恒生科技ETF"),
        ("513520", "日经ETF"),
        ("159920", "恒生ETF"),
        ("513050", "中概互联网ETF"),
        ("513500", "标普500ETF"),
        ("159941", "纳指ETF广发"),
    ],
    "commodity": [
        ("518880", "黄金ETF华安"),
        ("159934", "黄金ETF易方达"),
        ("518800", "黄金ETF国泰"),
        ("159980", "有色ETF"),
        ("159985", "豆粕ETF"),
    ],
}
GROUPS = [
    {"key": "wide", "name": "宽基"},
    {"key": "industry", "name": "行业"},
    {"key": "crossborder", "name": "跨境"},
    {"key": "commodity", "name": "商品"},
]
GROUP_NAME = {g["key"]: g["name"] for g in GROUPS}

_CACHE: dict[str, tuple[float, dict]] = {}
_TTL = 60
_LOCK = threading.Lock()


def _key(code: str) -> str:
    """6 位代码 → 腾讯前缀。5 开头沪市、1 开头深市（ETF 与个股规则一致）。"""
    c = str(code).zfill(6)
    return ("sh" if c[0] in "56" else "sz") + c


def _f(p: list[str], i: int) -> float | None:
    try:
        v = float(p[i])
        return v if v == v else None
    except Exception:
        return None


def _snap(codes: list[str]) -> dict[str, list[str]]:
    if not codes:
        return {}
    out: dict[str, list[str]] = {}
    for i in range(0, len(codes), 60):
        chunk = codes[i:i + 60]
        try:
            r = requests.get(SNAP + ",".join(_key(c) for c in chunk),
                             headers=HDR, timeout=12)
            r.raise_for_status()
            r.encoding = "gbk"
            text = r.text
        except Exception:
            continue
        for line in text.split(";"):
            line = line.strip()
            if not line.startswith("v_") or "=" not in line:
                continue
            try:
                head, body = line.split("=", 1)
                p = body.strip().strip('"').split("~")
                code = p[2].strip() if len(p) > 2 else ""
                if len(code) == 6 and len(p) >= 86:
                    out[code] = p
            except Exception:
                continue
    return out


def _prev_shares(codes: list[str], day: str) -> dict[str, float]:
    """取每个代码在 day 之前最近一次的份额。没有就是没有 —— 不回填、不猜。"""
    try:
        return store.etf_share_prev(codes, day)
    except Exception:
        return {}


def _row(code: str, label: str, group_key: str, p: list[str],
         prev: dict[str, float]) -> dict | None:
    px, pre = _f(p, 3), _f(p, 4)
    if not px:
        return None
    pct = _f(p, 32)
    if pct is None and pre:
        pct = round((px / pre - 1) * 100, 2)
    iopv = _f(p, 85)
    share = _f(p, 72)
    amount_wan = _f(p, 37)                  # 成交额，万元
    scale = _f(p, 44)                       # 流通市值，亿元
    turnover = _f(p, 38)                    # 换手率，%
    volratio = _f(p, 49)
    amp = _f(p, 43)
    avg = _f(p, 51)
    out_v, in_v = _f(p, 7), _f(p, 8)

    chg = None
    if share is not None and code in prev:
        chg = share - prev[code]

    # 申赎净流入 = 份额变化(份) × IOPV(元/份) / 1e8 → 亿元
    flow = None
    if chg is not None and iopv:
        flow = round(chg * iopv / 1e8, 2)

    # 主动买卖差 = (外盘 − 内盘) 手 × 100 份/手 × 均价 / 1e8 → 亿元
    act = None
    if out_v is not None and in_v is not None and avg:
        act = round((out_v - in_v) * 100 * avg / 1e8, 2)

    return {
        "code": code,
        "name": (p[1] or label).strip(),
        "short": label,
        "group": group_key,
        "group_name": GROUP_NAME.get(group_key, ""),
        "price": round(px, 3),
        "pct": None if pct is None else round(pct, 2),
        "amount": None if amount_wan is None else round(amount_wan / 1e4, 2),   # 亿
        "scale": None if scale is None else round(scale, 2),                     # 亿
        "turnover": None if turnover is None else round(turnover, 2),
        "volratio": None if volratio is None else round(volratio, 2),
        "amplitude": None if amp is None else round(amp, 2),
        # 份额单位是「份」，一张表里动辄几十亿，统一换成亿份更好读
        "share_yi": None if share is None else round(share / 1e8, 2),
        "share_chg_yi": None if chg is None else round(chg / 1e8, 2),
        "flow": flow,
        "act_net": act,
        "iopv": None if iopv is None else round(iopv, 3),
        "premium": None if (not iopv or not px) else round((px / iopv - 1) * 100, 2),
        "time": str(p[30] or "")[:14],
    }


def _fetch(codes: list[str]) -> tuple[dict[str, list[str]], str]:
    """一次快照 + 众数日期。ETF 与股票不同，个别跨境品种会因时差或停牌晚一天更新。"""
    raw = _snap(codes)
    days = [str(p[30])[:8] for p in raw.values() if len(p) > 30 and p[30]]
    day = ""
    if days:
        d8 = Counter(days).most_common(1)[0][0]
        day = d8[:4] + "-" + d8[4:6] + "-" + d8[6:8]
    return raw, day


def _summarize(rows: list[dict]) -> dict:
    def _s(k):
        vals = [r[k] for r in rows if r.get(k) is not None]
        return round(sum(vals), 2) if vals else None

    ups = [r for r in rows if (r.get("pct") or 0) > 0]
    downs = [r for r in rows if (r.get("pct") or 0) < 0]
    flows = [r for r in rows if r.get("flow") is not None]
    prems = [r["premium"] for r in rows if r.get("premium") is not None]
    return {
        "n": len(rows),
        "scale": _s("scale"),
        "amount": _s("amount"),
        "flow": _s("flow"),
        "act_net": _s("act_net"),
        "up": len(ups), "down": len(downs),
        "flat": len(rows) - len(ups) - len(downs),
        "premium_avg": round(sum(prems) / len(prems), 2) if prems else None,
        "top_in": None if not flows else {
            "code": max(flows, key=lambda r: r["flow"])["code"],
            "name": max(flows, key=lambda r: r["flow"])["short"],
            "flow": max(flows, key=lambda r: r["flow"])["flow"],
        },
        "top_out": None if not flows else {
            "code": min(flows, key=lambda r: r["flow"])["code"],
            "name": min(flows, key=lambda r: r["flow"])["short"],
            "flow": min(flows, key=lambda r: r["flow"])["flow"],
        },
    }


def board(force: bool = False) -> dict:
    """全池一屏：概览 + 分组汇总 + 明细。ETF 页用这个。"""
    key = "__board__"
    _maybe_snapshot()
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(key)
        if not force and hit and now - hit[0] < _TTL:
            return hit[1]

    codes = [c for items in POOL.values() for c, _ in items]
    raw, day = _fetch(codes)
    prev = _prev_shares(codes, day) if day else {}

    rows = []
    for gk, items in POOL.items():
        for code, label in items:
            p = raw.get(code)
            if not p:
                continue
            r = _row(code, label, gk, p, prev)
            if r:
                rows.append(r)

    if not rows:
        with _LOCK:
            hit = _CACHE.get(key)
        if hit:
            return hit[1]
        return {"ok": False, "error": "ETF 行情读取失败（腾讯快照无返回）",
                "groups": GROUPS, "list": [], "groups_sum": []}

    groups_sum = []
    for g in GROUPS:
        sub = [r for r in rows if r["group"] == g["key"]]
        if not sub:
            continue
        s = _summarize(sub)
        groups_sum.append({"key": g["key"], "name": g["name"], **s})

    out = {
        "ok": True,
        "at": time.strftime("%Y-%m-%d %H:%M"),
        "date": day,
        "groups": GROUPS,
        "summary": _summarize(rows),
        "groups_sum": groups_sum,
        "list": rows,
        # 有任意一只没有昨日份额，整页就标 false —— 前端据此在表底说明
        # 「份额变化需累积两个交易日」，而不是让个别行空着不解释。
        "share_ready": all(r["flow"] is not None for r in rows),
    }
    with _LOCK:
        _CACHE[key] = (now, out)
    return out


def group(key: str, force: bool = False) -> dict:
    """一组 ETF 的当日行情（行情走势页那几张卡还在用）。"""
    key = key if key in POOL else "wide"
    _maybe_snapshot()
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(key)
        if not force and hit and now - hit[0] < _TTL:
            return hit[1]

    items = POOL[key]
    codes = [c for c, _ in items]
    raw, day = _fetch(codes)
    prev = _prev_shares(codes, day) if day else {}

    rows = []
    for code, label in items:
        p = raw.get(code)
        if not p:
            continue
        r = _row(code, label, key, p, prev)
        if r:
            rows.append(r)

    if not rows:
        with _LOCK:
            hit = _CACHE.get(key)
        if hit:
            return hit[1]
        return {"ok": False, "error": "ETF 行情读取失败（腾讯快照无返回）",
                "group": key, "list": []}

    out = {
        "ok": True,
        "group": key,
        "groups": GROUPS,
        "at": time.strftime("%Y-%m-%d %H:%M"),
        "date": day,
        "list": rows,
        "share_ready": all(r["flow"] is not None for r in rows),
    }
    with _LOCK:
        _CACHE[key] = (now, out)
    return out


def all_groups() -> dict:
    """四组一次取全（供前端切换时预填，避免每次切组都等一次请求）。"""
    return {
        "ok": True,
        "groups": GROUPS,
        "data": {g["key"]: group(g["key"]) for g in GROUPS},
    }


def snapshot_shares() -> dict:
    """把当前份额落一份到 etf_share（收盘后调用，攒历史用）。

    只写今天这一行，重复调用覆盖 —— 同一天多跑几次不会污染历史。
    """
    codes = sorted({c for items in POOL.values() for c, _ in items})
    raw = _snap(codes)
    rows = []
    for code in codes:
        p = raw.get(code)
        if not p:
            continue
        share = _f(p, 72)
        iopv = _f(p, 85)
        day = str(p[30] or "")[:8]
        if not share or not day:
            continue
        rows.append((code, day[:4] + "-" + day[4:6] + "-" + day[6:8], share, iopv))
    n = store.etf_share_write(rows) if rows else 0
    return {"ok": bool(rows), "written": n, "day": max((r[1] for r in rows), default="")}


# 份额历史只服务「份额变化 / 申赎净流入」这两列，攒不出来就永远是「—」。
# 不把这件事只挂在定时任务上：scheduler.enabled 关着、或用户只用「一键更新」
# 手动跑流水线时，定时钩子根本不触发。挂在读取路径上，收盘后打开页面就攒一份，
# 代价只有一次批量快照（约 0.3 秒），半小时最多一次。
_SNAP = {"at": 0.0, "day": ""}
_SNAP_TTL = 1800


def _maybe_snapshot() -> None:
    now = time.time()
    if time.strftime("%H%M") < "1505" or now - _SNAP["at"] < _SNAP_TTL:
        return
    today = time.strftime("%Y-%m-%d")
    # 份额收盘后就定了：今天已经落过一份就不再请求。以前每半小时打一次腾讯
    # 批量快照，一天十几次拿回的都是同一组数字，还多占一次被限流的额度。
    # 进程刚起时内存里没记录，查一次库（MAX(date)）补上。
    day = _SNAP["day"]
    if not day:
        try:
            day = store.etf_share_last_day()
        except Exception:
            day = ""
        _SNAP["day"] = day
    # 先占位再写：失败了也等半小时再试，否则每次刷新页面都往腾讯打一次
    _SNAP["at"] = now
    if day and day >= today:
        return
    try:
        r = snapshot_shares()
        # 源站还没更新时拿到的是上一交易日的日期，那就半小时后再试，
        # 不能把它当成「今天已落」而把当天彻底跳过。
        if r.get("day"):
            _SNAP["day"] = r["day"]
    except Exception:
        pass
