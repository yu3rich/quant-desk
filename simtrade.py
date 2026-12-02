# -*- coding: utf-8 -*-
"""
QuantDesk · 模拟账户自动交易（sim trade）

为什么要有这一层：
  「目标持仓」页只回答「现在该持有什么」，回答不了三件事：
    1) 真的按计划成交了吗？成交价多少？滑点吃掉多少？
    2) 三个不同风格的账户各跑一套约束，一个月后谁更好？
    3) 哪些单子该让系统自己拍，哪些必须人来点一下？

  这一层补的就是这三件事：账户状态 + T+1 撮合 + 人工干预闸门。
  策略代码仍然只有一份（screener → mlmodel → funnel → portfolio.target），
  所以模拟盘的成交和回测是同一套判断，不存在「两套逻辑对不上」。

与实盘账本的关系：
  · 不读不写 ledger_days / fills / orders / flows（那是用户手工记账）
  · 不 import emtlink 的任何下单接口，永远不下真实委托
  · 全部落在 sim_* 表，删账户即清空，不留孤儿行

撮合口径（与 quant.run_backtest 完全一致，Gate B 的前提）：
  信号 T 日收盘产生 → T+1 开盘成交
  一字板不可成交（买涨停 / 卖跌停）→ 委托转 expired
  100 股整手、佣金有最低值、印花税卖出单边、过户费双边、滑点双边
"""
from __future__ import annotations

import datetime as dt
import math

import pandas as pd

import store

# --------------------------------------------------------------------------
# 默认值：账户参数 / 持股偏向 / 人工闸门
# --------------------------------------------------------------------------

# 账户级组合参数，键名与 portfolio.DEFAULTS 对齐，直接透传给 portfolio.target
PARAM_DEFAULT = {"mode": "equal", "max_w": 0.10, "ind_cap": 0.30,
                 "turnover_cap": 0.60, "min_trade": 2000, "lot": 100,
                 "cash_floor": 0.03, "topk": 10, "n_drop": 0,
                 "risk_pct": 0.01, "atr_mult": 2.0, "kelly_scale": 0.25,
                 # 候选来源：self=账户自己跑漏斗（可用行业禁配/市值档等全部风格约束）；
                 # rank=直接跟随工作台当日「选股排行」，风格只能在榜单上二次过滤。
                 # 两种口径都保留，是为了能对比「自己的漏斗」和「人工看过的榜单」谁更好。
                 "source": "self",
                 # 做T（反T）自动执行。与 llm.t0 分开：那个是「要不要问 AI」，
                 # 这个是「要不要真的下单」。分开的原因是一次只想改一个。
                 "t0_auto": False,          # 盘中自动做T（默认关，开了才会动钱）
                 "t0_ratio": 0.34,          # 每次卖底仓的比例（1/3）
                 "t0_rounds": 1,            # 每票每日最多做几轮
                 "t0_min_range": 1.5,       # 当日振幅低于此值（%）不做——没空间覆盖费用
                 "t0_gain": 0.8,            # 现价距昨收至少涨这么多（%）才算在高位
                 # 自主风控出场（simauto.py）：盘中每分钟检查，触发即按现价卖。
                 # 与做T 分开：做T 是「持仓不变赚差价」，风控是「真的减仓」，两者的
                 # 触发条件和后果完全不同，共用一个开关会让用户没法只关其中一个。
                 "risk_auto": True,         # 盘中风控自动出场（默认开，这是保命的那层）
                 "stop_loss": 8.0,          # 相对持仓成本跌这么多（%）止损
                 "take_profit": 20.0,       # 浮盈达到这么多（%）才启动移动止盈
                 "trail": 6.0,              # 启动后从持仓期最高价回落这么多（%）卖出
                 "review_daily": True,      # 每日轻量复查（不在候选池/深检负面的票）
                 # AI 复核：五个开关分开，因为它们的代价和风险完全不同
                 #   check    下单复核（每轮都跑，会拖慢一轮 1~2 分钟）
                 #   positions 持仓复查（只在手动点的时候跑）
                 #   t0       做T判断（盘中，AI 可否决做T卖出）
                 #   deep     持仓深度体检（收盘后跑单股分析，结论影响次日下单）
                 #   watch    盘中持仓复查（只在风控触发/权重偏离过大时问一次）
                 # check/positions/t0 默认关：未配置 LLM 时它们什么也不做，开了也不该是默认态。
                 # deep/watch 默认开：两者都是「触发式」，不会每分钟烧 token，且未配置
                 # LLM 时会返回 skipped，不会阻塞主流程。
                 "llm": {"check": False, "positions": False, "t0": False,
                         "deep": True, "watch": True}}

# 持股偏向：全部映射到现有漏斗/组合参数，不引入新模型
STYLE_DEFAULT = {"no_industry": [],          # 禁配行业（如 ["银行","房地产"]）
                 "prefer_industry": [],      # 超配行业（给分数加成，不是硬约束）
                 "prefer_boost": 1.06,       # 超配行业的分数乘数
                 "cap": "all",               # all / large / mid / small（总市值亿元）
                 "pe_band": "all",           # all / low / mid / high
                 "hold": 10,                 # 持有期偏好（交易日），决定再平衡节奏
                 "funnel": {}}               # 追加的漏斗开关（如 {"st": True}）

# 人工闸门：hybrid 模式下命中任意一条就抛给人
GUARD_DEFAULT = {"max_order_pct": 0,      # 单笔金额占账户 % 超过就抛（0=关）
                 "max_turnover_pct": 0,   # 单轮换手 % 超过就抛（0=关）
                 "first_build": True,     # 从空仓首次建仓整批抛
                 "full_exit": True,       # 清仓某只（权重归零）抛
                 "drawdown_pct": 0,       # 账户回撤超过 % 就抛（0=关）
                 "low_confidence": 0,     # Top1 与 TopN 边界分差 < 此值就抛（0=关）
                 "new_position": False}   # 新开仓（原来没有这只票）抛

AUTO_MODES = {"auto": "全自动", "hybrid": "命中阈值才确认", "manual": "全部人工确认"}
CAP_BANDS = {"all": (0, 1e9), "large": (300, 1e9), "mid": (80, 300), "small": (0, 80)}
CAP_LABEL = {"all": "不限", "large": "大盘（≥300亿）", "mid": "中盘（80-300亿）",
             "small": "小盘（<80亿）"}
PE_BANDS = {"all": None, "low": (0, 20), "mid": (20, 50), "high": (50, 1e9)}
PE_LABEL = {"all": "不限", "low": "低估值（PE<20）", "mid": "中估值（20-50）",
            "high": "高估值（>50）"}

ORDER_STATES = ("pending_confirm", "approved", "filled", "rejected", "cancelled", "expired")
STATE_LABEL = {"pending_confirm": "待确认", "approved": "已批准", "filled": "已成交",
               "rejected": "已否决", "cancelled": "已撤销", "expired": "未成交过期"}


def _now() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _f(v, d: float = 0.0) -> float:
    try:
        x = float(v)
        return x if math.isfinite(x) else d
    except (TypeError, ValueError):
        return d


def _i(v, d: int = 0) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return d


def _code(c) -> str:
    """统一成 6 位纯数字。bars 表就是 6 位，只有 index_bars 用 sh.000300。"""
    s = str(c or "").strip()
    if "." in s:
        s = s.split(".")[-1]
    return s.zfill(6) if s else ""


# --------------------------------------------------------------------------
# 行情：某日开盘/前收、最新收盘
# --------------------------------------------------------------------------

def _bars(code: str, n: int = 60) -> list[tuple]:
    return store.bars_tail(_code(code), n)


def bar_at(code: str, date: str, lookback: int = 40) -> dict | None:
    """取 date 当天的开/收 + 前一根收盘。

    为什么需要前收：一字板判断用的是「开盘相对前收的涨跌幅」，
    没有前收就只能拿当日 pct（那是收盘相对前收），会漏掉「开盘涨停但收盘打开」
    的票 —— 那种票开盘买不进，但收盘涨幅看着正常，照买就是虚假成交。
    """
    rows = _bars(code, lookback)
    if not rows:
        return None
    date = str(date or "")[:10]
    idx = None
    for i, r in enumerate(rows):
        if str(r[0])[:10] == date:
            idx = i
            break
    if idx is None:
        return None
    r = rows[idx]
    prev = rows[idx - 1][4] if idx > 0 else 0.0
    return {"date": str(r[0])[:10], "open": _f(r[1]), "high": _f(r[2]),
            "low": _f(r[3]), "close": _f(r[4]), "prev_close": _f(prev),
            "pct": _f(r[8 - 1])}


