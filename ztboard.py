"""涨停板分析：涨停池、连板梯队、情绪指标、板块效应。

全部从 bars 日线算，零新增数据源。这一层只回答「今天市场在炒什么、该不该出手」，
**不给买入建议、不进 24 因子、不进候选榜打分** —— 打板是 1~3 日的事，
截面选股是 20~60 日的事，混在一起会同时毁掉两边（截面因子做行业中性化后，
涨停这种事件信号方差直接归零）。

判定口径（踩过坑，改之前先看这段）：

- **涨停 = 当日涨幅 >= 板块限幅 − 0.25 个百分点**。为什么减 0.25：涨停价按分四舍五入，
  低价股的真实涨停涨幅会低于 10%。实测 2026-12-08 按真实价反推有 127 家涨停，
  其中 600162 香江控股 3.24→3.56 只有 +9.88%，按「>=9.9」判会漏掉。
- **ST 单独按 5%**：同一天 127 家真涨停里有 8 家是 ST，pct 落在 5.5~9.9 区间。
  不单独判就会把 ST 连板整条漏掉。
- **炸板 = 盘中最高涨幅够涨停价、收盘没封住**。日内最高价用 `(high/close-1)*100 + pct`
  反推，和 pct 同口径（都是复权口径），误差同源，不需要另取未复权价。
- **ST 用当前名字判**（spot.csv）。历史回看时公司可能已经摘帽/戴帽，这是已知瑕疵，
  写进「关于」了，别当成 bug。
- **北交所不在 bars 里**（0 条），只覆盖沪深主板 / 创业板 / 科创板，
  所以涨停家数比行情软件少几家是正常的。
"""

from __future__ import annotations

import csv
import time

import store

# 涨跌停幅度按板块：主板 10%、创业板/科创板 20%、ST 5%。
# 北交所 30% 留着，虽然 bars 里目前没有北交数据，将来接进来不用改这里。
LIMIT_MAIN, LIMIT_GEM, LIMIT_BJ, LIMIT_ST = 0.10, 0.20, 0.30, 0.05

# 判定余量（百分点）。见模块注释：低价股涨停的真实涨幅可能只有 9.8%。
EPS = 0.25

# 情绪阶段阈值，锚在近 250 个交易日的真实分位（2026-12 实测）：
#   涨停家数 P25=62 / P75=107；跌停家数 P75=46；封板率中位=65.5%
# 用固定值而不是动态分位 —— 动态分位会让「高潮」在不同月份指不同的事，
# 用户建立不起稳定预期。分位作为附带信息单独给（见 percentile）。
M_LOW, M_HIGH = 62, 107
DT_HIGH = 46
SEAL_MID = 65.5

_CACHE: dict = {"day": "", "data": None, "at": 0.0}
_TTL = 600          # 日线一天只变一次，10 分钟缓存足够；盘中重抓没意义
_TREND_DAYS = 20    # 情绪趋势看 20 个交易日
_STREAK_DAYS = 40   # 连板回溯窗口，最高板一般不超过 10 板，40 天绰绰有余


def _limit(code: str, name: str) -> float:
    """按代码与名字取涨跌停幅度。"""
    n = str(name or "").upper()
    if "ST" in n or "退" in n:
        return LIMIT_ST
    if code.startswith(("300", "301", "688")):
        return LIMIT_GEM
    if code.startswith(("8", "4")):
        return LIMIT_BJ
    return LIMIT_MAIN


def _names() -> dict:
    """代码 → 名称。优先快照（最新名），缺失回退 universe。"""
    out: dict = {}
    from paths import DATA
    for fn, col in (("spot.csv", "name"), ("universe.csv", "name")):
        p = DATA / fn
        if not p.exists():
            continue
        try:
            with p.open("r", encoding="utf-8-sig", newline="") as f:
                for r in csv.DictReader(f):
                    c = (r.get("code") or "").strip()
                    if len(c) == 6 and c not in out:
                        out[c] = (r.get(col) or "").strip()
        except Exception:
            continue
    return out


def _days(n: int) -> list[str]:
    """最近 n 个交易日，升序。"""
    con = store.conn()
    rows = con.execute(
        "SELECT DISTINCT date FROM bars ORDER BY date DESC LIMIT ?", (int(n),)).fetchall()
    return [d for d, in reversed(rows)]


