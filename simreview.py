# -*- coding: utf-8 -*-
"""
QuantDesk · 模拟盘的 AI 复核

和选股阶段的 LLM 分工不同，别混：
  llm.rerank / llm.bear_case  在**候选**层面，回答「这只票值不值得进池」
  simreview                   在**组合**层面，回答「在我的账户里，这笔单该不该下 / 这个仓该不该留」

三个能力：
  review_orders     下单复核：keep / drop，drop 的转人工确认而不是直接砍掉
  review_positions  持仓复查：hold / trim / exit，只作提示，不自动生成委托
  t0_hint           做T建议：A 股 T+1，只能「反 T」（先卖底仓、尾盘买回），只出建议
  deep_review       持仓深度体检：复用单股分析（多空辩论 + 五节报告），
                    结论按「负面 → 次日强制卖出」单向影响下单

三条纪律：
1. **LLM 说 drop 不等于自动否决**：转成 pending_confirm 抛给人。一次误判少买一只，
   和「模型说买、LLM 说别买、系统直接不买」是两种完全不同的责任边界。
2. **只判断边界票**：Top1、排名最后一只、仓位最大的几只、已有异议的。
   全量判断的边际信息量低，成本却是线性的。
3. **未配置就整段跳过**：返回 skipped，不报错、不阻塞主流程。模拟盘每轮都要跑，
   不能因为 LLM 不可用就让整个调仓停摆。

隐私边界（比选股重排大得多）：这里**必须**发送账户总资产、现金、持仓与拟下单。
所以默认关闭，且只在用户显式勾选后才发。
"""
from __future__ import annotations

import json

import llm

PRIVACY_SIM = ("开启「AI 复核」后，会向 data/llm.json 里配置的端点发送：账户总资产、现金、"
               "回撤、当前持仓（代码/名称/行业/股数/市值/权重/浮盈亏）、拟下单（代码/方向/"
               "股数/参考价/金额/目标权重）与候选的模型分。不发送资金账号、密码、委托编号。"
               "保持关闭则完全不出网。")

# 一次判断多少只。超过这个数就只取仓位最大的几只，避免成本失控。
MAX_REVIEW = 6
# 单批超时：模拟盘是收盘后跑的，宁可慢一点也别把结论截断
REVIEW_TIMEOUT = 90

SYS_ORDER = """你是 A 股组合交易的风控复核员。给你一个模拟账户的当前状态和一批拟下单，逐只判断这笔单该不该下。

判断依据（只根据给定数据，不要引入外部记忆或编造）：
- 模型排名与分数：排名末尾、或分数接近 0 / 为负的票，模型本身没有把握，边际信息量低
- 与现有持仓的关系：同行业已重仓、与已有持仓押注同一逻辑、重复暴露
- 集中度：这笔单是否让单票或单行业超过账户设定的上限
- 现金与换手：是否把现金打到过低、是否与同一轮的其他买单争夺有限的现金

输出严格 JSON，不要任何解释性文字：
{"items":[{"code":"600000","verdict":"keep","reason":"引用具体数字，不超过40字","risk":"不超过20字"}]}

纪律：
- 数据不足时 verdict 必须给 keep。不确定不等于否决。
- reason 要引用给出的具体数字（排名、权重、行业占比、分数），不要写「估值偏高」这类空话。
- 不要用「股价高」「最近涨了/跌了」这类与给定数据无关的理由否决。
- 只判断给出的代码，不要新增或编造代码。"""

SYS_POS = """你是 A 股组合的持仓复查员。给你一个模拟账户的当前持仓，逐只判断该继续持有、减仓还是清掉。

输出严格 JSON，不要任何解释性文字：
{"items":[{"code":"600000","action":"hold","reason":"引用具体数字，不超过40字","trigger":"不超过20字"}]}

action 只能是 hold / trim / exit。
纪律：
- 默认给 hold。只有浮亏显著、或持仓已明显偏离买入逻辑时才给 trim / exit。
- 理由必须引用给出的浮盈亏、权重、持有天数、行业占比等具体数字。
- 你只给建议，不会直接下单；不要假设自己能执行。
- 只判断给出的代码。"""