def last_close(code: str) -> float:
    rows = _bars(code, 2)
    return _f(rows[-1][4]) if rows else 0.0


def price_map(codes: list[str], date: str = "") -> dict[str, float]:
    """批量取收盘价：date 为空取最新一根，否则取那天（找不到回退最新）。"""
    out = {}
    for c in codes:
        c = _code(c)
        if not c:
            continue
        if date:
            b = bar_at(c, date, 8)
            if b and b["close"] > 0:
                out[c] = b["close"]
                continue
        px = last_close(c)
        if px > 0:
            out[c] = px
    return out


def _bench_curve(start: str, end: str) -> list[tuple[str, float]]:
    try:
        return store.index_series("sh.000300", start, end) or []
    except Exception:
        return []


# --------------------------------------------------------------------------
# 账户
# --------------------------------------------------------------------------

def account_defaults() -> dict:
    return {"params": dict(PARAM_DEFAULT), "style": dict(STYLE_DEFAULT),
            "guards": dict(GUARD_DEFAULT), "auto_mode": "auto", "status": "active",
            "initial_capital": 1000000.0}


def _clamp_params(pm: dict) -> dict:
    """新增参数的取值范围收一次口，create / update 共用。

    只在 update 里收口是不够的：建账户时页面同样能提交 params，手输 0.9 会让
    做T一次卖掉九成底仓，买不回来就等于清仓，而页面上不会报任何错。
    """
    if not isinstance(pm, dict):
        return pm
    if "t0_ratio" in pm:
        pm["t0_ratio"] = min(0.5, max(0.1, _f(pm["t0_ratio"], 0.34)))
    if "t0_rounds" in pm:
        pm["t0_rounds"] = max(0, min(3, _i(pm["t0_rounds"], 1)))
    if "t0_min_range" in pm:
        pm["t0_min_range"] = max(0.0, min(10.0, _f(pm["t0_min_range"], 1.5)))
    if "t0_gain" in pm:
        pm["t0_gain"] = max(0.0, min(10.0, _f(pm["t0_gain"], 0.8)))
    # 风控参数：止损太窄（<2%）等于每天被噪音洗出去，太宽（>30%）等于没有；
    # 移动止盈的回落幅度必须小于启动阈值，否则「刚够 20% 就卖」不是移动止盈而是硬止盈。
    if "stop_loss" in pm:
        pm["stop_loss"] = max(2.0, min(30.0, _f(pm["stop_loss"], 8.0)))
    if "take_profit" in pm:
        pm["take_profit"] = max(5.0, min(100.0, _f(pm["take_profit"], 20.0)))
    if "trail" in pm:
        pm["trail"] = max(1.0, min(30.0, _f(pm["trail"], 6.0)))
    if "take_profit" in pm or "trail" in pm:
        tp, tr = _f(pm.get("take_profit"), 20.0), _f(pm.get("trail"), 6.0)
        if tr >= tp:
            pm["trail"] = round(tp * 0.5, 2)
    return pm


def create(rec: dict) -> dict:
    """建账户：从纯现金起步（用户选的口径）。

    起点不带历史持仓的理由：净值曲线要能直接读成「这套参数赚了多少」。
    带着别人的成本价起跑，第一天的浮盈就已经包含了建仓前的行情。
    """
    d = account_defaults()
    cap = _f(rec.get("initial_capital") or d["initial_capital"])
    if cap <= 0:
        return {"ok": False, "error": "初始资金必须大于 0"}
    body = {"name": str(rec.get("name") or "").strip() or ("账户%d" % (len(store.sim_account_list()) + 1)),
            "initial_capital": cap, "cash": cap,
            "auto_mode": str(rec.get("auto_mode") or "auto"),
            "status": "active",
            "params": _clamp_params({**d["params"],
                                     **{k: v for k, v in (rec.get("params") or {}).items()
                                        if k in PARAM_DEFAULT}}),
            "style": {**d["style"], **{k: v for k, v in (rec.get("style") or {}).items()
                                       if k in STYLE_DEFAULT}},
            "guards": {**d["guards"], **{k: v for k, v in (rec.get("guards") or {}).items()
                                         if k in GUARD_DEFAULT}},
            "note": str(rec.get("note") or "")}
    if body["auto_mode"] not in AUTO_MODES:
        return {"ok": False, "error": "未知的自动模式：%s" % body["auto_mode"]}
    if str(body["params"].get("source")) not in ("self", "rank"):
        return {"ok": False, "error": "未知的候选来源：%s" % body["params"].get("source")}
    try:
        aid = store.sim_account_put(body)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "id": aid, "account": store.sim_account_get(aid)}


def update(patch: dict) -> dict:
    aid = _i(patch.get("id"))
    if not aid:
        return {"ok": False, "error": "缺少账户 id"}
    old = store.sim_account_get(aid)
    if not old:
        return {"ok": False, "error": "账户不存在"}
    body = {"id": aid}
    for k in ("name", "auto_mode", "status", "note"):
        if k in patch:
            body[k] = patch[k]
    if str(body.get("auto_mode") or old["auto_mode"]) not in AUTO_MODES:
        return {"ok": False, "error": "未知的自动模式：%s" % body.get("auto_mode")}
    # 参数类字段做「合并」而不是替换：页面只发改动的那一项时，
    # 其余项必须保留，否则一次改单票上限就把权重方式重置成等权。
    for k, allowed in (("params", PARAM_DEFAULT), ("style", STYLE_DEFAULT),
                       ("guards", GUARD_DEFAULT)):
        if isinstance(patch.get(k), dict):
            body[k] = {**(old.get(k) or {}), **{kk: vv for kk, vv in patch[k].items()
                                                if kk in allowed}}
    # params.llm 是嵌套 dict：只传 {check:true} 时，positions / t0 必须沿用旧值。
    # 顶层合并会把整个 llm 换掉，页面上表现为「开了下单复核，做T建议自己关了」。
    if isinstance(body.get("params"), dict) and isinstance(patch.get("params"), dict):
        pl = patch["params"].get("llm")
        if isinstance(pl, dict):
            body["params"]["llm"] = {**(PARAM_DEFAULT["llm"]),
                                     **((old.get("params") or {}).get("llm") or {}),
                                     **{kk: bool(vv) for kk, vv in pl.items()
                                        if kk in PARAM_DEFAULT["llm"]}}
    # 新增参数的取值范围在这里收一次口：前端是数字框，手输 0.9 会让做T一次卖掉
    # 九成底仓，买不回来就等于清仓，而页面上不会报任何错。
    pm = body.get("params") if isinstance(body.get("params"), dict) else {}
    if "source" in pm and str(pm["source"]) not in ("self", "rank"):
        return {"ok": False, "error": "未知的候选来源：%s" % pm["source"]}
    _clamp_params(pm)
    try:
        store.sim_account_put(body)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "account": store.sim_account_get(aid)}


def remove(aid: int) -> dict:
    a = store.sim_account_get(_i(aid))
    if not a:
        return {"ok": False, "error": "账户不存在"}
    n = store.sim_account_delete(_i(aid))
    return {"ok": True, "deleted": a.get("name"), "rows": n}


def positions_of(aid: int, date: str = "") -> list[dict]:
    """持仓 + 现价 + 浮盈。供估值、目标生成、页面三处共用同一份口径。

    date 非空时持仓只算到那天（含），价格也用那天的收盘 ——
    补算历史净值时不能拿今天的持仓和今天的价去估上周。
    """
    pos = store.sim_positions(_i(aid), until=date)
    if not pos:
        return []
    codes = [p["code"] for p in pos]
    pmap = price_map(codes, date)
    names = _names(codes)
    try:
        import industry
        indmap = industry.load_map()
    except Exception:
        indmap = {}
    out = []
    for p in pos:
        px = pmap.get(p["code"]) or p["cost"]
        qty = int(p["qty"])
        mv = qty * px
        cost_amt = qty * p["cost"]
        out.append({"code": p["code"], "name": names.get(p["code"]) or p["code"],
                    "qty": qty, "cost": round(p["cost"], 3),
                    "price": round(px, 3), "mv": round(mv, 2),
                    "pnl": round(mv - cost_amt, 2),
                    "pnl_pct": round((px / p["cost"] - 1) * 100, 2) if p["cost"] > 0 else 0.0,
                    "realized": round(p["realized"], 2), "fees": round(p["fees"], 2),
                    # 行业要给出去：AI 复核判断「同行业已重仓 / 重复押注」靠的就是它，
                    # 只给代码和权重的话 LLM 只能瞎猜。
                    "industry": indmap.get(p["code"], ""),
                    # 模拟盘不区分 T+1 可卖：撮合总是先卖后买，
                    # 当天买入的票当天不会被卖，约束天然成立。
                    "avail": qty})
    out.sort(key=lambda x: -x["mv"])
    return out