def _is_zt(pct, lim: float) -> bool:
    return pct is not None and pct >= lim * 100 - EPS


def _high_pct(pct, high, close) -> float | None:
    """盘中最高涨幅。用收盘价反推，与 pct 同口径（复权口径一致）。"""
    if pct is None:
        return None
    if not (close and high and close > 0):
        return pct
    return (float(high) / float(close) - 1) * 100 + float(pct)


def _streak(code: str, pmap: dict, days: list[str], lim: float) -> int:
    """连板数：含当日在内，往前数连续涨停的天数。"""
    n = 0
    for d in reversed(days):
        p = pmap.get(d)
        if not _is_zt(p, lim):
            break
        n += 1
    return n


def _phase(n_zt: int, prev_zt: int | None, seal: float, n_dt: int) -> tuple[str, str]:
    """情绪四阶段：冰点 → 修复 → 高潮 → 退潮。

    顺序不能换：先判「今天够不够热」，再判「是不是从高位往下掉」，最后才落到低位。
    反过来会把「涨停 120 家但在回落」认成冰点。

    「退潮」看的是**昨天在高位、今天掉下来**（prev >= M_HIGH 且跌两成），
    不是「今天还在高位但少了两家」—— 后者只是高潮的尾巴，还不是退潮。
    """
    if n_zt >= M_HIGH and seal >= SEAL_MID:
        return "climax", "高潮"
    if prev_zt is not None and prev_zt >= M_HIGH and n_zt < prev_zt * 0.8:
        return "ebb", "退潮"
    if n_zt < M_LOW and (n_dt >= DT_HIGH or (prev_zt is not None and n_zt < prev_zt)):
        return "cold", "冰点"
    return "repair", "修复"


def _percentile(n_zt: int, seq: list[int]) -> int:
    """今日涨停家数在近 250 个交易日里的分位（0~100）。

    「123 家」这个数没有参照就毫无意义 —— 牛市里 123 家算少，熊市里算多。
    分位比阶段标签更可靠，两个都给。
    """
    if not seq:
        return 0
    less = sum(1 for x in seq if x < n_zt)
    return int(round(less / len(seq) * 100))


