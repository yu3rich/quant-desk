# -*- coding: utf-8 -*-
"""minute.py — 分时落库（只存涨停相关的那批票）

不存全市场：5000 只 × 241 点 = 120 万行/天、一年 3 亿行，为了「炸板时刻」这一个
用途不值得。涨停池 + 准涨停每天 100~200 只，一年约 1000 万行，可控，且正好覆盖
需要的用途。

能回答 pct 答不出的三件事：
  · **炸板时刻**：收盘只涨 2% 的票，盘中可能摸过涨停又打开 —— 日线 `pct` 完全看不出来，
    而「今天炸了几家」正是情绪周期最灵敏的一格。
  · **首封时刻与封板时长**：几点封上、封了多久，决定这只板「硬不硬」。
  · **封单走势**：买一量从首封到收盘是加是撤。

明确不做：不进因子、不进打分。分时是「复盘涨停怎么走的」，不是选股信号 ——
把它做成因子就等于用收盘后的信息去选当天的票。
"""
from __future__ import annotations

import threading

import store

_LOCK = threading.Lock()
_ARC = {"running": False, "done": 0, "total": 0, "ok_n": 0, "fail": 0,
        "day": "", "last": "", "message": ""}


def _limit_of(code: str, name: str = "") -> float:
    """涨跌停幅度（与 ztboard._limit 同一口径；920xxx 是北交所新代码段）。"""
    import ztboard
    return ztboard._limit(code, name)


def save_one(code: str, day: str = "") -> dict:
    """抓一只票的分时并落库。日期以接口返回的 date 为准 —— 盘后补抓昨天的分时，
    接口给的就是昨天，不能拿「今天」当键，否则整天的数据被标成错的日子。"""
    import chartdata
    d = chartdata.intraday(code)
    if not d or not d.get("ok"):
        return {"ok": False, "code": code, "error": "分时接口无返回"}
    got = str(d.get("date") or "")[:8]          # 腾讯给 20261209 这种
    if len(got) == 8:
        got = "%s-%s-%s" % (got[:4], got[4:6], got[6:8])
    use = got or str(day or "")[:10]
    if not use:
        return {"ok": False, "code": code, "error": "分时没有日期，无法落库"}
    axis = d.get("axis") or []
    price = d.get("price") or []
    avg = d.get("avg") or []
    vol = d.get("vol") or []
    rows = []
    for i, t in enumerate(axis):
        p = price[i] if i < len(price) else None
        if p is None:
            continue                      # 还没走到的分钟点不写，留空就是「没发生」
        rows.append((str(code).zfill(6), use, str(t),
                     float(p),
                     float(avg[i]) if i < len(avg) and avg[i] is not None else None,
                     float(vol[i]) if i < len(vol) and vol[i] is not None else 0.0))
    if not rows:
        return {"ok": False, "code": code, "error": "分时里没有已成交的分钟点", "day": use}
    c = store.conn()
    with _LOCK:
        c.executemany("INSERT OR REPLACE INTO minute_bars"
                      "(code,date,t,price,avg,vol) VALUES(?,?,?,?,?,?)", rows)
        c.commit()
    return {"ok": True, "code": code, "day": use, "rows": len(rows)}


def save_day(day: str = "", codes: list[str] | None = None,
             limit: int = 0) -> dict:
    """落一天的涨停相关分时。codes 不给就自己从涨停池里取。

    取材口径：当日涨停 + **炸板** + 准涨停（涨幅 ≥ 限幅 − 3）。炸板那批尤其要：
    它们收盘涨幅可能只剩 +5%，只按「涨停」取会把最想看的样本漏掉 ——
    而「今天炸了几家」正是情绪周期最灵敏的一格。

    **只能落当天**：腾讯分时接口只给「当天 / 最近一个交易日」，补不了历史。
    所以要求 day 就是最近交易日，接口返回的日期与它不一致时记为 mismatch 不落库
    —— 否则 12-08 的池子会配着 12-09 的分时存进去，日期看着对、内容是错的。
    """
    import ztboard
    day = str(day or "")[:10]
    if not codes:
        snap = ztboard.snapshot(day) if day else ztboard.snapshot()
        if not snap.get("ok"):
            return {"ok": False, "error": snap.get("error") or "取不到涨停池"}
        use = str(snap.get("day") or day)[:10]
        # 注意是 list（涨停池）不是 rows：第一版写成 rows，结果每天「0 只」，
        # 而接口自己报 ok —— 静默空跑最坑。
        rows = (snap.get("list") or []) + (snap.get("broken") or [])
        codes = []
        for r in rows:
            lim = _limit_of(str(r.get("code") or ""), str(r.get("name") or "")) * 100.0
            pct = r.get("pct")
            if pct is None:
                continue
            if float(pct) >= lim - 3.0:
                codes.append(str(r.get("code")).zfill(6))
        if day and use and use != day:
            # 指定了历史日：涨停池给的是那一天，但分时只有最近的，不能混着存
            return {"ok": False, "error": "分时接口只有当天数据，%s 的历史分时补不了" % day,
                    "day": day}
        day = use
    codes = list(dict.fromkeys([c for c in codes if c]))
    if limit:
        codes = codes[:int(limit)]
    _ARC.update(running=True, done=0, total=len(codes), ok_n=0, fail=0, mismatch=0,
                day=day, last="", message="正在落分时")
    for c in codes:
        try:
            r = save_one(c, day)
            got = str(r.get("day") or "")
            if r.get("ok") and day and got and got != day:
                # 接口给的日期与要落的日子不符：宁可记 mismatch 也不写错日子
                _ARC["mismatch"] += 1
            elif r.get("ok"):
                _ARC["ok_n"] += 1
            else:
                _ARC["fail"] += 1
        except Exception:
            _ARC["fail"] += 1
        _ARC["done"] += 1
        _ARC["last"] = c
    _ARC["running"] = False
    # mismatch 不是「失败」：那些票的分时是真的存下来了，只是存到了接口给的那一天
    # （接口只有当天/最近交易日）。所以措辞要说「按实际日期存」，不能报成 0 成功。
    _ARC["message"] = "完成：按 %s 存 %d / 失败 %d / 日期不符（按接口日期存）%d / 共 %d" % (
        day or "—", _ARC["ok_n"], _ARC["fail"], _ARC["mismatch"], _ARC["total"])
    return {"ok": True, "day": day, "codes": len(codes),
            "ok_n": _ARC["ok_n"], "fail": _ARC["fail"], "mismatch": _ARC["mismatch"],
            "message": _ARC["message"]}