def avail_of(aid: int, code: str, date: str) -> int:
    """T+1 可卖量 = 现持仓 − 当日买入。

    做T卖出只能用这个数。`positions_of()` 里 avail 直接等于 qty 是给日频用的
    （撮合天然「先卖后买」且信号日早于成交日，当天买入的票不会被卖），
    盘中做T打破了这个前提：10 点买的 14 点就想卖，那就是 T+0，A 股不允许。
    """
    code = _code(code)
    qty = 0
    for p in store.sim_positions(_i(aid)):
        if p["code"] == code:
            qty = int(p["qty"])
            break
    if qty <= 0:
        return 0
    return max(0, qty - int(store.sim_bought_on(_i(aid), date).get(code) or 0))


def rank_codes(as_of: str = "") -> tuple[list[str], str]:
    """工作台当日「选股排行」的代码列表。返回 (codes, 实际用的日期)。

    账户的 source=rank 模式靠它把候选池收窄到人工看过的那份榜单上，
    但仍用自己的参数做权重/行业上限 —— 榜单回答「买什么」，账户回答「买多少」。
    """
    try:
        df = store.picks_frame()
    except Exception:
        return [], ""
    if df is None or df.empty:
        return [], ""
    days = sorted({str(x) for x in df["as_of"] if str(x)})
    if not days:
        return [], ""
    day = str(as_of or "")[:10]
    if day not in days:
        day = days[-1]
    sub = df[df["as_of"] == day]
    return [str(c).zfill(6) for c in sub["code"]], day


def _names(codes: list[str]) -> dict[str, str]:
    try:
        import screener
        uni = screener._universe_names()
        out = {}
        for c in codes:
            e = uni.get(_code(c)) or {}
            out[_code(c)] = str(e.get("name") or "")
        return out
    except Exception:
        return {}


def _llm_cfg(a: dict) -> dict:
    """生效的 llm 开关（与 PARAM_DEFAULT 合并）。

    老账户的 params 里根本没有 llm 这个键，直接 `a["params"]["llm"]` 会 KeyError，
    直接 `.get("llm", {})` 会让「默认开」的深度体检在页面上显示成关。
    """
    return {**PARAM_DEFAULT["llm"], **((a.get("params") or {}).get("llm") or {})}


def _params_of(a: dict) -> dict:
    """账户的**生效**参数，不是库里存的那份增量。

    页面靠这个渲染设置区：返回增量的话，「默认开」的开关会显示成关，
    用户以为没开、实际在跑 —— 这类不一致比参数本身错了更难发现。
    """
    p = {**PARAM_DEFAULT, **((a or {}).get("params") or {})}
    p["llm"] = _llm_cfg(a or {})
    return p


def state(aid: int, date: str = "") -> dict:
    """账户状态：现金 / 市值 / 总资产 / 累计收益 / 回撤。"""
    a = store.sim_account_get(_i(aid))
    if not a:
        return {}
    pos = positions_of(aid, date)
    mv = sum(p["mv"] for p in pos)
    cash = _f(a.get("cash"))
    total = cash + mv
    init = _f(a.get("initial_capital")) or 1.0
    nav = store.sim_nav_list(aid, 400)
    peak = max([total] + [x["total"] for x in nav if _f(x.get("total")) > 0]) if nav else total
    dd = (total / peak - 1) * 100 if peak > 0 else 0.0
    last = store.sim_nav_last(aid)
    day_pnl = total - _f(last.get("total")) if last else 0.0
    return {"id": a["id"], "name": a["name"], "auto_mode": a["auto_mode"],
            "status": a["status"], "params": _params_of(a), "style": a["style"],
            "guards": a["guards"], "initial_capital": round(init, 2),
            "cash": round(cash, 2), "mv": round(mv, 2), "total": round(total, 2),
            "nav": round(total / init, 4), "pnl": round(total - init, 2),
            "pnl_pct": round((total / init - 1) * 100, 2),
            "drawdown_pct": round(dd, 2), "day_pnl": round(day_pnl, 2),
            "positions": len(pos), "cash_pct": round(cash / total * 100, 2) if total > 0 else 100.0,
            "note": a.get("note") or "", "created": a.get("created") or ""}


def accounts() -> list[dict]:
    return [state(a["id"]) for a in store.sim_account_list()]


# --------------------------------------------------------------------------
# 账户级选股：共用打分，各自过滤
# --------------------------------------------------------------------------

_SNAP_CACHE: dict = {"k": None, "v": None}


def _snapshot(as_of: str = "", scope: str = "cached", limit: int = 0):
    """全市场横截面快照。多账户共用一份 —— 建快照 + 打分是这条链上最贵的两步
    （全市场 5000 行约 7 秒），按账户各跑一遍会让「加一个账户」变成线性变慢。
    账户之间真正不同的是漏斗、风格、TopN、权重，那些都在打分之后。"""
    key = (str(as_of or "")[:10], str(scope), int(limit))
    if _SNAP_CACHE.get("k") == key and _SNAP_CACHE.get("v") is not None:
        return _SNAP_CACHE["v"]
    import screener
    built = screener.build_snapshot(scope=scope, as_of=as_of or None, limit=limit)
    if not built.get("ok"):
        return None, built
    _SNAP_CACHE["k"], _SNAP_CACHE["v"] = key, built
    return built, {}


def apply_style(df: pd.DataFrame, style: dict) -> tuple[pd.DataFrame, dict]:
    """持股偏向过滤。返回（保留的横截面, 剔除统计）。

    全部用现有列，不引入新因子：
      no_industry   剔除指定行业
      prefer_industry 给分数乘一个加成（软偏好，不是硬约束——硬约束会让
                    某个行业整体消失，回撤时无法分散）
      cap / pe_band 按总市值、PE(TTM) 取区间
    缺数据的票一律放行：未知不等于不合格，这是全项目的漏斗原则。
    """
    import screener
    st = {**STYLE_DEFAULT, **(style or {})}
    dropped: dict[str, int] = {}
    out = df
    no_ind = [str(x).strip() for x in (st.get("no_industry") or []) if str(x).strip()]
    if no_ind and "industry" in out.columns:
        m = out["industry"].astype(str).isin(no_ind)
        if m.any():
            dropped["行业禁配"] = int(m.sum())
            out = out[~m]
    cap = str(st.get("cap") or "all")
    if cap in CAP_BANDS and cap != "all":
        if "total_mv" not in out.columns:
            try:
                out, _d = screener.attach_market_cap(out)
            except Exception:
                pass
        if "total_mv" in out.columns:
            lo, hi = CAP_BANDS[cap]
            v = pd.to_numeric(out["total_mv"], errors="coerce")
            m = v.notna() & ((v < lo) | (v > hi))
            if m.any():
                dropped["市值档"] = int(m.sum())
                out = out[~m]
    pe_band = str(st.get("pe_band") or "all")
    if pe_band in PE_BANDS and PE_BANDS[pe_band]:
        if "pe_ttm" not in out.columns:
            try:
                out, _d = screener.attach_market_cap(out)
            except Exception:
                pass
        if "pe_ttm" in out.columns:
            lo, hi = PE_BANDS[pe_band]
            v = pd.to_numeric(out["pe_ttm"], errors="coerce")
            m = v.notna() & ((v <= lo) | (v > hi))
            if m.any():
                dropped["估值档"] = int(m.sum())
                out = out[~m]
    prefer = [str(x).strip() for x in (st.get("prefer_industry") or []) if str(x).strip()]
    if prefer and "industry" in out.columns and "score" in out.columns:
        boost = _f(st.get("prefer_boost"), 1.06)
        m = out["industry"].astype(str).isin(prefer)
        if m.any():
            out = out.copy()
            out.loc[m, "score"] = pd.to_numeric(out.loc[m, "score"], errors="coerce") * boost
            dropped["超配加成"] = -int(m.sum())
    return out, dropped