SYS_T0 = """你是 A 股日内做 T 的顾问。A 股 T+1，当日买入不能当日卖出，所以只能做「反 T」：
先在高位卖出部分**已有底仓**，再在同一天低位买回同样股数，持仓不变、成本降低。

给你持仓和实时行情，判断今天有没有做 T 的机会。

输出严格 JSON：
{"items":[{"code":"600000","action":"none","reason":"不超过40字","sell_above":0,"buy_below":0}]}

action 只能是 t0 / none。
纪律：
- 没有明显机会就给 none。做 T 失败（高卖低买变成低卖高买）会直接增加成本，宁可不动。
- sell_above / buy_below 必须落在给出的当日高低区间内，不要凭空给价位。
- 可卖股数为 0 的票一律 none（当日买入的部分不能卖）。
- 只判断给出的代码。"""


def _enabled(cfg: dict | None = None) -> tuple[bool, dict]:
    """LLM 是否可用。不可用时调用方应整段跳过，而不是报错。"""
    try:
        c = cfg or llm._cfg()
    except Exception:
        return False, {}
    if not (c.get("enabled") and c.get("api_key") and c.get("base_url") and c.get("model")):
        return False, c
    return True, c


def boundary_codes(picks: list[dict], orders: list[dict],
                   positions: list[dict], limit: int = MAX_REVIEW) -> list[str]:
    """挑「判断价值最高」的几只，而不是全量。

    三类票值得看：
      1. 模型置信度的两端 —— Top1 与排名最后一只。分差小说明模型对边界不敏感，
         这种时候的调仓更像在拟合噪音。
      2. 仓位最大的几只 —— 判断错的代价最大。
      3. 已有 AI 异议的票 —— 复查这个异议是否仍然成立（不重复判断已定的结论）。

    顺序即优先级，超出 limit 的部分直接丢掉：宁可少判断，不要判断完再截断。
    """
    seen: list[str] = []

    def add(code) -> None:
        c = str(code or "").zfill(6)
        if len(c) == 6 and c not in seen:
            seen.append(c)

    pl = [p for p in (picks or []) if str(p.get("code") or "").strip()]
    pl.sort(key=lambda x: (x.get("rank") or 9999))
    if pl:
        add(pl[0].get("code"))
        if len(pl) > 1:
            add(pl[-1].get("code"))
    # 仓位最大的（按市值）
    pos = sorted([p for p in (positions or []) if p.get("code")],
                 key=lambda x: -float(x.get("mv") or 0))
    for p in pos[:3]:
        add(p.get("code"))
    # 已有 AI 异议的：订单上带过 human_reason 且来自 AI 的
    for o in (orders or []):
        if o.get("need_human") and "AI" in str(o.get("human_reason") or ""):
            add(o.get("code"))
    return seen[:max(1, limit)]


def _ctx_payload(acct: dict, picks: list[dict], orders: list[dict],
                 positions: list[dict], as_of: str) -> dict:
    """发给 LLM 的组合上下文。只放判断需要的字段，不放账号、委托编号。"""
    tot = float(acct.get("total") or acct.get("initial_capital") or 0)
    ind: dict[str, float] = {}
    for p in (positions or []):
        k = str(p.get("industry") or "未知")
        ind[k] = round(ind.get(k, 0.0) + (float(p.get("mv") or 0) / tot * 100 if tot else 0), 1)
    pmap = {str(p.get("code")).zfill(6): p for p in (positions or [])}
    omap = {str(o.get("code")).zfill(6): o for o in (orders or [])}
    plist = []
    for p in (positions or []):
        plist.append({"code": p.get("code"), "name": p.get("name"),
                      "industry": p.get("industry"), "qty": p.get("qty"),
                      "mv": round(float(p.get("mv") or 0), 0),
                      "weight": round(float(p.get("mv") or 0) / tot * 100, 1) if tot else 0,
                      "pnl_pct": round(float(p.get("pnl_pct") or 0), 2)})
    olist = []
    for o in (orders or []):
        code = str(o.get("code")).zfill(6)
        ref = float(o.get("ref_price") or 0)
        qty = int(o.get("qty") or 0)
        pick = next((x for x in (picks or []) if str(x.get("code")).zfill(6) == code), {}) or {}
        olist.append({"code": code, "name": o.get("name"), "side": o.get("side"),
                      "qty": qty, "ref_price": round(ref, 3),
                      "amount": round(qty * ref, 0),
                      "target_weight": round(qty * ref / tot * 100, 1) if tot else 0,
                      "rank": pick.get("rank"), "score": pick.get("score"),
                      "industry": pick.get("industry") or pmap.get(code, {}).get("industry"),
                      "why": (o.get("reason") or "")[:60]})
    return {"as_of": as_of,
            "account": {"total": round(tot, 0), "cash": round(float(acct.get("cash") or 0), 0),
                        "cash_pct": round(float(acct.get("cash") or 0) / tot * 100, 1) if tot else 0,
                        "positions": len(positions or []),
                        "drawdown_pct": round(float(acct.get("drawdown_pct") or 0), 2),
                        "auto_mode": acct.get("auto_mode")},
            "style": {k: v for k, v in (acct.get("style") or {}).items()
                      if k in ("cap", "pe_band", "hold", "no_industry", "prefer_industry")},
            "industry_weight_pct": ind,
            "positions": plist, "orders": olist,
            "score_label": (llm.score_context() or {}).get("score_label") or "横截面打分"}


