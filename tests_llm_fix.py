# -*- coding: utf-8 -*-
"""P0-2 / P0-3 / P0-4 回归：AI 拿到的口径、裁决解析、裁决输入与 drop 上限。

全部用本地桩件，不调用任何真实 LLM 端点，也不写配置。
"""
import inspect
import json

import llm

FAILED = []


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


CFG = {"enabled": True, "base_url": "http://fake", "api_key": "k", "model": "fake",
       "bear_enabled": True, "bear_model": "fake-q", "judge_model": "fake-d",
       "bear_min": 3, "timeout": 25, "max_tokens": 2000}


def _resp(obj):
    return {"content": json.dumps(obj, ensure_ascii=False), "model": "fake",
            "usage": {}, "latency_ms": 1, "finish_reason": "stop",
            "reasoning_tokens": 0, "max_tokens": 2000}


def _cand(i):
    return {"code": "%06d" % (600100 + i), "name": "S%d" % i, "rank": i + 1,
            "score": 0.05 - i * 0.01, "mom5": 2.1, "mom20": 5.3, "mom60": 9.2,
            "vol20": 2.4, "vol_ratio": 1.3, "rsi14": 58, "ma_dev": 1.2,
            "macd_hist": 0.3, "dd20": -4.1, "pct": 1.5, "industry": "行业%d" % (i % 4)}


def test_verdict():
    print("\n[P0-3 裁决归一化：中文否定表达不能被判成 drop]")
    keeps = ["keep", "KEEP", "keep（不否决）", "不否决", "无法否决", "不予否决",
             "不该否决，保留", "保留", "", None, "keep/drop", "无需否决"]
    drops = ["drop", "DROP", "否决", "建议剔除", "剔除", "拒绝", "reject"]
    for v in keeps:
        check(llm._verdict(v) == "keep", "%r -> keep" % v)
    for v in drops:
        check(llm._verdict(v) == "drop", "%r -> drop" % v)


def test_score_context():
    print("\n[P0-2 模型口径只能由后端 meta 生成]")
    import mlmodel
    orig = mlmodel.status
    try:
        mlmodel.status = lambda: {"trained": True, "engine": "lightgbm",
                                 "label_mode": "rank",
                                 "meta": {"label_mode": "rank", "neutral": "none",
                                          "dataset": {"horizon": 10}}}
        c = llm.score_context()
        check(c["label_mode"] == "rank" and c["horizon"] == 10, "rank 模型读到 horizon=10")
        check("分位" in c["score_label"] and "超额收益" not in c["score_label"],
              "rank 口径说明是分位、不是收益率：%s" % c["score_label"])
        mlmodel.status = lambda: {"trained": True, "engine": "lightgbm",
                                  "meta": {"label_mode": "market", "neutral": "industry",
                                           "dataset": {"horizon": 20}}}
        c2 = llm.score_context()
        check("超额收益" in c2["score_label"] and c2["horizon"] == 20,
              "market 口径说明是超额收益：%s" % c2["score_label"])
        mlmodel.status = lambda: {"trained": False, "meta": {}}
        c3 = llm.score_context()
        check(c3["label_mode"] == "unknown" and "不要按收益率解读" in c3["score_label"],
              "无模型时明确标注口径未知")
    finally:
        mlmodel.status = orig
    check("horizon" not in inspect.signature(llm.rerank).parameters,
          "rerank 不再接受前端 horizon 参数")


def test_rerank_head():
    print("\n[P0-2 重排提示词使用后端口径，不写「预测超额收益」]")
    orig_cfg, orig_conf, orig_ctx, orig_ask = llm._cfg, llm.configured, llm.score_context, llm._ask
    seen = {}

    def fake_ask(user, c, budget, strict=False, timeout=None):
        seen["user"] = user
        return _resp({"items": [{"code": "600100", "score": 80, "reason": "相对更强"}]})

    try:
        llm._cfg = lambda: CFG
        llm.configured = lambda c=None: True
        llm.score_context = lambda: {"label_mode": "rank", "horizon": 10,
                                     "score_label": "未来 10 日收益的横截面分位（约 −0.5~0.5）",
                                     "engine": "lightgbm", "neutral": "none", "trained": True}
        llm._ask = fake_ask
        r = llm.rerank([_cand(0)], as_of="2026-11-30")
        head = seen.get("user", "")
        check(r.get("ok") is True and r.get("mode") == "llm", "重排走 LLM 路径")
        check("横截面分位" in head and "预测超额收益" not in head,
              "提示词头部是分位口径：%s" % head[:70])
        check("不是收益率" in head, "提示词明确说明 score 不是收益率")
        check(r.get("score_context", {}).get("label_mode") == "rank", "返回体带回口径上下文")
    finally:
        llm._cfg, llm.configured = orig_cfg, orig_conf
        llm.score_context, llm._ask = orig_ctx, orig_ask