def pick_for(acct: dict, as_of: str = "", snap=None) -> dict:
    """给一个账户跑完整选股链路，返回候选与决策档案。

    与 /api/screen/run 的区别只有两处：风格过滤插在打分之后、漏斗之前；
    漏斗开关和 TopN 取账户自己的配置。
    """
    import screener
    import mlmodel
    style = {**STYLE_DEFAULT, **(acct.get("style") or {})}
    params = {**PARAM_DEFAULT, **(acct.get("params") or {})}
    if snap is None:
        snap, err = _snapshot(as_of)
        if snap is None:
            return {"ok": False, "error": (err or {}).get("error", "快照生成失败"), **(err or {})}
    rows = snap.get("rows") or []
    if not rows:
        return {"ok": False, "error": "快照为空"}
    r = mlmodel.score_snapshot(rows, use_model=True, snapshot_meta=snap, neutral="auto")
    if not r.get("ok"):
        return {"ok": False, "error": r.get("error") or "打分失败"}
    scored = pd.DataFrame(r.pop("rows", []))
    if scored.empty:
        return {"ok": False, "error": "打分结果为空"}
    as_of = str(r.get("as_of") or snap.get("as_of") or "")[:10]
    scored, style_dropped = apply_style(scored, style)
    if scored.empty:
        return {"ok": False, "error": "持股偏向过滤后没有剩余样本，请放宽行业禁配/市值档/估值档",
                "style_dropped": style_dropped, "as_of": as_of}
    # 跟随「每日选股排行」：把候选池收窄到工作台当日榜单，再走自己的风格/漏斗。
    # 用交集而不是直接拿榜单那几行，是因为榜单表里只有 code/name/industry/score/close，
    # 没有总市值和 PE，风格过滤（市值档/估值档）会静默失效。
    src = str(params.get("source") or "self")
    rank_note: dict = {}
    if src == "rank":
        codes, rday = rank_codes(as_of)
        if not codes:
            return {"ok": False,
                    "error": "工作台还没有选股排行，先在「选股工作台」跑一次，或把候选来源改回「自己跑漏斗」"}
        cc = scored["code"].astype(str).str.zfill(6) if "code" in scored.columns else None
        if cc is None:
            return {"ok": False, "error": "打分结果缺少 code 列，无法跟随排行榜"}
        scored = scored[cc.isin(set(codes))]
        rank_note = {"source": "rank", "rank_as_of": rday, "rank_n": len(codes)}
        if scored.empty:
            return {"ok": False, "as_of": as_of, "style_dropped": style_dropped,
                    "error": "排行榜里的票全部被持股偏向剔除（禁配行业/市值档/估值档），"
                             "请放宽风格约束或改用「自己跑漏斗」"}
    fcfg = dict(style.get("funnel") or {})
    kept, stages, killed = screener.funnel(scored, fcfg, detail=True)
    if kept.empty:
        return {"ok": False, "error": "漏斗过滤后没有剩余样本", "funnel": stages,
                "as_of": as_of, "style_dropped": style_dropped}
    topn = max(1, min(_i(params.get("topk"), 10), 100))
    sel = screener.select(kept, topn=topn, cap=screener.INDUSTRY_CAP_DEFAULT)
    picks = sel.get("picked") or []
    for i, c in enumerate(picks, 1):
        c["rank"] = i
        c["funnel_stage"] = "保留"
    # 置信度：Top1 与「刚好入选的最后一只」的分差。分差过小说明模型对边界不敏感，
    # 这种时候的调仓更像在拟合噪音，值得让人看一眼。
    gap = 0.0
    if len(picks) >= 2:
        gap = _f(picks[0].get("score")) - _f(picks[-1].get("score"))
    return {"ok": True, "as_of": as_of, "picks": picks, "topn": topn,
            "score_gap": round(gap, 4), "funnel": stages,
            "style_dropped": style_dropped, **rank_note,
            "killed": [{"code": k, "stage": v} for k, v in list(killed.items())[:2000]],
            "engine": r.get("engine"), "warn": r.get("warning") or "",
            "snapshot": {"as_of": as_of, "rows": len(rows)}}


# --------------------------------------------------------------------------
# 目标持仓与委托
# --------------------------------------------------------------------------

def _due(acct: dict, as_of: str) -> tuple[bool, str]:
    """持有期偏好决定再平衡节奏：hold=10 表示大约每 10 个交易日才调一次。

    不是硬性日历：只按「距上次生成委托的自然日」估算，
    因为本地没有权威交易日历，而多等一天/早一天的代价远小于维护一张日历表。
    """
    hold = max(1, _i((acct.get("style") or {}).get("hold"), 10))
    prev = store.sim_decision_list(acct["id"], limit=1, kind="plan")
    if not prev:
        return True, "首次建仓"
    last = str(prev[0].get("as_of") or "")[:10]
    if not last or not as_of:
        return True, ""
    try:
        d1 = dt.date.fromisoformat(last)
        d2 = dt.date.fromisoformat(as_of[:10])
    except ValueError:
        return True, ""
    need = max(1, int(round(hold * 7 / 5.0)))
    gap = (d2 - d1).days
    if gap >= need:
        return True, "距上次调仓 %d 天（持有期约 %d 日）" % (gap, hold)
    # 「1 天 < 14 天」读起来像在陈述一个显而易见的事实，看不出「还差多少」。
    # 直接给差值，用户一眼知道下次调仓是哪天。
    return False, "持有期未到：距上次调仓 %d 天，还差 %d 天（按自然日折算）" % (
        gap, max(0, need - gap))


