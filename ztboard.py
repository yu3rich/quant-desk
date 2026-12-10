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
- **北交所在 bars 里，但代码段是 920xxx、口径是 qfq**（沪深是 hfq），限幅 30%。
  判定必须认 92 前缀 —— 早先只认 4/8，920 开头会被当成主板 10%，
  全历史 6023 根 bar 受此影响（2026-11-27 一天虚增 92 家涨停）。
"""

from __future__ import annotations

import csv
import time

import store
from paths import DATA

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
_CACHE_RETAIL: dict = {"day": "", "data": None, "at": 0.0}
_TTL = 600          # 日线一天只变一次，10 分钟缓存足够；盘中重抓没意义
_TREND_DAYS = 20    # 情绪趋势看 20 个交易日
_HIST_DAYS = 120    # 长曲线看 120 个交易日（约半年），够认出一轮完整情绪周期
_STREAK_DAYS = 40   # 连板回溯窗口，最高板一般不超过 10 板，40 天绰绰有余
_WIN_DAYS = 20      # 位置层：昨天在近 20 日区间的什么位置


def _limit(code: str, name: str) -> float:
    """按代码与名字取涨跌停幅度。

    **920xxx 是北交所新代码段**（老的 43/83/87 和 8 开头都迁过去了）。
    漏了 92 会把北交 30% 限幅当成主板 10%，涨 12% 的北交票会被判成涨停 ——
    实测全历史 6023 根 pct 落在 9.75~29.75 的北交 bar 会被误算，
    2026-11-27 一天就有 92 根，那天涨停家数虚增 92 家。
    """
    n = str(name or "").upper()
    if "ST" in n or "退" in n:
        return LIMIT_ST
    if code.startswith(("300", "301", "688")):
        return LIMIT_GEM
    if code.startswith(("4", "8", "92")):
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


def _position(codes: list[str], day: str, days: list[str], con) -> dict:
    """每只涨停票「昨天站在 20 日区间的什么位置」。

    为什么看昨天、不看今天：今天涨停了，收盘必然贴着 20 日新高，每只票都会显示
    「100 分位」，这个字段就没有任何区分力。真正要分的是两件事 ——
    **低位首板**（刚被资金发现，上方没套牢盘）和**高位加速**（已经在山顶上，
    一旦接力失败就是连续跌停）。位置的差别全在昨天。

    返回 {code: {pos20, amp20, n20}}：
      pos20  0 = 20 日最低收盘，100 = 最高收盘
      amp20  前 20 日振幅（%），越小说明之前横得越久，突破越可信
    """
    if not codes:
        return {}
    i = days.index(day) if day in days else len(days) - 1
    win = days[max(0, i - _WIN_DAYS):i]          # 不含当日
    if not win:
        return {}
    raw: dict = {}
    chunk = 400
    for k in range(0, len(codes), chunk):
        part = codes[k:k + chunk]
        q = ("SELECT code, date, close FROM bars WHERE date>=? AND date<? AND code IN (%s)"
             % ",".join("?" * len(part)))
        for c, _d, cl in con.execute(q, [win[0], day] + part):
            if cl is not None and float(cl) > 0:
                raw.setdefault(c, []).append(float(cl))
    out: dict = {}
    for c, arr in raw.items():
        if len(arr) < 5:        # 上市不足 5 天的新股，位置没有意义，宁可不给
            continue
        hi, lo, last = max(arr), min(arr), arr[-1]
        out[c] = {
            "pos20": round((last - lo) / (hi - lo) * 100, 1) if hi > lo else 50.0,
            "amp20": round((hi / lo - 1) * 100, 1) if lo > 0 else None,
            "n20": len(arr),
        }
    return out


def _seal_from_spot(day: str, codes: set[str]) -> dict:
    """当日快照 → 涨停价与封单强度。

    只有「快照日期 == 数据日」才有意义：快照的 time 字段是行情时间
    （yyyymmddHHMMSS）。第二天再看昨天的涨停板时，快照已经是今天的，
    买一量早就换过一轮了 —— 这时候宁可不显示，也不能拿今天的封单冒充昨天的。

    封单额 = 买一量（手）× 100 × 买一价 ÷ 1e8，单位亿元。
    封单占比 = 封单额 ÷ 流通市值（腾讯字段 44，亿元）× 100。

    「买一价不到涨停价」不算封单：盘中反复开板的票，买一只是普通挂单。
    """
    try:
        import spot
        snap = spot.load()
    except Exception:
        return {}
    if not snap:
        return {}
    d8 = str(day).replace("-", "")
    out: dict = {}
    for code in codes:
        r = snap.get(code)
        if not r:
            continue
        t = str(r.get("time") or "")
        if len(t) < 8 or t[:8] != d8:
            continue
        try:
            lu = float(r.get("limit_up") or 0)
            b1 = float(r.get("bid1") or 0)
            v1 = float(r.get("bid1_vol") or 0)
            mv = float(r.get("circ_mv") or 0)
        except Exception:
            continue
        if lu <= 0:
            continue
        if b1 >= lu - 0.005 and v1 > 0:
            amt = v1 * 100 * b1 / 1e8
            out[code] = {"limit_up": round(lu, 2), "seal_amt": round(amt, 2),
                         "seal_ratio": round(amt / mv * 100, 2) if mv > 0 else None}
        else:
            out[code] = {"limit_up": round(lu, 2), "seal_amt": None, "seal_ratio": None}
    return out


def _mood_hist(con, names: dict, day: str) -> dict:
    """近 120 个交易日的涨停/跌停家数与逐日晋级率。

    用一次 SQL 预筛（`pct >= 4.5 OR pct <= -4.5`）把行数从 66 万降到 3 万，
    再在 Python 里按板块限幅精判 —— 直接逐日查全市场会把页面拖到几秒。

    预筛下限取 4.5 而不是 9.5：ST 涨停只有 5%，固定 9.5 会把 8 家 ST 全漏掉，
    而它们恰是连板梯队里最活跃的那批。4.5 是 ST 限幅 − 0.25 的取整。

    炸板/封板率不在长曲线里：那要日内最高价，pct 预筛筛不出来（一只票可能
    收盘只涨 2% 但盘中摸过涨停），得取 120 天全市场 high/close，代价是几秒。
    20 日窗口里已经有精确的封板率，够用了。
    """
    dates = [d for d, in con.execute(
        "SELECT DISTINCT date FROM bars ORDER BY date DESC LIMIT ?", (_HIST_DAYS,)).fetchall()]
    dates.reverse()
    if not dates:
        return {"days": [], "zt": [], "dt": [], "promote": [], "promote_avg": None}
    zt: dict = {d: set() for d in dates}
    dt: dict = {d: set() for d in dates}
    for d, c, p in con.execute(
            "SELECT date, code, pct FROM bars WHERE date>=? AND (pct>=4.5 OR pct<=-4.5)",
            (dates[0],)):
        if p is None:
            continue
        lim = _limit(c, names.get(c, "")) * 100 - EPS
        if p >= lim:
            zt[d].add(c)
        elif p <= -lim:
            dt[d].add(c)
    # 首日补 None：晋级率是「今天 ⨝ 昨天」，序列第一天没有前一天可比较。
    # **必须补上**，让 promote 与 days 严格等长 —— 否则前端按 index 配对画线时，
    # 整条曲线会左移一天（看着像昨天，其实是前天），这种错在图上根本看不出来。
    promote = [None]
    for i in range(1, len(dates)):
        prev = zt[dates[i - 1]]
        if not prev:
            promote.append(None)
        else:
            promote.append(round(len(prev & zt[dates[i]]) / len(prev) * 100, 1))
    vals = [x for x in promote if x is not None]
    return {
        "days": dates,
        "zt": [len(zt[d]) for d in dates],
        "dt": [len(dt[d]) for d in dates],
        "promote": promote,
        "promote_avg": round(sum(vals) / len(vals), 1) if vals else None,
    }


def _q(seq: list[float], p: float) -> float | None:
    """线性插值分位。样本少时也稳定（不像整取下标会被头尾卡住）。"""
    s = sorted(x for x in seq if x is not None)
    if not s:
        return None
    if len(s) == 1:
        return float(s[0])
    k = (len(s) - 1) * max(0.0, min(1.0, p))
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return float(s[lo]) + (float(s[hi]) - float(s[lo])) * (k - lo)


def retail(day: str = "") -> dict:
    """散户参与度「三盏灯」：换手温度 / 低价股相对涨幅 / 涨停里的低价股。

    **刻意不合成单一分数。** 一个「韭菜指数 78」看起来精确，实际是三个代理
    变量加权，权重怎么定都是拍脑袋；用户会把它当信号用，而它既不来自开户数
    也不来自搜索热度（这两样本项目拿不到）。三盏灯各自给原值和历史分位，
    点开能看见原始数字，这才是不撒谎的做法。

    低价股的判定：bars 是**后复权**价，绝对 5 元阈值在这里不可信（除权会把
    价格打乱）。所以用「当日收盘价最低 20% 分位」代替绝对价格 —— 经济含义
    仍是「便宜的那批票」，且不受复权干扰。口径写进返回值，前端照抄。
    """
    day = (day or "").strip() or store.data_day()
    if not day:
        return {"ok": False, "error": "还没有日线数据"}
    now = time.time()
    if _CACHE_RETAIL["day"] == day and _CACHE_RETAIL["data"] and now - _CACHE_RETAIL["at"] < _TTL:
        return _CACHE_RETAIL["data"]

    con = store.conn()
    # 当日全市场：收盘价（后复权）与涨幅、换手
    rows = con.execute("SELECT code, close, pct, turnover FROM bars WHERE date=?", (day,)).fetchall()
    if not rows:
        return {"ok": False, "error": "当日没有日线数据"}
    closes = sorted(float(r[1]) for r in rows if r[1])
    if len(closes) < 100:
        return {"ok": False, "error": "当日样本太少，散户指标不可用"}
    cut = closes[int(len(closes) * 0.2)]
    cheap = {r[0] for r in rows if r[1] and float(r[1]) <= cut}

    all_pcts = [float(r[2]) for r in rows if r[2] is not None]
    cheap_pcts = [float(r[2]) for r in rows if r[2] is not None and r[0] in cheap]
    avg_pct = sum(all_pcts) / len(all_pcts) if all_pcts else None
    cheap_pct = sum(cheap_pcts) / len(cheap_pcts) if cheap_pcts else None
    tos = [float(r[3]) for r in rows if r[3] is not None]
    to_avg = sum(tos) / len(tos) if tos else None

    # 历史基准：近 120 个交易日的同一口径（一次聚合，别逐日查）
    hist = con.execute(
        "SELECT date, AVG(turnover), AVG(pct) FROM bars WHERE date>=? "
        "GROUP BY date ORDER BY date",
        (_hist_start(con, day),)).fetchall()
    h_to = [float(x[1]) for x in hist if x[1] is not None]
    h_avg = [float(x[2]) for x in hist if x[2] is not None]

    # 涨停票里低价股占比：当日涨停集合 ∩ 低价集合
    names = _names()
    zt_codes = set()
    for c, p in con.execute("SELECT code, pct FROM bars WHERE date=?", (day,)):
        if p is not None and _is_zt(p, _limit(c, names.get(c, ""))):
            zt_codes.add(c)
    cheap_zt = len(zt_codes & cheap)
    zt_cheap_ratio = round(cheap_zt / len(zt_codes) * 100, 1) if zt_codes else None

    def band(v, seq):
        """当日值在历史序列里的分位（0~100）。"""
        if v is None or not seq:
            return None
        s = sorted(seq)
        return round(sum(1 for x in s if x <= v) / len(s) * 100, 0)

    # 参照基准比「历史分位」更诚实，也更好解释：
    #   低价超额  0 就是与全市场同步，正负一眼看出方向；
    #   涨停里的便宜票  基准天然是 20%（「便宜」就定义为最低 20% 分位），
    #     高于 20% 说明便宜票在涨停池里超配，低于则是龙头/高价在带。
    # 换手温度没有天然基准，才用历史分位。
    h_to_avg = round(sum(h_to) / len(h_to), 2) if h_to else None
    lamps = [
        {"key": "turnover", "label": "换手温度", "value": round(to_avg, 2) if to_avg is not None else None,
         "unit": "%", "pct": band(to_avg, h_to), "base": h_to_avg,
         "base_label": ("近 %d 日均值 %s%%" % (len(h_to), h_to_avg)) if h_to_avg is not None else "",
         "lead": "全市场平均换手",
         "note": "换手越高说明筹码换得越快。这个数本身不分好坏 —— 高位放量是出货，低位放量是进场，得配合位置看。"},
        {"key": "cheap", "label": "低价股超额", "value": round(cheap_pct - avg_pct, 2)
         if (cheap_pct is not None and avg_pct is not None) else None,
         "unit": "%", "pct": None, "base": 0,
         "base_label": "零轴＝与全市场同步",
         "lead": "便宜的那 20%% 减全市场平均（全市场 %s%%）" % (
             ("%+.2f" % avg_pct) if avg_pct is not None else "—"),
         "note": "正数＝钱在往便宜票里跑，通常是散户和小资金活跃；负数＝资金在往贵的大票里躲，是避险特征。"},
        {"key": "zt_cheap", "label": "涨停里的便宜票", "value": zt_cheap_ratio,
         "unit": "%", "pct": None, "base": 20,
         "base_label": "全市场便宜票本来就占 20%",
         "lead": "涨停池里属于最低 20% 价位的占比",
         "note": "占比高说明这轮题材是靠低价小票在带，持续性通常比龙头带动的差；占比低说明是权重或高价龙头在打。"},
    ]

    data = {
        "ok": True, "day": day,
        "lamps": lamps,
        "basis": {
            "cheap_cut": round(cut, 2),
            "cheap_n": len(cheap), "n": len(rows),
            "avg_pct": round(avg_pct, 2) if avg_pct is not None else None,
            "zt_n": len(zt_codes), "cheap_zt": cheap_zt,
            "hist_n": len(h_to),
            "to_hist": [round(x, 2) for x in h_to[-60:]],
        },
        "note": "这三项都是代理指标：真正能定义散户参与度的是新增开户数和搜索热度，本机拿不到。"
                "所以不合成单一分数 —— 合成出来会被当信号用，而它只是三个近似值。",
    }
    _CACHE_RETAIL.update({"day": day, "data": data, "at": now})
    return data


def _hist_start(con, day: str) -> str:
    """近 120 个交易日的起点日期。"""
    r = con.execute(
        "SELECT date FROM (SELECT DISTINCT date FROM bars WHERE date<=? ORDER BY date DESC LIMIT ?) "
        "ORDER BY date ASC LIMIT 1", (day, _HIST_DAYS)).fetchone()
    return r[0] if r else "0000-00-00"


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
    # 回溯窗口必须截到 day 为止。
    #
    # `_days()` 取的是「最近 N 个交易日」，末尾永远是**最新数据日**，与要看的
    # `day` 无关。不截断的话 `_streak()` 会从最新一天往前数 —— 看 12-08 的
    # 连板时把 12-09 的涨幅也数进去了：
    #   · 电科网安 12-03/04/07/08 是 4 板，却因为 12-09 也涨停显示成 5 板
    #   · 12-09 那天没涨停的票直接从「必涨」位置 break，连板数被算成 0
    # 结果是历史日期的连板梯队、最高板、晋级率整片错，而页面看起来完全正常
    # （13 家 2 板、3 家 3 板、1 家 4 板，都像真的）。这是前视，必须截。
    days = [d for d in days if d <= day]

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

    # ---- 位置层：昨天在 20 日区间的哪一段 ----
    # 低位首板和高位加速的风险完全不同。这两列不需要任何新数据源，纯 bars 就能算，
    # 却比「涨了多少」有用得多 —— 涨幅说明发生了什么，位置说明还有多少空间。
    pos = _position([x["code"] for x in zt_list], day, days, con)
    for x in zt_list:
        p = pos.get(x["code"]) or {}
        x["pos20"] = p.get("pos20")
        x["amp20"] = p.get("amp20")

    # ---- 封单强度：只有当日快照才有 ----
    # 封单额 / 流通市值是「封得死不死」的直接度量。拿不到（看的是历史日、
    # 或快照没跑）就整列留空，不写占位 —— 表格一列只允许一种结构。
    # 变量名别叫 seal：下面 `seal = 封板率` 是早就有的名字，撞了就会把封板率覆盖成 dict。
    sealmap = _seal_from_spot(day, {x["code"] for x in zt_list})
    for x in zt_list:
        s = sealmap.get(x["code"]) or {}
        x["limit_up"] = s.get("limit_up")
        x["seal_amt"] = s.get("seal_amt")
        x["seal_ratio"] = s.get("seal_ratio")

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

    # ---- 近 120 日长曲线：情绪周期的「天气预报」 ----
    # 20 日只够看当下，认不出一轮完整的冰点→修复→高潮→退潮。半年窗口才看得出
    # 「现在是在周期的哪个位置」—— 这是打板最需要、也最容易看错的东西。
    hist = _mood_hist(con, names, day)

    # 分位基准：近 250 个交易日的涨停家数。
    # 这里用 SQL 一次聚合出近似值（**不含 ST 修正**）—— 精确算法要逐日取 5500 行、
    # 250 天就是 137 万行，页面首次打开会卡住；而 ST 只占涨停的 6%，
    # 算分位这种「相对位置」完全够用。精确值只在当日与近 20 日趋势里给。
    # 前缀里必须排除 9：920xxx 是北交所（30% 限幅），混进「主板 ≥9.75」会把
    # 涨 10~29% 的北交票全算成涨停 —— 2026-11-27 一天虚增 92 家分位基准。
    _B_MAIN = ("code NOT LIKE '688%' AND substr(code,1,1) NOT IN ('3','4','8','9')")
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
            " SUM(CASE WHEN pct >= ? AND %s THEN 1 ELSE 0 END) + "
            " SUM(CASE WHEN pct >= ? AND code LIKE '92%%' THEN 1 ELSE 0 END) AS n "
            "FROM bars WHERE date >= ? GROUP BY date ORDER BY date"
            % (_B_MAIN, _GEM),
            (LIMIT_MAIN * 100 - EPS, LIMIT_GEM * 100 - EPS,
             LIMIT_BJ * 100 - EPS, cutoff)).fetchall()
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
        "hist": hist,
        # 封单只在「快照日期 == 数据日」时才有；为 False 说明看的是历史日，
        # 整列会空着。前端据此决定要不要解释一句「为什么这列没数」。
        "seal_ok": bool(sealmap),
        "cover": {"days": len(days), "from": days[0], "to": days[-1]},
    }
    _CACHE.update({"day": day, "data": data, "at": now})
    return data


def invalidate() -> None:
    """数据更新后调一次，别让页面拿着旧缓存。"""
    _CACHE.update({"day": "", "data": None, "at": 0.0})
    _CACHE_RETAIL.update({"day": "", "data": None, "at": 0.0})


# --------------------------------------------------------------------------
# 「为什么涨停」：四层证据 + 一段人话
#
# 这一层最容易做错。本项目**没有资讯源**，任何「因为 XX 利好」「受益于 XX 政策」
# 都是编的。所以提示词里禁止消息面归因，只能从盘面反推：
#   身位（第几板、昨天在什么位置）→ 还有没有空间
#   板块（同行业几家涨停、是不是龙头）→ 是个股行为还是板块行为
#   资金（封单占比、换手、量比）→ 封得死不死、还有没有人接力
#   位置（20 日振幅、昨日分位）→ 是低位启动还是高位加速
# 输出仍用【一句话】【凭什么】【看错】三段，与候选榜解读同构，用户不用学两套读法。
# --------------------------------------------------------------------------

def _why_parts(text: str) -> dict:
    """拆三段式。**缺标记时不能返回空** —— 否则整块解读会消失（旧版存档踩过）。

    最差的情况是把整段塞进「一句话」，用户至少还能看到模型说了什么。
    """
    t = str(text or "").strip()
    if not t:
        return {"one": "", "why": "", "wrong": "", "whole": "", "parsed": False}
    marks = ["【一句话】", "【凭什么】", "【看错】"]
    idx = [t.find(m) for m in marks]
    if all(i >= 0 for i in idx):
        one = t[idx[0] + len(marks[0]):idx[1]].strip()
        why = t[idx[1] + len(marks[1]):idx[2]].strip()
        wrong = t[idx[2] + len(marks[2]):].strip()
        return {"one": one, "why": why, "wrong": wrong, "whole": t, "parsed": True}
    if idx[0] >= 0:
        # 只有第一段标记：剩下的都当下半段，别丢
        return {"one": t[idx[0] + len(marks[0]):].strip(),
                "why": "", "wrong": "", "whole": t, "parsed": False}
    return {"one": t[:120], "why": "", "wrong": "", "whole": t, "parsed": False}


def _why_local(x: dict) -> dict:
    """没有模型时的本地解读。只陈述算得出来的东西，不猜原因。

    「一句话」给出这只票在结构上最值得注意的一点：连板高度 / 板块地位 /
    封单强度 / 位置，按信息量排序取第一个成立的。
    """
    board = int(x.get("board") or 1)
    sec_zt = int(x.get("sector_zt") or 1)
    ratio = x.get("seal_ratio")
    pos = x.get("pos20")
    amp = x.get("amp20")

    if board >= 3:
        one = "已经 %d 连板，是这轮情绪的高度票" % board
    elif sec_zt >= 3:
        one = "所在行业今天 %d 家涨停，是板块效应带起来的" % sec_zt
    elif ratio is not None and float(ratio) >= 1:
        one = "封单占流通市值 %.2f%%，封得比较死" % float(ratio)
    elif pos is not None and float(pos) < 30:
        one = "从 20 日低位启动的首板，上方套牢盘少"
    else:
        one = "首板，暂无明显板块共振"

    why = []
    if x.get("is_lead"):
        why.append("是本行业连板最高/成交额最大的那只（板块龙头）")
    if sec_zt >= 2:
        why.append("同行业涨停 %d 家，不是孤立事件" % sec_zt)
    if ratio is not None:
        why.append("封单 %.2f 亿、占流通市值 %.2f%%" % (
            float(x.get("seal_amt") or 0), float(ratio)))
    elif x.get("seal_amt") is None:
        why.append("封单额没有数据（本地快照不覆盖这一日），这里不猜")
    if x.get("turnover") is not None:
        why.append("换手 %.1f%%" % float(x["turnover"]))
    if pos is not None:
        why.append("昨日在 20 日区间的 %.0f 分位" % float(pos))
    if amp is not None:
        why.append("前 20 日振幅 %.1f%%" % float(amp))

    if pos is not None and float(pos) >= 85:
        wrong = "已经贴着 20 日新高，次日开盘不能继续放量上攻就是接力失败，别硬扛。"
    else:
        wrong = "如果明天开盘就跌破今天的涨停价（%.2f），说明封板资金撤了，这个判断不成立。" % float(
            x.get("close") or 0)
    return {"one": one, "why": "；".join(why) or "盘面数据不足",
            "wrong": wrong, "whole": "", "parsed": False, "mode": "local"}


def _why_evidence(x: dict, day: str) -> dict:
    """把一只涨停票整理成「模型能读、人也能核对」的证据 JSON。

    只放算得出来的字段。空缺的显式写 null，不填 0，也不写「暂无」——
    模型看到 null 会知道缺数据，看到 0 会当成真值去推理。

    **不给后复权收盘价**。bars 是后复权口径，电科网安真实 22 元在库里是 176 元；
    把 176 喂给模型，它会在「看错」里写「跌破 171.2」这种在行情软件上根本不存在的价位。
    宁可只给相对量（分位、振幅）和真实涨停价，也不给一个看着精确的错数。
    """
    return {
        "截止日": day,
        "代码": x.get("code"), "名称": x.get("name"), "行业": x.get("industry"),
        "当日涨幅": x.get("pct"),
        "连板数": x.get("board"),
        "本行业今日涨停家数": x.get("sector_zt"),
        "是否板块龙头": bool(x.get("is_lead")),
        "成交额_亿": round(float(x["amount"]) / 1e8, 2) if x.get("amount") else None,
        "换手率": x.get("turnover"),
        "涨停价_元": x.get("limit_up"),
        "封单额_亿": x.get("seal_amt"),
        "封单占流通市值": x.get("seal_ratio"),
        "昨日在20日区间分位": x.get("pos20"),
        "前20日振幅": x.get("amp20"),
        "是否ST": bool(x.get("is_st")),
        "说明": "数据全部来自日线与当日快照。没有消息面、没有公告、没有席位数据，不要编造原因。"
                "除「涨停价_元」外，其余价格类字段都不可引用（库内是后复权口径，与行情软件不一致）。",
    }


def why(code: str, day: str = "", force: bool = False) -> dict:
    """一只涨停票的「为什么涨停」。按需调用，结果按日缓存，不重复烧 token。"""
    snap = snapshot(day)
    if not snap.get("ok"):
        return {"ok": False, "error": snap.get("error") or "没有涨停数据"}
    day = snap["day"]
    row = next((x for x in snap["list"] if str(x["code"]) == str(code).zfill(6)), None)
    if row is None:
        return {"ok": False, "error": "这只票不在 %s 的涨停池里（可能炸板了，看炸板列表）" % day}

    cache = DATA / "zt_why"
    cache.mkdir(parents=True, exist_ok=True)
    f = cache / ("%s_%s.json" % (day, row["code"]))
    if not force and f.exists():
        try:
            import json as _json
            old = _json.loads(f.read_text(encoding="utf-8"))
            if old.get("ok"):
                return old
        except Exception:
            pass

    ev = _why_evidence(row, day)
    out = {"ok": True, "day": day, "code": row["code"], "name": row.get("name"),
           "evidence": ev}
    try:
        import llm
        c = llm._cfg()
        if llm.configured(c) and c.get("enabled"):
            import json as _json
            msg = [
                {"role": "system", "content":
                    "你是 A 股短线交易员，只根据给定盘面数据说话。三条硬规矩：\n"
                    "1. 严禁编造消息面：「利好」「政策」「业绩」「传闻」「签订」「重组」这类词一个都不许出现，"
                    "你拿不到资讯，编出来的每一条都是假的。\n"
                    "2. 【一句话】必须是一句人话结论，不超过 40 字，最多带一个数字。"
                    "不许把「4 连板 + 板块龙头 + 5 家涨停 + 19% 换手」堆成一句话，那是把数据念一遍，不是判断。\n"
                    "3. 不要引用任何绝对价位，除非 JSON 里给了「涨停价_元」。库里的价格是后复权口径，"
                    "和行情软件对不上，编出来的数字会害人。\n"
                    "输出必须是三段，用这三个标记开头：\n"
                    "【一句话】这只票今天涨停在结构上最核心的原因\n"
                    "【凭什么】2~3 条证据，每条不超过 40 字，必须对上给定 JSON 里的数字\n"
                    "【看错】什么情况说明判断失效，写信号不写价位"},
                {"role": "user", "content": _json.dumps(ev, ensure_ascii=False)},
            ]
            r = llm.chat(msg, max_tokens=900)
            if r.get("ok") and str(r.get("content") or "").strip():
                parts = _why_parts(r["content"])
                out.update(parts)
                out["mode"] = "llm"
                out["model"] = r.get("model")
                # 模型被截断时「看错」常常是空的。三段必须齐 —— 缺最后一段，
                # 用户拿到的就是一句没有失效条件的结论，比不给还危险。
                if not out.get("wrong"):
                    out["wrong"] = _why_local(row)["wrong"]
            else:
                out.update(_why_local(row))
                out["warning"] = "模型没返回有效内容（%s），下面是按盘面数据拼的本地解读。" % (
                    str(r.get("error") or "空响应")[:80])
        else:
            out.update(_why_local(row))
            out["warning"] = "LLM 未启用，下面是按盘面数据拼的本地解读（只陈述数字，不猜原因）。"
    except Exception as e:                                   # noqa: BLE001
        out.update(_why_local(row))
        out["warning"] = "解读调用失败（%s），已回退本地规则。" % str(e)[:120]

    try:
        import json as _json
        f.write_text(_json.dumps(out, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return out