def _call(system: str, payload: dict, codes: list[str], c: dict,
          key: str = "items") -> tuple[list[dict], str]:
    """发一次请求并做白名单校验。返回（有效条目, 错误说明）。

    编造的代码一律丢弃：LLM 偶尔会把「同行业另一只」写进来，
    那种条目落到页面上就是一条指向不存在委托的建议。
    """
    budget = max(900, 260 * max(1, len(codes)))
    r = llm._chat_retry([{"role": "system", "content": system},
                         {"role": "user", "content": json.dumps(payload, ensure_ascii=False,
                                                                separators=(",", ":"))}],
                        c, max_tokens=budget, timeout=REVIEW_TIMEOUT)
    obj = llm._loads_any(r.get("content") or "")
    items = (obj or {}).get(key) if isinstance(obj, dict) else obj
    if not isinstance(items, list):
        return [], "输出无法解析为 JSON（finish_reason=%s，长度 %d）" % (
            r.get("finish_reason") or "—", len(str(r.get("content") or "")))
    allowed = {str(x).zfill(6) for x in codes}
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        code = str(it.get("code") or "").zfill(6)
        if code not in allowed:
            continue
        it["code"] = code
        out.append(it)
    return out, ""


def review_orders(acct: dict, picks: list[dict], orders: list[dict],
                  positions: list[dict], as_of: str = "",
                  cfg: dict | None = None) -> dict:
    """下单复核。返回 {ok, items:{code:{verdict,reason,risk}}, skipped, error}。

    只判断 boundary_codes 选出的票；其余票视为 keep（不进入结果，
    调用方按「没有结论 = 不干预」处理）。
    """
    ok, c = _enabled(cfg)
    if not ok:
        return {"ok": True, "skipped": True, "items": {},
                "note": "未配置或未启用 AI，本轮不做复核"}
    if not orders:
        return {"ok": True, "skipped": True, "items": {}, "note": "本轮没有待下委托"}
    codes = boundary_codes(picks, orders, positions)
    sub = [o for o in orders if str(o.get("code")).zfill(6) in codes]
    # 白名单收窄到「真的有委托的票」：持仓票只是上下文（放在 payload.positions 里），
    # 让模型对它下「该不该买」的结论没有意义，还会把结果表撑出没有委托的行。
    codes = [c for c in codes if any(str(o.get("code")).zfill(6) == c for o in sub)]
    if not sub:
        return {"ok": True, "skipped": True, "items": {}, "note": "没有需要复核的边界票"}
    payload = _ctx_payload(acct, picks, sub, positions, as_of)
    try:
        items, err = _call(SYS_ORDER, payload, codes, c)
    except Exception as e:                             # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:160]),
                "items": {}, "codes": codes}
    if err:
        return {"ok": False, "error": err, "items": {}, "codes": codes}
    out = {}
    for it in items:
        verdict = str(it.get("verdict") or "").strip().lower()
        # 未知一律 keep：看不懂的输出不该变成否决
        if verdict not in ("keep", "drop"):
            verdict = "keep"
        out[it["code"]] = {"verdict": verdict,
                           "reason": llm._clamp_text(it.get("reason"), 60),
                           "risk": llm._clamp_text(it.get("risk"), 40)}
    return {"ok": True, "items": out, "codes": codes, "skipped": False,
            "model": c.get("model") or ""}