def test_bear_min_bears():
    print("\n[P0-4 「至少 3 条理由」落成代码校验]")
    orig = llm._chat_retry
    try:
        llm._chat_retry = lambda messages, *a, **kw: _resp(
            {"items": [{"code": "600100", "bears": [{"point": "只有一条理由"}]}]})
        out, r, short = llm._bear_chunk([_cand(0)], "2026-11-30", CFG, 3)
        check(not out, "理由不足 3 条的票不进 bears")
        check(len(short) == 1 and "1/3" in short[0], "记录理由不足：%s" % short)
        llm._chat_retry = lambda messages, *a, **kw: _resp(
            {"items": [{"code": "600100", "bears": [
                {"point": "a"}, {"point": "b"}, {"point": "c"}]}]})
        out2, r2, short2 = llm._bear_chunk([_cand(0)], "2026-11-30", CFG, 3)
        check(len(out2.get("600100") or []) == 3 and not short2, "够 3 条才通过")
    finally:
        llm._chat_retry = orig


def test_judge_has_factors_and_drop_cap():
    print("\n[P0-4 裁决输入带因子 / P0-3 drop 硬上限]")
    cands = [_cand(i) for i in range(12)]
    orig_cfg, orig_conf = llm._cfg, llm.configured
    orig_collect, orig_chat = llm._bear_collect, llm._chat_retry
    seen = {"jbody": []}
    bears = {x["code"]: [{"point": "p%d" % j, "trigger": "mom20 转负", "watch": "mom20"}
                         for j in range(3)] for x in cands}

    def fake_collect(candidates, as_of, quick, min_bears):
        return bears, [], [{"n": 4, "ms": 1}], []

    def fake_chat(messages, *a, **kw):
        if messages[0]["content"] == llm.JUDGE_SYSTEM:
            seen["jbody"].append(messages[1]["content"])
            return _resp({"items": [{"code": x["code"], "verdict": "drop", "reason": "风险"}
                                    for x in cands], "summary": "全部否决"})
        return _resp({"items": []})

    try:
        llm._cfg = lambda: CFG
        llm.configured = lambda c=None: True
        llm._bear_collect = fake_collect
        llm._chat_retry = fake_chat
        r = llm.bear_case(cands, as_of="2026-11-30")
        jb = "".join(seen["jbody"])
        check("factors" in jb and "mom20" in jb and "score" in jb,
              "裁决请求带上了候选因子数值")
        check("trigger" in jb, "裁决请求带上了每条理由的触发条件")
        check(len(r["drop_codes"]) <= (len(cands) + 2) // 3,
              "12 只全判 drop 时最多剔 4 只（实际 %d）" % len(r["drop_codes"]))
        check(r["diag"]["drop_capped"] > 0, "超限被降级的数量写进 diag")
        check("硬上限" in (r.get("warning") or ""), "warning 说明降级原因")
    finally:
        llm._cfg, llm.configured = orig_cfg, orig_conf
        llm._bear_collect, llm._chat_retry = orig_collect, orig_chat


def test_verdict_used_in_bear_case():
    print("\n[P0-3 中文「不否决」在真实链路里保住候选]")
    cands = [_cand(i) for i in range(3)]
    orig_cfg, orig_conf = llm._cfg, llm.configured
    orig_collect, orig_chat = llm._bear_collect, llm._chat_retry
    bears = {x["code"]: [{"point": "p", "trigger": "t", "watch": "w"} for _ in range(3)]
             for x in cands}
    try:
        llm._cfg = lambda: CFG
        llm.configured = lambda c=None: True
        llm._bear_collect = lambda *a, **kw: (bears, [], [{"n": 3, "ms": 1}], [])
        llm._chat_retry = lambda messages, *a, **kw: _resp(
            {"items": [{"code": x["code"], "verdict": "keep（不否决）", "reason": "短期波动"}
                       for x in cands], "summary": "全部保留"})
        r = llm.bear_case(cands, as_of="2026-11-30")
        check(r["dropped"] == 0 and r["kept"] == 3,
              "「keep（不否决）」不再被误杀（dropped=%d）" % r["dropped"])
    finally:
        llm._cfg, llm.configured = orig_cfg, orig_conf
        llm._bear_collect, llm._chat_retry = orig_collect, orig_chat


if __name__ == "__main__":
    test_verdict()
    test_score_context()
    test_rerank_head()
    test_bear_min_bears()
    test_judge_has_factors_and_drop_cap()
    test_verdict_used_in_bear_case()
    print("\n%d 项失败" % len(FAILED))
    for m in FAILED:
        print("  - " + m)
    raise SystemExit(1 if FAILED else 0)
