# -*- coding: utf-8 -*-
"""模拟盘 AI 复核的守门测试。

这些测试**全部用桩件**，不真调 LLM：
真调一次要 7 秒 + 花钱，而且结论会随模型波动，测不出「逻辑对不对」。
这里守的是四件容易被改坏的事：
  1. 边界票选得对不对（选错了等于复核错了对象）
  2. 未配置 LLM 时整段跳过而不是报错（模拟盘每轮都要跑，不能因 LLM 挂了就停摆）
  3. LLM 说 drop 转的是「待确认」而不是「删单」
  4. params.llm 是嵌套字典，只改一个开关不能把另外两个关掉
"""
import store
import simtrade
import simreview

FAILED = []
PREFIX = "ZZ测试AI_"


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


def _clean():
    for a in store.sim_account_list():
        if str(a.get("name") or "").startswith(PREFIX):
            store.sim_account_delete(a["id"])


def _mk(name, cap=200000, **kw):
    r = simtrade.create({"name": PREFIX + name, "initial_capital": cap, **kw})
    assert r.get("ok"), r
    return r["id"]


# ---------------------------------------------------------------- 边界票

def test_boundary():
    print("\n[边界票：Top1 + 排名最后 + 仓位最大三只，去重且有上限]")
    picks = [{"code": "6000%02d" % i, "rank": i, "score": 0.1 - i * 0.005}
             for i in range(1, 11)]
    orders = [{"code": "600001", "side": "buy", "qty": 100},
              {"code": "600010", "side": "buy", "qty": 100}]
    pos = [{"code": "600003", "mv": 100000}, {"code": "600004", "mv": 80000},
           {"code": "600006", "mv": 60000}, {"code": "600007", "mv": 10000}]
    codes = simreview.boundary_codes(picks, orders, pos)
    check("600001" in codes, "Top1 入选")
    check("600010" in codes, "排名最后一只入选（模型置信度的另一端）")
    check(all(c in codes for c in ("600003", "600004", "600006")),
          "仓位最大的三只入选（判断错代价最大）")
    check("600007" not in codes, "小仓位不入选（边际信息量低）")
    check(len(codes) == len(set(codes)), "没有重复代码")
    check(len(codes) <= simreview.MAX_REVIEW, "不超过上限 %d（实际 %d）"
          % (simreview.MAX_REVIEW, len(codes)))
    # 空输入不能炸
    check(simreview.boundary_codes([], [], []) == [], "全空输入返回空列表")


def test_boundary_limit():
    print("\n[边界票：超过上限时按优先级截断，而不是先选完再砍]")
    picks = [{"code": "6000%02d" % i, "rank": i} for i in range(1, 31)]
    pos = [{"code": "0000%02d" % i, "mv": 100000 - i * 1000} for i in range(1, 21)]
    codes = simreview.boundary_codes(picks, [], pos, limit=3)
    check(len(codes) == 3, "limit=3 时只返回 3 只（实际 %d）" % len(codes))
    check(codes[0] == "600001", "Top1 优先（第一个是 %s）" % codes[0])


# ---------------------------------------------------------------- 降级

def test_skip_when_disabled():
    print("\n[未配置 LLM：三个能力都整段跳过，不报错]")
    cfg = {"enabled": False}
    r1 = simreview.review_orders({"total": 1e6}, [], [{"code": "600001", "side": "buy"}], [], "", cfg)
    check(r1.get("ok") and r1.get("skipped"), "下单复核返回 skipped 而不是 error")
    r2 = simreview.review_positions({"total": 1e6}, [{"code": "600001", "qty": 100}], "", cfg)
    check(r2.get("ok") and r2.get("skipped"), "持仓复查返回 skipped")
    r3 = simreview.t0_hint({"total": 1e6}, [{"code": "600001", "qty": 100, "avail": 100}], {}, "", cfg)
    check(r3.get("ok") and r3.get("skipped"), "做T建议返回 skipped")
    check(not (r1.get("error") or r2.get("error") or r3.get("error")), "三条都没有 error")


def test_skip_when_empty():
    print("\n[没有可判断的对象：返回 skipped 而不是空跑一次请求]")
    cfg = {"enabled": True, "api_key": "x", "base_url": "http://x", "model": "m"}
    r = simreview.review_orders({"total": 1e6}, [], [], [], "", cfg)
    check(r.get("skipped"), "没有委托时跳过（不会白花一次 token）")
    r = simreview.review_positions({"total": 1e6}, [], "", cfg)
    check(r.get("skipped"), "空仓时跳过")
    r = simreview.t0_hint({"total": 1e6}, [], {}, "", cfg)
    check(r.get("skipped"), "没有底仓时跳过")


def test_t0_no_avail():
    print("\n[做T：当日买入的部分不能卖（T+1），avail=0 的票不进判断]")
    cfg = {"enabled": True, "api_key": "x", "base_url": "http://x", "model": "m"}
    pos = [{"code": "600001", "qty": 100, "avail": 0}]
    r = simreview.t0_hint({"total": 1e6}, pos, {"600001": {"price": 10, "open": 10,
                                                           "high": 11, "low": 9}}, "", cfg)
    check(r.get("skipped"), "全部 avail=0 时跳过（没有可卖底仓）")