def review_positions(acct: dict, positions: list[dict], as_of: str = "",
                     cfg: dict | None = None) -> dict:
    """持仓复查。只作提示：trim / exit 不会自动生成委托。"""
    ok, c = _enabled(cfg)
    if not ok:
        return {"ok": True, "skipped": True, "items": {}, "note": "未配置或未启用 AI"}
    if not positions:
        return {"ok": True, "skipped": True, "items": {}, "note": "当前空仓"}
    pos = sorted([p for p in positions if p.get("code")],
                 key=lambda x: -float(x.get("mv") or 0))[:MAX_REVIEW]
    codes = [str(p.get("code")).zfill(6) for p in pos]
    payload = _ctx_payload(acct, [], [], pos, as_of)
    try:
        items, err = _call(SYS_POS, payload, codes, c)
    except Exception as e:                             # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:160]), "items": {}}
    if err:
        return {"ok": False, "error": err, "items": {}}
    out = {}
    for it in items:
        act = str(it.get("action") or "").strip().lower()
        if act not in ("hold", "trim", "exit"):
            act = "hold"
        out[it["code"]] = {"action": act,
                           "reason": llm._clamp_text(it.get("reason"), 60),
                           "trigger": llm._clamp_text(it.get("trigger"), 40)}
    return {"ok": True, "items": out, "skipped": False, "model": c.get("model") or ""}


def t0_hint(acct: dict, positions: list[dict], quotes: dict,
            as_of: str = "", cfg: dict | None = None,
            codes: list[str] | None = None) -> dict:
    """做T建议（反 T）。只出建议，不生成委托。

    quotes: {code: {price, open, high, low, prev_close, pct}}
    可卖量按 T+1 算：当日买入的部分不能卖，这里只认「昨日及以前的持仓」，
    调用方传入的 positions 已经是当前持仓，avail 由 store 侧给出。

    codes 非空时只判断这几只：盘中引擎在某只票刚触发卖出条件时调用，
    只想要「这一只该不该做」，把整个组合发过去既慢又会被别的票干扰。
    """
    ok, c = _enabled(cfg)
    if not ok:
        return {"ok": True, "skipped": True, "items": {}, "note": "未配置或未启用 AI"}
    if not positions:
        return {"ok": True, "skipped": True, "items": {}, "note": "当前空仓，没有底仓可做 T"}
    want = {str(x).zfill(6) for x in (codes or []) if str(x).strip()}
    rows = []
    for p in positions:
        code = str(p.get("code")).zfill(6)
        if want and code not in want:
            continue
        q = (quotes or {}).get(code) or {}
        avail = int(p.get("avail") if p.get("avail") is not None else p.get("qty") or 0)
        if avail <= 0:
            continue
        rows.append({"code": code, "name": p.get("name"),
                     "qty": int(p.get("qty") or 0), "avail": avail,
                     "cost": round(float(p.get("cost") or 0), 3),
                     "price": round(float(q.get("price") or 0), 3),
                     "open": round(float(q.get("open") or 0), 3),
                     "high": round(float(q.get("high") or 0), 3),
                     "low": round(float(q.get("low") or 0), 3),
                     "pct": round(float(q.get("pct") or 0), 2),
                     "atr_pct": p.get("atr_pct")})
    if not rows:
        return {"ok": True, "skipped": True, "items": {},
                "note": "没有可卖底仓（当日买入的部分 T+1 才能卖）"}
    rows = sorted(rows, key=lambda x: -float(x.get("price") or 0) * int(x.get("qty") or 0))[:MAX_REVIEW]
    codes = [r["code"] for r in rows]
    tot = float(acct.get("total") or 0)
    payload = {"as_of": as_of, "rule": "A股T+1，只能反T：先卖底仓再买回",
               "account": {"total": round(tot, 0), "cash_pct":
                           round(float(acct.get("cash") or 0) / tot * 100, 1) if tot else 0},
               "holdings": rows}
    try:
        items, err = _call(SYS_T0, payload, codes, c)
    except Exception as e:                             # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:160]), "items": {}}
    if err:
        return {"ok": False, "error": err, "items": {}}
    out = {}
    for it in items:
        act = str(it.get("action") or "").strip().lower()
        if act != "t0":
            act = "none"
        row = next((r for r in rows if r["code"] == it["code"]), {})
        # 价位必须落在当日区间内：LLM 给的价位如果超出现实范围，那条建议就是错的
        lo, hi = float(row.get("low") or 0), float(row.get("high") or 0)
        def _clamp_px(v):
            try:
                x = float(v or 0)
            except Exception:
                return 0.0
            if x <= 0:
                return 0.0
            if hi > 0:
                x = min(x, hi)
            if lo > 0:
                x = max(x, lo)
            return round(x, 3)
        out[it["code"]] = {"action": act,
                           "reason": llm._clamp_text(it.get("reason"), 60),
                           "sell_above": _clamp_px(it.get("sell_above")),
                           "buy_below": _clamp_px(it.get("buy_below")),
                           "avail": row.get("avail"), "price": row.get("price")}
    return {"ok": True, "items": out, "skipped": False, "model": c.get("model") or ""}