def snapshot(day: str = "") -> dict:
    """当日涨停板全景。day 为空取最新数据日。"""
    day = (day or "").strip() or store.data_day()
    if not day:
        return {"ok": False, "error": "还没有日线数据，先跑一次数据更新"}

    now = time.time()
    if _CACHE["data"] and _CACHE["day"] == day and now - _CACHE["at"] < _TTL:
        return _CACHE["data"]

    con = store.conn()
    names = _names()
    days = _days(_STREAK_DAYS)
    if not days:
        return {"ok": False, "error": "日线表为空"}
    if day not in days:
        # 指定了一个没有日线的日期：退回最近一个交易日，别让前端拿到空表
        day = days[-1]

    # ---- 当日全市场 ----
    cur = con.execute(
        "SELECT code, pct, high, close, open, amount, turnover FROM bars WHERE date=?",
        (day,)).fetchall()

    zt_list, zb_list = [], []
    n_dt = 0
    for code, pct, high, close, open_, amount, turnover in cur:
        if pct is None:
            continue
        nm = names.get(code, "")
        lim = _limit(code, nm)
        thr = lim * 100 - EPS
        hp = _high_pct(pct, high, close)
        if pct <= -thr:
            n_dt += 1
            continue
        if hp is not None and hp >= thr and pct < thr:
            zb_list.append({"code": code, "name": nm, "pct": round(float(pct), 2),
                            "high_pct": round(float(hp), 2)})
        elif pct >= thr:
            zt_list.append({
                "code": code, "name": nm, "pct": round(float(pct), 2),
                "high_pct": round(float(hp), 2) if hp is not None else None,
                "close": float(close) if close else None,
                "open": float(open_) if open_ else None,
                "amount": float(amount) if amount else None,
                "turnover": float(turnover) if turnover else None,
                "limit": lim,
                "is_st": "ST" in nm.upper() or "退" in nm,
            })

    # ---- 连板：只对涨停的票回溯，不给全市场算 ----
    # 全市场回溯是 5500 × 40 = 22 万行，而涨停票只有 100 多只。
    # 按 code 分批取历史 pct 快一个量级（400 一批，避开 SQLite 变量数上限）。
    codes = [x["code"] for x in zt_list]
    pcur: dict = {}
    if codes:
        chunk = 400
        for i in range(0, len(codes), chunk):
            part = codes[i:i + chunk]
            q = ("SELECT code, date, pct FROM bars WHERE date>=? AND code IN (%s)"
                 % ",".join("?" * len(part)))
            for c, d, p in con.execute(q, [days[0]] + part):
                pcur.setdefault(c, {})[d] = p
    for x in zt_list:
        x["board"] = _streak(x["code"], pcur.get(x["code"], {}), days, x["limit"])

    # ---- 板块效应 ----
    ind_map = {}
    try:
        import industry
        ind_map = industry.load_map() or {}
    except Exception:
        pass
    for x in zt_list + zb_list:
        x["industry"] = ind_map.get(x["code"], "") or "未分类"

    sec: dict = {}
    for code, pct, *_rest in cur:
        ind = ind_map.get(code, "") or "未分类"
        s = sec.setdefault(ind, {"industry": ind, "n": 0, "zt": 0, "sum_pct": 0.0, "cnt": 0})
        s["n"] += 1
        if pct is not None:
            s["sum_pct"] += float(pct)
            s["cnt"] += 1
    # 板块涨停家数、平均涨幅
    for x in zt_list:
        s = sec.get(x["industry"])
        if s:
            s["zt"] += 1
    sectors = []
    for s in sec.values():
        if s["zt"] <= 0:
            continue
        sectors.append({
            "industry": s["industry"], "n": s["n"], "zt": s["zt"],
            "avg_pct": round(s["sum_pct"] / s["cnt"], 2) if s["cnt"] else None,
            "hit": round(s["zt"] / s["n"] * 100, 1) if s["n"] else None,
        })
    sectors.sort(key=lambda x: (-x["zt"], -(x["avg_pct"] or -99)))
    # 每只涨停票挂上「本行业今天涨停几家」，用来判断是个股行为还是板块行为
    zt_by_ind = {s["industry"]: s["zt"] for s in sectors}
    for x in zt_list:
        x["sector_zt"] = zt_by_ind.get(x["industry"], 1)

    # 板块龙头：同板块里连板最高、其次成交额最大
    lead = {}
    for x in zt_list:
        cur_l = lead.get(x["industry"])
        if cur_l is None or (x["board"], x["amount"] or 0) > (cur_l["board"], cur_l["amount"] or 0):
            lead[x["industry"]] = x
    for x in zt_list:
        x["is_lead"] = lead.get(x["industry"]) is x

    # ---- 梯队 ----
    ladder: dict = {}
    for x in zt_list:
        ladder[x["board"]] = ladder.get(x["board"], 0) + 1
    ladders = [{"board": b, "n": ladder[b]} for b in sorted(ladder)]

    # ---- 情绪：昨涨停今日晋级 + 赚钱效应 ----
    prev_day = days[days.index(day) - 1] if days.index(day) > 0 else ""
    prev_zt_codes = []
    if prev_day:
        for code, pct in con.execute("SELECT code, pct FROM bars WHERE date=?", (prev_day,)):
            if pct is not None and _is_zt(pct, _limit(code, names.get(code, ""))):
                prev_zt_codes.append(code)
    zt_set = {x["code"] for x in zt_list}
    promoted = [c for c in prev_zt_codes if c in zt_set]
    # 昨涨停今日表现（打板赚钱效应）：这批票今天平均涨了多少
    y_pcts = []
    if prev_zt_codes:
        q = ("SELECT code, pct FROM bars WHERE date=? AND code IN (%s)"
             % ",".join("?" * len(prev_zt_codes)))
        for c, p in con.execute(q, [day] + prev_zt_codes):
            if p is not None:
                y_pcts.append(float(p))

    touch = len(zt_list) + len(zb_list)
    seal = round(len(zt_list) / touch * 100, 1) if touch else 0.0
    prev_zt_n = len(prev_zt_codes) if prev_day else None
    phase, phase_text = _phase(len(zt_list), prev_zt_n, seal, n_dt)

    # ---- 近 20 日趋势 ----
    # 逐日精确算（含 ST 修正）：20 天 × 5500 行约 11 万行，0.2s 上下，可以接受。
    trend = []
    win = days[-_TREND_DAYS:]
    for d in win:
        z = zz = dd = 0
        for code, pct, high, close, *_r in con.execute(
                "SELECT code, pct, high, close FROM bars WHERE date=?", (d,)):
            if pct is None:
                continue
            thr = _limit(code, names.get(code, "")) * 100 - EPS
            if pct <= -thr:
                dd += 1
                continue
            hp = _high_pct(pct, high, close)
            if hp is not None and hp >= thr and pct < thr:
                zz += 1
            elif pct >= thr:
                z += 1
        trend.append({"day": d, "zt": z, "zb": zz, "dt": dd,
                      "seal": round(z / (z + zz) * 100, 1) if z + zz else 0.0})

    # 分位基准：近 250 个交易日的涨停家数。
    # 这里用 SQL 一次聚合出近似值（**不含 ST 修正**）—— 精确算法要逐日取 5500 行、
    # 250 天就是 137 万行，页面首次打开会卡住；而 ST 只占涨停的 6%，
    # 算分位这种「相对位置」完全够用。精确值只在当日与近 20 日趋势里给。
    _B_MAIN = ("code NOT LIKE '688%' AND substr(code,1,1) NOT IN ('3','8','4')")
    _GEM = "(code LIKE '300%' OR code LIKE '301%' OR code LIKE '688%')"
    cutoff = days[-1]
    if len(days) > 0:
        oldest = con.execute(
            "SELECT date FROM (SELECT DISTINCT date FROM bars ORDER BY date DESC LIMIT 250) "
            "ORDER BY date ASC LIMIT 1").fetchone()
        cutoff = oldest[0] if oldest else days[0]
    try:
        seq_rows = con.execute(
            "SELECT date, "
            " SUM(CASE WHEN pct >= ? AND %s THEN 1 ELSE 0 END) + "
            " SUM(CASE WHEN pct >= ? AND %s THEN 1 ELSE 0 END) AS n "
            "FROM bars WHERE date >= ? GROUP BY date ORDER BY date"
            % (_B_MAIN, _GEM),
            (LIMIT_MAIN * 100 - EPS, LIMIT_GEM * 100 - EPS, cutoff)).fetchall()
        seq = [int(n or 0) for _, n in seq_rows]
    except Exception:
        seq = []

    zt_list.sort(key=lambda x: (-x["board"], -(x["amount"] or 0)))
    zb_list.sort(key=lambda x: -(x.get("high_pct") or 0))

    data = {
        "ok": True,
        "day": day,
        "prev_day": prev_day,
        "at": time.strftime("%Y-%m-%d %H:%M"),
        "mood": {
            "zt": len(zt_list), "zb": len(zb_list), "dt": n_dt,
            "touch": touch, "seal": seal,
            "max_board": max(ladder) if ladder else 0,
            "promote": round(len(promoted) / prev_zt_n * 100, 1) if prev_zt_n else None,
            "prev_zt": prev_zt_n,
            "promoted": len(promoted),
            "y_avg": round(sum(y_pcts) / len(y_pcts), 2) if y_pcts else None,
            "y_up": sum(1 for p in y_pcts if p > 0),
            "y_down": sum(1 for p in y_pcts if p < 0),
            "phase": phase, "phase_text": phase_text,
            "percentile": _percentile(len(zt_list), seq),
            "seq_n": len(seq),
        },
        "ladder": ladders,
        "list": zt_list,
        "broken": zb_list[:40],
        "sectors": sectors[:12],
        "trend": trend,
        "cover": {"days": len(days), "from": days[0], "to": days[-1]},
    }
    _CACHE.update({"day": day, "data": data, "at": now})
    return data


def invalidate() -> None:
    """数据更新后调一次，别让页面拿着旧缓存。"""
    _CACHE.update({"day": "", "data": None, "at": 0.0})
