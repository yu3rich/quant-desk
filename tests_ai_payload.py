# -*- coding: utf-8 -*-
"""P0-6（L7）：AI「只发聚合数据」不能靠约定，要有会失败的测试。

现状是靠 `_slim()` / `_digest()` 两个白名单函数保证 —— 这个做法本身是对的
（白名单漏一项＝少发一个因子，看得见；黑名单漏一项＝持仓数量被发出去，看不见）。
问题是没人锁它：哪天有人图省事把 `_slim(r)` 改成 `r`，或者往 digest 里塞
「当前持仓」，代码照样跑、回复照样好看，而账本已经出机器了。

所以这里锁四件事：
  1. `_slim` 只放白名单里的键，塞进去的持仓/账户字段一律不出门
  2. 真正发给模型的那段文本里（rerank / 空头辩护 / 裁决）没有这些字段
  3. 单股分析的 `_digest` 同理
  4. 源码里没有「把原始 candidates 直接 json.dumps」的写法
"""
import io
import json
from pathlib import Path

import llm

ROOT = Path(__file__).resolve().parent
FAILED = []

# 绝不允许出现在发给模型的文本里的字段。用「键名 + 引号」匹配，
# 避免把股票名或行业名里的字（比如 "cost"）误判成泄漏。
FORBIDDEN = ["qty", "shares", "cost", "position", "positions", "account",
             "cash", "mv", "pnl", "balance", "ledger", "avail", "market_value",
             "total_asset", "trade", "trades", "order", "orders", "fee"]


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


def leaked(text: str) -> list:
    """返回文本里出现的禁发键（按 JSON 键名的形式匹配）。"""
    hit = []
    for k in FORBIDDEN:
        if '"%s"' % k in text or '"%s"' % k + ":" in text:
            hit.append(k)
    return hit


def _cand(i=0, **extra):
    r = {"code": "60000%d" % i, "name": "测试%d" % i, "score": 0.12,
         "base_score": 0.10, "pct": 1.2, "pe_ttm": 12.0, "pb": 1.4,
         "mom5": 3.1, "mom20": 8.2, "mom60": 12.0, "vol20": 22.0,
         "vol_ratio": 1.1, "rsi14": 55.0, "ma_dev": 1.5, "macd_hist": 0.02,
         "dd20": -4.0, "industry": "银行"}
    r.update(extra)
    return r


# 模拟「顺手多带了点东西」：持仓、账户、成交流水
LEAKY = {"qty": 1000, "shares": 1000, "cost": 9.12, "position": 1000,
         "account": "8800123456", "cash": 12000.0, "mv": 9120.0, "pnl": 320.0,
         "balance": 21200.0, "ledger": [{"date": "2026-12-01"}],
         "trades": [{"side": "buy"}], "orders": [], "fee": 5.0}


def test_slim_whitelist():
    print("\n[重排出参：_slim 只放白名单，塞进去的持仓字段一个都不出门]")
    out = llm._slim(_cand(0, **LEAKY))
    text = json.dumps(out, ensure_ascii=False)
    check(not leaked(text), "带进来的持仓/账户字段必须被丢掉，实际泄漏：%s" % leaked(text))
    check("mom20" in out and "score" in out, "白名单里的因子要留下（不能一刀切清空）")
    check(set(out) <= set(llm.SLIM_KEYS), "输出键必须全在白名单内：%s"
          % (set(out) - set(llm.SLIM_KEYS)))
    check(not (set(out) & set(FORBIDDEN)), "禁发键不能出现在输出里")