# --------------------------------------------------------------------------
# 持仓深度体检（复用单股分析）
# --------------------------------------------------------------------------

# 一次体检多少只。单只两轮 LLM 实测 60~120 秒，12 只最坏要 24 分钟，
# 所以放进后台线程跑，且按市值从大到小取 —— 轻仓票的坏消息影响本来就小。
MAX_DEEP = 12
# 负面到什么程度才让它影响下单。低于这个置信度的「看空」多半是噪音，
# 拿它去清仓等于用最不确定的信号做最不可逆的操作。
DEEP_SELL_CONF = 60


def deep_review(acct: dict, positions: list[dict], as_of: str = "",
                limit: int = MAX_DEEP) -> dict:
    """对持仓逐只跑单股分析，抽出结构化的多空结论。

    不重新造一套提示词：`stockview.analyze()` 已经是「多空辩论 → 五节报告」，
    再写一份只会得到两个口径不同的 AI 意见。这里只做两件事：
    挑票（按市值）、把 verdict 抽成可程序化的字段。
    """
    if not llm.configured():
        return {"ok": True, "skipped": True, "items": {},
                "note": "未配置 LLM，跳过持仓深度体检"}
    if not positions:
        return {"ok": True, "skipped": True, "items": {}, "note": "当前空仓"}
    rows = sorted(positions, key=lambda x: -float(x.get("mv") or 0))[:max(1, limit)]
    try:
        import stockview
    except Exception as e:                             # noqa: BLE001
        return {"ok": False, "error": "单股分析模块不可用：%s" % str(e)[:100], "items": {}}
    items, fails = {}, []
    for p in rows:
        code = str(p.get("code")).zfill(6)
        try:
            r = stockview.analyze(code)
        except Exception as e:                         # noqa: BLE001
            fails.append({"code": code, "why": "%s: %s" % (type(e).__name__,
                                                           str(e)[:80])})
            continue
        if not r.get("ok"):
            fails.append({"code": code, "why": r.get("error") or "分析失败"})
            continue
        v = ((r.get("debate") or {}).get("verdict") or {})
        stance = str(v.get("stance") or "").strip().lower()
        if stance not in ("positive", "neutral", "negative"):
            stance = "neutral"
        try:
            conf = int(float(v.get("confidence") or 0))
        except (TypeError, ValueError):
            conf = 0
        items[code] = {"name": p.get("name"), "stance": stance,
                       "confidence": max(0, min(100, conf)),
                       "key_assumption": str(v.get("key_assumption") or "")[:100],
                       "invalidation": str(v.get("invalidation") or "")[:100],
                       "mode": r.get("mode") or "local",
                       "warning": str(r.get("warning") or "")[:120],
                       "weight": p.get("weight"),
                       "report_id": r.get("id")}
    return {"ok": True, "items": items, "failed": fails,
            "skipped": False, "n": len(items),
            "note": ("%d 只完成，%d 只失败" % (len(items), len(fails))) if fails
                    else "%d 只完成" % len(items)}


def deep_verdicts(acct: dict, as_of: str = "", days: int = 3) -> dict:
    """读最近一次深度体检的结论。超过 days 天就当过期 —— 一周前的看空
    拿来清仓，比没有结论更糟。"""
    import datetime as dt
    try:
        import store
        rows = store.sim_decision_list(int(acct.get("id") or 0), limit=60, kind="deep")
    except Exception:
        return {}
    if not rows:
        return {}
    top = rows[0]
    at = str(top.get("at") or "")
    try:
        when = dt.datetime.strptime(at[:19], "%Y-%m-%d %H:%M:%S")
        if (dt.datetime.now() - when).days > days:
            return {}
    except Exception:
        return {}
    return (top.get("payload") or {}).get("items") or {}