# ---------------------------------------------------------------- 撤单

def test_drop_to_cancel():
    print("\n[AI 说 drop：撤掉那张买单，不删单、不转待确认]")
    day = store.data_day()
    if not day:
        check(True, "没有行情数据，跳过")
        return
    aid = _mk("撤单", 500000)
    # 造两张已批准的买单，然后桩掉 review_orders 让其中一只 drop
    for code in ("600000", "000001"):
        store.sim_order_put({"account_id": aid, "as_of": day, "code": code, "side": "buy",
                             "qty": 100, "ref_price": 10.0, "status": "approved",
                             "source": "auto"})
    # 直接调 plan 里的真实处置函数（不是复现一遍逻辑）：
    # 复现出来的断言只证明「测试自己写对了」，改了产品代码也照样绿。
    orders = store.sim_order_list(aid, status="approved")
    res = {"ok": True, "skipped": False,
           "items": {"600000": {"verdict": "drop", "reason": "同行业已占 42%，重复暴露",
                                "risk": "集中度过高"},
                     "000001": {"verdict": "keep", "reason": "排名靠前，仓位小", "risk": ""}}}
    n = simtrade._apply_llm_drop(orders, res)
    check(n == 1, "只处理了被 drop 的那 1 笔（实际 %d）" % n)
    rows = store.sim_order_list(aid, limit=10)
    cancelled = [o for o in rows if o["status"] == "cancelled"]
    kept = [o for o in rows if o["status"] == "approved"]
    check(len(cancelled) == 1, "被 drop 的那笔撤单（%d 笔）" % len(cancelled))
    check(len(kept) == 1, "keep 的那笔保持已批准，没有被连带处理（%d 笔）" % len(kept))
    check(not [o for o in rows if o["status"] == "pending_confirm"],
          "不再落 pending_confirm（待确认队列已删，落了就没人看得见）")
    note = str(cancelled[0].get("note") if cancelled else "")
    check("AI 复核" in note and "42%" in note, "理由写进 note：%s" % note)
    # 没有被删：删单会让「事后回看为什么没买」变成空白
    check(len(rows) == 2, "委托一行都没删（%d 行）" % len(rows))
    # 已撤销的不再被覆盖：原始理由正是复盘要看的东西
    simtrade._apply_llm_drop([store.sim_order_get(cancelled[0]["id"])], res)
    check(store.sim_order_get(cancelled[0]["id"])["note"] == note,
          "已撤销的单不重复处理、理由不被覆盖")
    # 已成交的更不能被改成撤销
    fid = store.sim_order_put({"account_id": aid, "as_of": day, "code": "600000",
                               "side": "buy", "qty": 100, "ref_price": 10.0,
                               "status": "filled", "source": "auto"})
    simtrade._apply_llm_drop([store.sim_order_get(fid)], res)
    check(store.sim_order_get(fid)["status"] == "filled", "已成交的单不受影响")
    # 复核失败时一笔都不动
    n2 = simtrade._apply_llm_drop(store.sim_order_list(aid, status="approved"),
                                  {"ok": False, "error": "超时"})
    check(n2 == 0, "复核失败时不动任何委托（%d）" % n2)
    store.sim_account_delete(aid)


# ---------------------------------------------------------------- 参数合并

def test_llm_param_merge():
    print("\n[params.llm 二级合并：只改一个开关不会关掉另外两个]")
    aid = _mk("参数", 100000, params={"llm": {"check": True, "positions": True, "t0": True}})
    simtrade.update({"id": aid, "params": {"llm": {"check": False}}})
    p = (store.sim_account_get(aid).get("params") or {}).get("llm") or {}
    check(p.get("check") is False, "check 改成了 False")
    check(p.get("positions") is True, "positions 沿用旧值 True（没被顺手关掉）")
    check(p.get("t0") is True, "t0 沿用旧值 True")
    # 只改一个非 llm 参数时，llm 整体保留
    simtrade.update({"id": aid, "params": {"topk": 5}})
    p = (store.sim_account_get(aid).get("params") or {}).get("llm") or {}
    check(p.get("positions") is True, "改 topk 不影响 llm 配置")
    check((store.sim_account_get(aid).get("params") or {}).get("topk") == 5, "topk 生效")
    store.sim_account_delete(aid)


def main():
    _clean()
    test_boundary()
    test_boundary_limit()
    test_skip_when_disabled()
    test_skip_when_empty()
    test_t0_no_avail()
    test_drop_to_cancel()
    test_llm_param_merge()
    _clean()
    print("\n" + ("=" * 60))
    if FAILED:
        print("FAILED %d 项：" % len(FAILED))
        for m in FAILED:
            print("  - " + m)
        raise SystemExit(1)
    print("全部通过")


if __name__ == "__main__":
    main()