def status() -> dict:
    """落库现状：哪些天有分时、共多少只。"""
    c = store.conn()
    try:
        rows = c.execute("SELECT date, COUNT(DISTINCT code) AS n, COUNT(*) AS m "
                         "FROM minute_bars GROUP BY date ORDER BY date DESC LIMIT 60"
                         ).fetchall()
    except Exception:
        rows = []
    days = [{"day": r[0], "codes": r[1], "points": r[2]} for r in rows]
    return {"ok": True, "days": len(days), "list": days,
            "from": days[-1]["day"] if days else "", "to": days[0]["day"] if days else "",
            "points": sum(d["points"] for d in days), **{k: v for k, v in _ARC.items()},
            "note": "只存涨停与准涨停（涨幅 ≥ 限幅 − 3%）的分时，用来复盘炸板与封板过程；"
                    "不进因子、不进打分。"}


def load(code: str, day: str) -> dict:
    """读回某只票某天的分时（核对用）。"""
    c = store.conn()
    rows = c.execute("SELECT t, price, avg, vol FROM minute_bars "
                     "WHERE code=? AND date=? ORDER BY t",
                     (str(code).zfill(6), str(day)[:10])).fetchall()
    if not rows:
        return {"ok": False, "error": "这天这只票没有落库的分时", "list": []}
    return {"ok": True, "code": code, "day": day,
            "list": [{"t": r[0], "price": r[1], "avg": r[2], "vol": r[3]} for r in rows]}


def seal_stats(code: str, day: str, limit_price: float | None = None) -> dict:
    """从落库的分时里算「首封时刻 / 炸板 / 封板时长」。

    判定用价格触到涨停价。涨停价**必须来自当日快照**（`spot`），不能拿日线收盘
    去推：bars 是后复权，电科网安真实价 21 元在库里是 176 元，拿它比涨停价会把
    每一分钟都判成「已经封住」。所以 limit_price 没传时自己从快照里取，
    快照日期与 day 不符就不猜（宁可说算不了）。
    """
    if not limit_price:
        try:
            import spot
            # spot.load() 返回的是 code → 一行（不是 {day, rows}）；日期在 time 字段里。
            row = (spot.load() or {}).get(str(code).zfill(6)) or {}
            t = str(row.get("time") or "")
            if len(t) >= 8 and day and ("%s-%s-%s" % (t[:4], t[4:6], t[6:8])) == str(day)[:10]:
                lu = row.get("limit_up")
                limit_price = float(lu) if lu not in ("", None) else None
        except Exception:
            limit_price = None
    if not limit_price:
        return {"ok": False, "error": "缺少当日快照的涨停价，无法判定首封/炸板"}
    d = load(code, day)
    if not d.get("ok"):
        return d
    pts = d["list"]
    lu = round(float(limit_price), 3)
    touched = [p for p in pts if p["price"] is not None and round(float(p["price"]), 3) >= lu]
    if not touched:
        return {"ok": True, "code": code, "day": day, "sealed": False,
                "first": "", "broken": None, "seal_len": 0, "points": len(pts)}
    first = touched[0]["t"]
    tail = [p for p in pts if p["t"] >= first]
    broken = next((p["t"] for p in tail
                   if p["price"] is None or round(float(p["price"]), 3) < lu), "")
    # 封板时长按「首次封上之后仍在涨停价的分钟数」计，开板后再封回来的也算
    seal_len = len([p for p in tail if p["price"] is not None
                    and round(float(p["price"]), 3) >= lu])
    return {"ok": True, "code": code, "day": day, "sealed": True, "first": first,
            "broken": broken, "seal_len": seal_len, "points": len(pts),
            "seal_ratio": round(seal_len / max(1, len(pts)), 3)}