def test_rerank_prompt():
    print("\n[重排请求：真正发出去的文本里没有持仓/账户字段]")
    cap = {}
    old_ask, old_cfg = llm._ask, llm._cfg
    llm._ask = lambda user, c, budget, **kw: (cap.update(user=user) or
                                              {"content": '{"items":[]}', "ok": True})
    llm._cfg = lambda: {"enabled": True, "api_key": "x", "base_url": "http://x",
                        "model": "m", "max_tokens": 1000}
    try:
        llm.rerank([_cand(0, **LEAKY), _cand(1, **LEAKY)], as_of="2026-12-09", force=True)
    finally:
        llm._ask, llm._cfg = old_ask, old_cfg
    user = cap.get("user") or ""
    check(bool(user), "要能抓到真正发出的请求文本（抓不到这条测试就是空的）")
    check(not leaked(user), "请求里不能有持仓/账户字段，实际泄漏：%s" % leaked(user))
    check("mom20" in user, "因子要发过去（否则重排没有依据）")
    check("600000" in user, "代码要发过去")


def test_bear_prompt():
    print("\n[空头辩护：请求里同样只有白名单字段]")
    cap = {}
    old_chat, old_cfg, old_conf = llm._chat_retry, llm._cfg, llm.configured
    llm._chat_retry = lambda msgs, c, **kw: (
        cap.update(msgs=msgs) or {"content": '{"items":[]}', "ok": True})
    llm._cfg = lambda: {"bear_enabled": True, "bear_min": 3, "api_key": "x",
                        "base_url": "http://x", "model": "m", "judge_model": "m",
                        "bear_model": "m"}
    llm.configured = lambda c=None: True
    try:
        llm.bear_case([_cand(0, **LEAKY)], as_of="2026-12-09", force=True)
    finally:
        llm._chat_retry, llm._cfg, llm.configured = old_chat, old_cfg, old_conf
    msgs = cap.get("msgs") or []
    body = "\n".join(str(m.get("content") or "") for m in msgs)
    check(bool(body), "要能抓到辩护请求（抓不到这条测试就是空的）")
    check(not leaked(body), "辩护请求里不能有持仓/账户字段，实际泄漏：%s" % leaked(body))
    check("600000" in body, "代码要发过去")


def test_digest_whitelist():
    print("\n[单股分析：_digest 只发聚合数据]")
    import stockview
    d = {"code": "600000", "name": "浦发银行", "industry": "银行",
         "date": "2026-12-09", "price": 10.2, "pct": 1.1,
         "pe": 6.1, "pe_ttm": 6.0, "pb": 0.6, "total_mv": 3000.0,
         "circ_mv": 2900.0, "turnover_rate": 0.8, "volume_ratio": 1.1,
         "valuation_date": "2026-12-09", "engine": "lgb", "score": 0.2,
         "score_label": "横截面分位", "rank": 12, "count": 5000,
         "percentile": 88.0, "base_score": 0.18, "ind_rank": 3,
         "ind_count": 42, "factors": [], "levels": {}, "valuation": {},
         "personas": [], "consensus": {}}
    d.update(LEAKY)
    text = json.dumps(stockview._digest(d), ensure_ascii=False)
    check(not leaked(text), "单股 digest 里不能有持仓/账户字段，实际泄漏：%s" % leaked(text))
    check("600000" in text and "pe_ttm" in text, "该发的聚合字段要留着")


def test_no_raw_dump():
    print("\n[源码层：不许把原始 candidates 直接 json.dumps 发给模型]")
    for name in ("llm.py", "stockview.py"):
        src = io.open(ROOT / name, encoding="utf-8").read()
        for raw in ("json.dumps(candidates", "json.dumps(rows", "json.dumps(chunk",
                    "json.dumps(cands", "json.dumps([r for r"):
            check(raw not in src, "%s 里不能有 %s（必须过 _slim / _digest）" % (name, raw))
    src = io.open(ROOT / "llm.py", encoding="utf-8").read()
    check(src.count("_slim(") >= 4, "重排/辩护/裁决三条路径都要过 _slim（实际 %d 处）"
          % src.count("_slim("))


if __name__ == "__main__":
    test_slim_whitelist()
    test_rerank_prompt()
    test_bear_prompt()
    test_digest_whitelist()
    test_no_raw_dump()
    print("\n" + "=" * 60)
    if FAILED:
        print("失败 %d 项：%s" % (len(FAILED), "；".join(FAILED)))
        raise SystemExit(1)
    print("全部通过")