def plan(aid: int, as_of: str = "", force: bool = False, record: bool = True) -> dict:
    """生成一轮目标持仓与委托。

    默认遵守持有期节奏（force=True 可跳过）。委托落库后状态由 auto_mode 决定：
      auto    → approved（次日直接撮合）
      hybrid  → 命中 guards 的 pending_confirm，其余 approved
      manual  → 全部 pending_confirm
    """
    import portfolio
    a = store.sim_account_get(_i(aid))
    if not a:
        return {"ok": False, "error": "账户不存在"}
    if a.get("status") != "active":
        return {"ok": False, "error": "账户已暂停"}
    st = state(aid)
    as_of = str(as_of or store.data_day() or "")[:10]
    if not as_of:
        return {"ok": False, "error": "还没有行情数据日，先更新行情"}
    if not force:
        ok, why = _due(a, as_of)
        if not ok:
            return {"ok": True, "skipped": True, "reason": why, "as_of": as_of,
                    "orders": [], "account": st}
    picked = pick_for(a, as_of)
    if not picked.get("ok"):
        return {**picked, "account": st}
    cand = picked["picks"]
    cur = positions_of(aid, as_of)
    # portfolio.target 需要 close_real/close 才有价；候选里带的是 close_real
    res = portfolio.target(cand, capital=st["total"], current=cur,
                           patch={**PARAM_DEFAULT, **(a.get("params") or {})},
                           price_of=price_map([c["code"] for c in cand] +
                                              [p["code"] for p in cur], as_of),
                           save_plan=False)
    if not res.get("ok"):
        return {**res, "account": st, "as_of": as_of}
    ctx = _ctx(a, st, res, picked, as_of)
    # 同一信号日重复跑：先把上一轮还没成交的单撤掉，避免「跑两次两倍仓」
    store.conn().execute(
        "UPDATE sim_order SET status='cancelled', note='同一信号日重新生成，旧委托撤销' "
        "WHERE account_id=? AND as_of=? AND status IN ('pending_confirm','approved')",
        (_i(aid), as_of))
    store.conn().commit()
    orders = []
    for row in (res.get("buys") or []) + (res.get("sells") or []):
        o = _order_from_row(a, row, as_of, ctx, picked)
        if not o:
            continue
        orders.append(o)
    # ---- AI 复核（可选，默认关）----
    # 只复核**买单**：卖单是执行既定目标持仓（减仓/清仓），LLM 拦卖单的风险
    # 比拦买单大得多 —— 该减的没减掉，风险是留在账上的。
    # 结论为 drop 时**转人工确认**，不是直接删单：一次误判少买一只，
    # 和「系统自己决定不买」是两种完全不同的责任边界。
    llm_res: dict = {}
    if _llm_cfg(a).get("check"):
        try:
            import simreview
            llm_res = simreview.review_orders(a, cand,
                                              [o for o in orders if o["side"] == "buy"],
                                              cur, as_of)
            _apply_llm_drop(orders, llm_res)
        except Exception as e:                         # noqa: BLE001
            # LLM 挂了不能让整轮调仓失败：主流程照常，只在页面标注「本轮没复核」
            llm_res = {"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:160])}
    # ---- 持仓深度体检结论（收盘后那份）----
    # 只做**单向**影响：判负面 → 补一张卖出单。反向（判正面就不卖）刻意不做 ——
    # 「模型说该减、AI 说别减」时，留着仓位的风险比卖掉更大，而做T/调仓随时能买回来。
    deep_res: dict = {}
    if _llm_cfg(a).get("deep"):
        try:
            import simreview
            deep_res = _apply_deep_sell(a, simreview.deep_verdicts(a, as_of),
                                        orders, cur, as_of)
        except Exception as e:                         # noqa: BLE001
            deep_res = {"ok": False,
                        "error": "%s: %s" % (type(e).__name__, str(e)[:160])}
    if record:
        # 目标权重一并存下：决策表有「目标权重」一列，不存就只能空着或让前端
        # 用「委托股数×参考价/资金」反算 —— 反算出来的数和组合优化给的权重
        # 会差一点（整手取整、单票上限截断），两个来源的数字对不上最难解释。
        wmap = {str(r.get("code")): r.get("weight") for r in (res.get("rows") or [])}
        store.sim_decision_put({"account_id": aid, "as_of": as_of, "kind": "plan",
                                "payload": {"picks": [{"code": c.get("code"),
                                                       "name": c.get("name"),
                                                       "score": c.get("score"),
                                                       "rank": c.get("rank"),
                                                       "w": wmap.get(str(c.get("code"))),
                                                       "industry": c.get("industry")}
                                                      for c in cand],
                                            "funnel": picked.get("funnel"),
                                            "style_dropped": picked.get("style_dropped"),
                                            "score_gap": picked.get("score_gap"),
                                            "killed": picked.get("killed"),
                                            "target": {"capital": res.get("capital"),
                                                       "invested": res.get("invested"),
                                                       "cash_left": res.get("cash_left"),
                                                       "turnover": res.get("turnover"),
                                                       "fee": res.get("fee")},
                                            "orders": [{"code": o["code"], "side": o["side"],
                                                        "qty": o["qty"], "status": o["status"],
                                                        "need_human": o["need_human"],
                                                        "human_reason": o["human_reason"]}
                                                       for o in orders],
                                            "auto_mode": a.get("auto_mode"),
                                            "source": picked.get("source") or "self",
                                            "rank_as_of": picked.get("rank_as_of"),
                                            "llm": {k: v for k, v in llm_res.items()
                                                    if k != "items"} | {"items": llm_res.get("items") or {}},
                                            "deep": {k: v for k, v in deep_res.items()
                                                     if k != "items"} | {"items": deep_res.get("items") or {}}}})
    return {"ok": True, "as_of": as_of, "account": state(aid), "target": res,
            "picks": cand, "orders": orders, "picked": picked,
            "need_human": sum(1 for o in orders if o["need_human"]),
            "auto_mode": a.get("auto_mode"), "llm": llm_res, "deep": deep_res}


def _apply_llm_drop(orders: list[dict], llm_res: dict) -> int:
    """把 AI 判为 drop 的委托转成待确认，返回转了几笔。

    **不删单**：删掉之后「为什么没买」在页面上就没有任何痕迹了，
    事后复盘时既看不到模型想买、也看不到 AI 拦了 —— 那是审计黑洞。
    转成待确认还有个好处：人可以直接批准，AI 的意见变成一次提醒而不是一道闸门。

    只处理 status 还不是 pending_confirm 的：已经是待确认的单不该被覆盖理由
    （人工模式下的「全部确认」比 AI 的理由更优先，人已经在看了）。
    """
    if not (llm_res.get("ok") and not llm_res.get("skipped")):
        return 0
    n = 0
    for o in orders:
        v = (llm_res.get("items") or {}).get(o["code"]) or {}
        if v.get("verdict") != "drop" or o.get("status") == "pending_confirm":
            continue
        note = "AI 复核建议不买：%s" % (v.get("reason") or "未给理由")
        store.sim_order_update(o["id"], {"status": "pending_confirm", "need_human": 1,
                                         "human_reason": note})
        o["status"], o["need_human"], o["human_reason"] = "pending_confirm", 1, note
        n += 1
    return n


def _apply_deep_sell(a: dict, verdicts: dict, orders: list[dict],
                     cur: list[dict], as_of: str) -> dict:
    """深度体检判负面的持仓 → 补一张清仓卖单。返回补了几笔。

    为什么是清仓而不是减半：单股分析给的是「这只票该不该拿」的判断，
    不是仓位优化建议。要它算权重就变成了第二个 portfolio.target，
    两套权重口径打架比少赚更麻烦。
    """
    if not verdicts:
        return {"ok": True, "added": 0, "items": {}}
    try:
        import simreview
        conf_min = simreview.DEEP_SELL_CONF
    except Exception:
        conf_min = 60
    have_sell = {_code(o.get("code")) for o in orders if o.get("side") == "sell"}
    pos = {p["code"]: p for p in (cur or [])}
    added, hits = 0, {}
    for code, v in (verdicts or {}).items():
        code = _code(code)
        if str(v.get("stance") or "") != "negative" or _i(v.get("confidence")) < conf_min:
            continue
        p = pos.get(code)
        if not p or _i(p.get("qty")) <= 0:
            continue
        hits[code] = {"stance": "negative", "confidence": _i(v.get("confidence")),
                      "invalidation": v.get("invalidation") or "",
                      "key_assumption": v.get("key_assumption") or "",
                      "weight": p.get("weight")}
        if code in have_sell:
            continue
        o = {"account_id": a["id"], "as_of": as_of, "code": code,
             "name": p.get("name"), "side": "sell", "qty": _i(p.get("qty")),
             "ref_price": round(_f(p.get("price")), 3),
             "status": "approved", "source": "deep", "need_human": 0,
             "human_reason": "",
             "reason": "AI 深度体检判负面（置信度 %d%%）：%s"
                       % (_i(v.get("confidence")),
                          v.get("invalidation") or v.get("key_assumption") or "未给反证条件")}
        o["id"] = store.sim_order_put(o)
        orders.append(o)
        added += 1
    return {"ok": True, "added": added, "items": hits}


def _ctx(a: dict, st: dict, res: dict, picked: dict, as_of: str) -> dict:
    """人工闸门需要的上下文，一次算好传下去。"""
    return {"total": _f(st.get("total")), "cash_pct": _f(st.get("cash_pct")),
            "drawdown_pct": _f(st.get("drawdown_pct")),
            "turnover": _f(res.get("turnover")),
            "score_gap": _f(picked.get("score_gap")),
            "positions": _i(st.get("positions")), "as_of": as_of,
            "cur_codes": {p["code"] for p in positions_of(a["id"], as_of)}}


def _order_from_row(a: dict, row: dict, as_of: str, ctx: dict, picked: dict) -> dict | None:
    qty = abs(_i(row.get("delta")))
    if qty <= 0:
        return None
    side = "buy" if _i(row.get("delta")) > 0 else "sell"
    code = _code(row.get("code"))
    px = _f(row.get("price"))
    reason = _reason(row, side, picked)
    need, why = _need_human(a, {"code": code, "side": side, "qty": qty,
                                "ref_price": px, "name": row.get("name")}, ctx)
    mode = str(a.get("auto_mode") or "auto")
    hit_note = ""
    if mode == "manual":
        status = "pending_confirm"
        need, why = 1, ("人工模式：全部确认" + ("；" + why if why else ""))
    elif mode == "hybrid" and need:
        status = "pending_confirm"
    else:
        # auto 模式：闸门判定不生效，need_human 必须清零。
        # 但命中的理由要留下来 —— 用户切到 hybrid 之前想知道「会抛哪些」，
        # 事后回看也需要知道「这笔单在别的模式下本来是要人确认的」。
        status = "approved"
        if need:
            hit_note = "全自动放行（若切 hybrid 会抛：%s）" % why
        need, why = 0, ""
    oid = store.sim_order_put({"account_id": a["id"], "as_of": as_of, "code": code,
                               "name": row.get("name") or "", "side": side, "qty": qty,
                               "ref_price": px, "status": status, "source": "auto",
                               "need_human": need, "human_reason": why, "reason": reason,
                               "note": hit_note})
    return {"id": oid, "code": code, "name": row.get("name") or "", "side": side,
            "qty": qty, "ref_price": px, "status": status, "need_human": need,
            "human_reason": why, "reason": reason}


def _reason(row: dict, side: str, picked: dict) -> str:
    """给每张单写一句可读的理由。事后回看时，没有理由的成交等于没有记录。"""
    code = _code(row.get("code"))
    rk = None
    for c in picked.get("picks") or []:
        if _code(c.get("code")) == code:
            rk = c.get("rank")
            break
    w = _f(row.get("weight"))
    if side == "buy":
        if rk:
            return "模型排名 #%d，目标权重 %.1f%%" % (_i(rk), w)
        return "回补至目标权重 %.1f%%" % w
    if rk:
        return "模型排名 #%d，减至目标权重 %.1f%%" % (_i(rk), w)
    return "本期未入选，降至目标权重 %.1f%%" % w


def _need_human(a: dict, order: dict, ctx: dict) -> tuple[int, str]:
    """hybrid 模式的闸门。命中任意一条就抛给人，并把命中的理由全写下来。

    为什么理由要全写而不是只写第一条：人看到「单笔超限」可能直接批准，
    但如果同时命中「回撤止损」，这两个信号的处置方向相反，只显示一条会误导。
    """
    g = {**GUARD_DEFAULT, **(a.get("guards") or {})}
    reasons = []
    amt = _f(order.get("qty")) * _f(order.get("ref_price"))
    total = _f(ctx.get("total"))
    pct = _f(g.get("max_order_pct"))
    if pct > 0 and total > 0 and amt / total * 100 >= pct:
        reasons.append("单笔 %.0f 元占 %.1f%% ≥ %.0f%%" % (amt, amt / total * 100, pct))
    tp = _f(g.get("max_turnover_pct"))
    if tp > 0 and _f(ctx.get("turnover")) >= tp:
        reasons.append("本轮换手 %.1f%% ≥ %.0f%%" % (_f(ctx.get("turnover")), tp))
    if g.get("first_build") and _i(ctx.get("positions")) == 0:
        reasons.append("空仓首次建仓")
    dd = _f(g.get("drawdown_pct"))
    if dd > 0 and _f(ctx.get("drawdown_pct")) <= -dd:
        reasons.append("账户回撤 %.1f%% ≤ -%.0f%%" % (_f(ctx.get("drawdown_pct")), dd))
    if g.get("full_exit") and order.get("side") == "sell":
        # 清仓判定：这次卖完之后该票持仓归零
        if _i(order.get("qty")) >= _position_qty(a["id"], order.get("code"), ctx):
            reasons.append("清仓 %s" % order.get("code"))
    if g.get("new_position") and order.get("side") == "buy":
        if _code(order.get("code")) not in (ctx.get("cur_codes") or set()):
            reasons.append("新开仓 %s" % order.get("code"))
    lc = _f(g.get("low_confidence"))
    if lc > 0 and _f(ctx.get("score_gap")) < lc:
        reasons.append("模型边界分差 %.3f < %.3f" % (_f(ctx.get("score_gap")), lc))
    return (1 if reasons else 0), "；".join(reasons)


def _position_qty(aid: int, code: str, ctx: dict) -> int:
    for p in positions_of(aid, ctx.get("as_of") or ""):
        if p["code"] == _code(code):
            return int(p["qty"])
    return 0


def approve(oid: int, patch: dict | None = None) -> dict:
    """人工批准。可同时改量（qty），改量必须是 100 股整数倍。"""
    o = store.sim_order_get(_i(oid))
    if not o:
        return {"ok": False, "error": "委托不存在"}
    if o["status"] != "pending_confirm":
        return {"ok": False, "error": "只有「待确认」的委托能批准，当前是「%s」"
                % STATE_LABEL.get(o["status"], o["status"])}
    body = {"status": "approved", "decided": _now(),
            "decided_by": str((patch or {}).get("by") or "人工"),
            "need_human": 0}
    q = (patch or {}).get("qty")
    if q is not None:
        q = _i(q)
        if q <= 0:
            return {"ok": False, "error": "数量必须大于 0"}
        if q % 100:
            return {"ok": False, "error": "数量必须是 100 股整数倍（当前 %d）" % q}
        body["qty"] = q
        body["note"] = "人工改量：%d → %d 股" % (o["qty"], q)
    store.sim_order_update(_i(oid), body)
    store.sim_decision_put({"account_id": o["account_id"], "as_of": o["as_of"],
                            "kind": "approve",
                            "payload": {"order_id": _i(oid), "code": o["code"],
                                        "qty": body.get("qty") or o["qty"],
                                        "human_reason": o.get("human_reason")}})
    return {"ok": True, "order": store.sim_order_get(_i(oid))}


def reject(oid: int, reason: str = "") -> dict:
    o = store.sim_order_get(_i(oid))
    if not o:
        return {"ok": False, "error": "委托不存在"}
    if o["status"] not in ("pending_confirm", "approved"):
        return {"ok": False, "error": "当前状态「%s」不能否决"
                % STATE_LABEL.get(o["status"], o["status"])}
    store.sim_order_update(_i(oid), {"status": "rejected", "decided": _now(),
                                     "decided_by": "人工",
                                     "note": ("人工否决：" + reason) if reason else "人工否决"})
    store.sim_decision_put({"account_id": o["account_id"], "as_of": o["as_of"],
                            "kind": "reject",
                            "payload": {"order_id": _i(oid), "code": o["code"],
                                        "side": o["side"], "qty": o["qty"],
                                        "reason": reason or "",
                                        "human_reason": o.get("human_reason")}})
    return {"ok": True, "order": store.sim_order_get(_i(oid))}


# --------------------------------------------------------------------------
# 撮合：T+1 开盘价
# --------------------------------------------------------------------------

def cost_cfg() -> dict:
    """与回测同一份成本参数，含过户费 —— portfolio.cost_model() 没带过户费，
    而回测的 run_backtest 带了，直接用它会让模拟盘每笔便宜一点点。"""
    try:
        import quant
        c = quant.load_config()
    except Exception:
        c = {}
    return {"commission": _f(c.get("commission"), 0.00025),
            "min_commission": _f(c.get("min_commission"), 5.0),
            "stamp_tax": _f(c.get("stamp_tax"), 0.0005),
            "transfer_fee": _f(c.get("transfer_fee"), 0.00001),
            "slippage": _f(c.get("slippage"), 0.0005),
            "limit_pct": _f(c.get("limit_pct"), 0.10)}


def fee_of(amount: float, side: str, cm: dict | None = None) -> dict:
    """费用拆开返回：佣金有最低值、印花税只在卖出、过户费双边。

    合并成一个 fee 会让页面上「这笔为什么这么贵」无法解释，
    也会让「佣金最低 5 元把小单吃掉」这种问题看不出来。
    """
    cm = cm or cost_cfg()
    amt = max(0.0, _f(amount))
    if amt <= 0:
        return {"commission": 0.0, "tax": 0.0, "transfer": 0.0, "fee": 0.0}
    comm = max(amt * cm["commission"], cm["min_commission"])
    tax = amt * cm["stamp_tax"] if side == "sell" else 0.0
    transfer = amt * cm["transfer_fee"]
    return {"commission": round(comm, 2), "tax": round(tax, 2),
            "transfer": round(transfer, 2),
            "fee": round(comm + tax + transfer, 2)}


def match(aid: int, date: str = "", dry: bool = False,
          px_map: dict | None = None, note: str = "") -> dict:
    """撮合所有 approved 委托。卖出先于买入 —— 卖出释放的现金当天就能用于买入。

    这是账户级撮合与单票回测最大的差别：单票回测里现金只有一份，
    多票组合里必须先把卖单执行完才知道真实可用现金，否则会算出「现金不足」
    然后把本来能成交的买单砍掉。

    px_map 用于**盘中撮合**：{code: {price, prev_close}} 来自实时快照。
    不传则走日频口径（次日开盘价），与回测完全一致。两条路共用同一份
    现金/费用/整手削减逻辑 —— 盘中另写一套撮合是最容易「两套账对不上」的地方。
    """
    import quant
    a = store.sim_account_get(_i(aid))
    if not a:
        return {"ok": False, "error": "账户不存在"}
    date = str(date or store.data_day() or "")[:10]
    if not date:
        return {"ok": False, "error": "没有可撮合的交易日"}
    # 撮合日晚于数据日 = 那天的行情还没入库（数据未同步或非交易日）。
    # 这时如果照常往下走，每一笔都会因为「查不到 bar」被判成停牌并置 expired，
    # 整批委托就此作废 —— 一次误操作就能把当天所有决策清空。
    # 宁可拒绝撮合，也不要在没有价格的日子上做结算。
    # 盘中撮合例外：今天的 bar 本来就要收盘后才有，价格由实时快照给出，
    # 不依赖 bar 是否入库（但仍要求快照里真的有价，见 _px_and_ok）。
    dd = str(store.data_day() or "")[:10]
    if not px_map and dd and date > dd:
        return {"ok": False, "error": "撮合日 %s 还没有行情（数据日 %s），未做任何撮合"
                                      % (date, dd)}
    cm = cost_cfg()
    pend = store.sim_order_list(aid, status="approved", limit=1000)
    # T+1 硬约束：只撮合「信号日严格早于撮合日」的委托。
    # 同一天跑第二遍（行情落后时的补跑）时，上一轮刚生成的委托 as_of 就等于
    # date，不拦的话会用**信号日当天的开盘价**成交 —— 最典型的未来函数，
    # 而页面上只表现为「当天买当天就赚」，事后几乎查不出来。
    # 把这条写成撮合侧的结构性约束，而不是依赖调度顺序「只跑一次」。
    pend = [o for o in pend if str(o.get("as_of") or "")[:10] < date]
    if not pend:
        return {"ok": True, "date": date, "filled": 0, "expired": 0, "orders": [],
                "note": "没有到期可撮合的委托（信号日必须早于撮合日 %s）" % date}
    # 显式按 id 升序：sim_order_list 默认 id DESC（页面要最新的在上面），
    # 直接拿来做撮合会让「谁先吃到有限的现金」由 SQL 排序决定 ——
    # 同一批单跑两次结果可能不同，这比撮合错还难查。先决策的先成交。
    pend.sort(key=lambda o: _i(o.get("id")))
    cash = _f(a.get("cash"))
    # 持仓只算到撮合日（含）：补跑历史撮合时不能把「之后才买的票」当成可卖。
    held = {p["code"]: int(p["qty"]) for p in store.sim_positions(aid, until=date)}
    sells = [o for o in pend if o["side"] == "sell"]
    buys = [o for o in pend if o["side"] == "buy"]
    done, skipped = [], []

    def _px_and_ok(o: dict) -> tuple[float, str, str]:
        q = (px_map or {}).get(_code(o["code"])) or {}
        px_now = _f(q.get("price"))
        if px_now > 0:
            # 盘中：价格来自触发那一刻的实时快照，成交日就是今天。
            # 涨跌停用快照自带的昨收判断，不用 bar —— 今天的 bar 收盘后才有。
            prev = _f(q.get("prev_close"))
            limit = quant._limit_pct(_code(o["code"]), o.get("name") or "", cm)
            if prev > 0:
                r = px_now / prev - 1
                if o["side"] == "buy" and r >= limit - 0.003:
                    return 0.0, "", "已封涨停（%+.2f%% ≥ %.0f%%），买不进" % (r * 100, limit * 100)
                if o["side"] == "sell" and r <= -(limit - 0.003):
                    return 0.0, "", "已封跌停（%+.2f%% ≤ -%.0f%%），卖不出" % (r * 100, limit * 100)
            px = px_now * (1 + cm["slippage"]) if o["side"] == "buy" \
                else px_now * (1 - cm["slippage"])
            return px, date, ""
        b = bar_at(o["code"], date, 12)
        if not b or b["open"] <= 0:
            return 0.0, "", "停牌或当日无行情"
        prev = b["prev_close"]
        limit = quant._limit_pct(_code(o["code"]), o.get("name") or "", cm)
        if prev > 0:
            r = b["open"] / prev - 1
            if o["side"] == "buy" and r >= limit - 0.003:
                return 0.0, "", "开盘一字涨停（%+.2f%% ≥ %.0f%%），买不进" % (r * 100, limit * 100)
            if o["side"] == "sell" and r <= -(limit - 0.003):
                return 0.0, "", "开盘一字跌停（%+.2f%% ≤ -%.0f%%），卖不出" % (r * 100, limit * 100)
        px = b["open"] * (1 + cm["slippage"]) if o["side"] == "buy" \
            else b["open"] * (1 - cm["slippage"])
        return px, str(b["date"]), ""

    for o in sells:
        px, bd, why = _px_and_ok(o)
        if not px:
            skipped.append({**o, "why": why})
            continue
        qty = min(_i(o["qty"]), held.get(o["code"], 0))
        if qty <= 0:
            skipped.append({**o, "why": "无持仓可卖"})
            continue
        amt = qty * px
        f = fee_of(amt, "sell", cm)
        cash += amt - f["fee"]
        held[o["code"]] = held.get(o["code"], 0) - qty
        done.append(_settle(o, qty, px, amt, f, bd, dry, note))
    for o in buys:
        px, bd, why = _px_and_ok(o)
        if not px:
            skipped.append({**o, "why": why})
            continue
        qty = _i(o["qty"])
        # 现金不足时按「能买多少手」削减，而不是整笔作废：
        # 整笔作废会让账户长期停在半仓，且与回测的「按比例削减」口径不一致。
        unit = 100
        while qty > 0:
            amt = qty * px
            f = fee_of(amt, "buy", cm)
            if amt + f["fee"] <= cash + 1e-6:
                break
            qty = int(math.floor((qty * 0.97) / unit) * unit)
        if qty <= 0:
            skipped.append({**o, "why": "可用现金不足一手"})
            continue
        amt = qty * px
        f = fee_of(amt, "buy", cm)
        cash -= amt + f["fee"]
        held[o["code"]] = held.get(o["code"], 0) + qty
        done.append(_settle(o, qty, px, amt, f, bd, dry, note))
    if not dry:
        store.sim_account_cash(aid, cash)
        for o in skipped:
            store.sim_order_update(o["id"], {
                "status": "expired", "decided": _now(),
                "note": o.get("why") or "未成交"})
        if done:
            store.sim_decision_put({"account_id": aid, "as_of": date, "kind": "match",
                                    "payload": {"filled": len(done), "expired": len(skipped),
                                                "cash": round(cash, 2),
                                                "orders": [{"code": x["code"], "side": x["side"],
                                                            "qty": x["qty"], "price": x["price"],
                                                            "fee": x["fee"]} for x in done],
                                                "skipped": [{"code": x["code"],
                                                             "why": x.get("why")}
                                                            for x in skipped]}})
        nav_update(aid, date)
    return {"ok": True, "date": date, "filled": len(done), "expired": len(skipped),
            "cash": round(cash, 2), "orders": done,
            "skipped": [{"code": x["code"], "side": x["side"], "why": x.get("why")}
                        for x in skipped]}


def _settle(o: dict, qty: int, px: float, amt: float, f: dict, bd: str,
            dry: bool, note: str = "") -> dict:
    if not dry:
        store.sim_fill_put({"account_id": o["account_id"], "order_id": o["id"], "date": bd,
                            "code": o["code"], "side": o["side"], "qty": qty,
                            "price": round(px, 4), "amount": round(amt, 2),
                            "commission": f["commission"], "tax": f["tax"],
                            "slippage": round(amt * cost_cfg()["slippage"], 2),
                            "fee": f["fee"],
                            "note": note or "T+1 开盘撮合"})
        store.sim_order_update(o["id"], {"status": "filled", "fill_price": round(px, 4),
                                         "fill_qty": qty, "commission": f["commission"],
                                         "tax": f["tax"],
                                         "slippage": round(amt * cost_cfg()["slippage"], 2),
                                         "fee": f["fee"], "filled_at": _now(),
                                         "decided": o.get("decided") or _now(),
                                         "decided_by": o.get("decided_by") or "系统"})
    return {"id": o["id"], "code": o["code"], "name": o.get("name"), "side": o["side"],
            "qty": qty, "price": round(px, 4), "amount": round(amt, 2),
            "fee": f["fee"], "date": bd}


def fill_now(oid: int, qty: int, px: float, date: str = "",
             note: str = "") -> dict:
    """按给定价格立刻成交一笔委托（盘中做T / 涨停打开后的补单）。

    走的是与日频撮合**完全相同**的费用与落库路径（fee_of + _settle），
    差别只在价格来源：这里由调用方给，撮合那边来自 bar 开盘价。
    现金和 T+1 可卖量在这里校验一次 —— 做T是配对交易，量由状态机保证，
    但状态机算错了不能让账目跟着错。
    """
    o = store.sim_order_get(_i(oid))
    if not o:
        return {"ok": False, "error": "委托不存在"}
    if o["status"] not in ("approved", "pending_confirm"):
        return {"ok": False, "error": "委托状态「%s」不能成交" % o["status"]}
    date = str(date or dt.date.today().strftime("%Y-%m-%d"))[:10]
    qty = _i(qty)
    px = _f(px)
    if qty <= 0 or px <= 0:
        return {"ok": False, "error": "成交量或价格无效"}
    a = store.sim_account_get(_i(o["account_id"]))
    if not a:
        return {"ok": False, "error": "账户不存在"}
    amt = qty * px
    f = fee_of(amt, o["side"])
    cash = _f(a.get("cash"))
    if o["side"] == "buy":
        if amt + f["fee"] > cash + 1e-6:
            return {"ok": False,
                    "error": "可用现金不足：需 %.0f，有 %.0f" % (amt + f["fee"], cash)}
        store.sim_account_cash(o["account_id"], cash - amt - f["fee"])
    else:
        avail = avail_of(o["account_id"], o["code"], date)
        if qty > avail:
            return {"ok": False,
                    "error": "可卖不足：T+1 可卖 %d 股，要卖 %d 股" % (avail, qty)}
        store.sim_account_cash(o["account_id"], cash + amt - f["fee"])
    r = _settle(o, qty, px, amt, f, date, False, note)
    return {"ok": True, **r, "fee": f["fee"]}


# --------------------------------------------------------------------------
# 净值
# --------------------------------------------------------------------------

def nav_update(aid: int, date: str = "") -> dict:
    """按当日收盘估值，写一行净值。nav 以初始资金归一，bench_nav 同步沪深300。"""
    a = store.sim_account_get(_i(aid))
    if not a:
        return {"ok": False, "error": "账户不存在"}
    date = str(date or store.data_day() or "")[:10]
    if not date:
        return {"ok": False, "error": "没有可估值的日期"}
    pos = positions_of(aid, date)
    mv = sum(p["mv"] for p in pos)
    cash = _f(a.get("cash"))
    total = cash + mv
    init = _f(a.get("initial_capital")) or 1.0
    # 基准：从账户**建仓日**起算的沪深300，按首个可用日归一。
    # 不能用「最近一条净值的日期」当起点 —— 那样每天重算都会把基准重置成 1.0，
    # 页面上永远显示「与指数持平」，超额收益那一栏等于没做。
    r0 = store.conn().execute(
        "SELECT MIN(date) FROM sim_nav WHERE account_id=?", (_i(aid),)).fetchone()
    start = str((r0[0] if r0 else "") or date)[:10]
    bench = _bench_curve(start, date)
    bench_nav = 1.0
    if len(bench) >= 1 and _f(bench[0][1]) > 0:
        bench_nav = _f(bench[-1][1]) / _f(bench[0][1])
    rec = {"account_id": aid, "date": date, "total": round(total, 2),
           "cash": round(cash, 2), "mv": round(mv, 2),
           "nav": round(total / init, 6), "bench_nav": round(bench_nav, 6),
           "pnl": round(total - init, 2), "pnl_pct": round((total / init - 1) * 100, 4),
           "positions": len(pos)}
    store.sim_nav_put(rec)
    return {"ok": True, **rec}


# --------------------------------------------------------------------------
# 调度入口：收盘后生成委托，次日开盘撮合
# --------------------------------------------------------------------------

def auto_plan_all(as_of: str = "", force: bool = False) -> dict:
    """收盘后：所有运行中的账户各生成一轮委托。"""
    out = []
    for a in store.sim_account_list():
        if a.get("status") != "active":
            continue
        try:
            r = plan(a["id"], as_of=as_of, force=force)
        except Exception as e:                       # noqa: BLE001
            r = {"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:160])}
        out.append({"id": a["id"], "name": a.get("name"), "ok": r.get("ok"),
                    "skipped": r.get("skipped"), "error": r.get("error"),
                    "orders": len(r.get("orders") or []),
                    "need_human": r.get("need_human") or 0,
                    "reason": r.get("reason") or ""})
    return {"ok": True, "accounts": out,
            "planned": sum(1 for x in out if x["ok"] and not x["skipped"]),
            "need_human": sum(x.get("need_human") or 0 for x in out)}


def auto_match_all(date: str = "") -> dict:
    """次日开盘后：撮合所有账户的 approved 委托。"""
    out = []
    for a in store.sim_account_list():
        if a.get("status") != "active":
            continue
        try:
            r = match(a["id"], date=date)
        except Exception as e:                       # noqa: BLE001
            r = {"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:160])}
        out.append({"id": a["id"], "name": a.get("name"), "ok": r.get("ok"),
                    "filled": r.get("filled") or 0, "expired": r.get("expired") or 0,
                    "error": r.get("error")})
    return {"ok": True, "accounts": out,
            "filled": sum(x.get("filled") or 0 for x in out),
            "expired": sum(x.get("expired") or 0 for x in out)}


def overview(aid: int = 0) -> dict:
    """页面首屏一次性要的所有东西，避免前端串 6 个请求再拼。"""
    lst = accounts()
    if not lst:
        return {"ok": True, "accounts": [], "current": None,
                "note": "还没有模拟账户，先建一个"}
    cur = None
    for x in lst:
        if aid and x["id"] == _i(aid):
            cur = x
            break
    cur = cur or lst[0]
    aid = cur["id"]
    pend = store.sim_order_list(aid, status="pending_confirm", limit=200)
    # 做T配对：页面要能回答「今天做T赚了还是亏了」「有没有卖了没买回」。
    # 从成交流水反推不出来 —— 买回失败的那笔卖出和普通减仓长得一模一样。
    today = dt.date.today().strftime("%Y-%m-%d")
    t0 = store.sim_t0_summary(aid, today)
    deep = {}
    try:
        ds = store.sim_decision_list(aid, limit=1, kind="deep")
        if ds:
            deep = {"at": ds[0].get("at"), **(ds[0].get("payload") or {})}
    except Exception:
        deep = {}
    # 自主运行状态与今日风控出场：页面顶部那条状态条靠它，不额外串一个请求。
    # 放在 try 里：status() 会 import simintraday，某个模块缺失时不该让整页白屏。
    auto, risk = {}, []
    try:
        import simauto
        auto = simauto.status(aid)
        risk = [o for o in store.sim_order_list(aid, limit=200)
                if str(o.get("source") or "") == "risk"
                and str(o.get("as_of") or "")[:10] == today][:8]
    except Exception:
        auto, risk = {}, []
    return {"ok": True, "accounts": lst, "current": cur,
            "positions": positions_of(aid),
            "pending": pend,
            "orders": store.sim_order_list(aid, limit=120),
            "fills": store.sim_fill_list(aid, 120),
            "nav": store.sim_nav_list(aid, 400),
            "decisions": store.sim_decision_list(aid, 12),
            "t0": t0, "deep": deep, "auto": auto, "risk": risk,
            "labels": {"auto_modes": AUTO_MODES, "states": STATE_LABEL,
                       "cap": CAP_LABEL, "pe": PE_LABEL,
                       "cap_bands": list(CAP_BANDS), "pe_bands": list(PE_BANDS),
                       "params": PARAM_DEFAULT, "style": STYLE_DEFAULT,
                       "guards": GUARD_DEFAULT,
                       "t0_states": {"open": "已卖出待买回", "closed": "已买回",
                                     "forced": "尾盘强制买回", "unpaired": "未买回"}},
            "as_of": store.data_day()}
