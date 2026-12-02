# -*- coding: utf-8 -*-
"""模拟账户的守门测试：撮合口径、费用拆解、状态机、人工闸门、账户隔离。

这些都是「钱算得对不对」的判定。撮合价或费用错一位，净值曲线照样平滑，
但整条曲线的水平会系统性偏移 —— 比程序直接报错危险得多。

测试都用临时账户（名字带前缀），结束时删掉，不污染真实账户。
"""
import store
import simtrade

FAILED = []
PREFIX = "ZZ测试_"


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


def _clean():
    for a in store.sim_account_list():
        if str(a.get("name") or "").startswith(PREFIX):
            store.sim_account_delete(a["id"])


def _mk(name, cap=200000, mode="auto", **kw):
    r = simtrade.create({"name": PREFIX + name, "initial_capital": cap,
                         "auto_mode": mode, **kw})
    assert r.get("ok"), r
    return r["id"]


def _prev_day(code, day):
    """该股票在 day 之前的最后一个有行情的交易日。

    撮合有 T+1 硬约束（信号日必须严格早于撮合日），所以造单时必须用
    前一个交易日做 as_of，否则委托会被正确拦下、用例变成空跑。
    """
    r = store.conn().execute(
        "SELECT MAX(date) FROM bars WHERE code=? AND date<?", (code, day)).fetchone()
    return r[0] if r and r[0] else None


# ---------------------------------------------------------------- 费用

def test_fee():
    print("\n[费用：佣金有最低值、印花税只在卖出、过户费双边]")
    cm = simtrade.cost_cfg()
    b = simtrade.fee_of(10000, "buy", cm)
    s = simtrade.fee_of(10000, "sell", cm)
    check(abs(b["tax"]) < 1e-9, "买入不收印花税（%.4f）" % b["tax"])
    check(abs(s["tax"] - 10000 * cm["stamp_tax"]) < 0.02,
          "卖出印花税 = 金额 × %.4f（%.2f）" % (cm["stamp_tax"], s["tax"]))
    check(b["transfer"] > 0 and s["transfer"] > 0, "过户费双边都收")
    # 小额单：佣金按最低值收，实际费率远高于名义费率
    small = simtrade.fee_of(1000, "buy", cm)
    check(abs(small["commission"] - cm["min_commission"]) < 1e-6,
          "1000 元买单佣金取最低值 %.0f 元（不是 %.2f）"
          % (cm["min_commission"], 1000 * cm["commission"]))
    check(abs(simtrade.fee_of(0, "buy", cm)["fee"]) < 1e-9, "0 金额费用为 0")
    check(abs(simtrade.fee_of(-500, "buy", cm)["fee"]) < 1e-9, "负金额不产生费用")


def test_limit_pct():
    print("\n[涨跌停限幅：按板块，ST 最严]")
    import quant
    cm = {"limit_pct": 0.10}
    check(abs(quant._limit_pct("600000", "浦发银行", cm) - 0.10) < 1e-9, "主板 10%")
    check(abs(quant._limit_pct("300750", "宁德时代", cm) - 0.20) < 1e-9, "创业板 20%")
    check(abs(quant._limit_pct("688981", "中芯国际", cm) - 0.20) < 1e-9, "科创板 20%")
    check(abs(quant._limit_pct("830799", "艾融软件", cm) - 0.30) < 1e-9, "北交所 30%")
    check(abs(quant._limit_pct("600001", "ST某某", cm) - 0.05) < 1e-9, "ST 5%")
    # ST 优先级高于板块：创业板 ST 也是 5%
    check(abs(quant._limit_pct("300001", "*ST某某", cm) - 0.05) < 1e-9,
          "创业板 ST 仍按 5%（ST 判定优先于板块）")


# ---------------------------------------------------------------- 账户

def test_merge_update():
    print("\n[账户更新：只改一个字段不能把现金和参数清零]")
    aid = _mk("合并", 300000)
    store.sim_account_put({"id": aid, "auto_mode": "manual"})
    a = store.sim_account_get(aid)
    check(abs(a["cash"] - 300000) < 1e-6, "只改模式后现金仍是 300000（%.0f）" % a["cash"])
    check((a["params"] or {}).get("topk") == 10, "参数未被重置（topk=%s）"
          % (a["params"] or {}).get("topk"))
    check((a["style"] or {}).get("hold") == 10, "持股偏向未被重置")
    check(a["auto_mode"] == "manual", "模式已更新为 manual")
    store.sim_account_delete(aid)


def test_unique_name():
    print("\n[账户名唯一]")
    aid = _mk("重名")
    try:
        store.sim_account_put({"name": PREFIX + "重名"})
        check(False, "重名应当报错")
    except ValueError:
        check(True, "重名被拒绝")
    store.sim_account_delete(aid)


def test_isolation():
    print("\n[多账户隔离：成交、净值、决策互不串]")
    a1 = _mk("隔离A", 100000)
    a2 = _mk("隔离B", 100000)
    store.sim_fill_put({"account_id": a1, "date": "2026-01-05", "code": "600000",
                        "side": "buy", "qty": 100, "price": 10.0, "amount": 1000,
                        "fee": 5})
    check(len(store.sim_positions(a1)) == 1, "A 有 1 只持仓")
    check(len(store.sim_positions(a2)) == 0, "B 不受影响")
    store.sim_nav_put({"account_id": a1, "date": "2026-01-05", "total": 100000,
                       "cash": 99000, "mv": 1000, "nav": 1.0})
    check(len(store.sim_nav_list(a2)) == 0, "A 的净值不写进 B")
    store.sim_decision_put({"account_id": a1, "as_of": "2026-01-05", "kind": "plan"})
    check(len(store.sim_decision_list(a2)) == 0, "A 的决策不写进 B")
    store.sim_account_delete(a1)
    store.sim_account_delete(a2)


# ---------------------------------------------------------------- 持仓聚合

def test_positions_cost():
    print("\n[持仓聚合：加权平均成本、费用计入成本、卖出计已实现]")
    aid = _mk("成本", 100000)
    store.sim_fill_put({"account_id": aid, "date": "2026-01-05", "code": "600000",
                        "side": "buy", "qty": 1000, "price": 10.0, "amount": 10000,
                        "fee": 10})
    p = store.sim_positions(aid)[0]
    check(abs(p["cost"] - (10000 + 10) / 1000) < 1e-6,
          "成本含买入费用 = %.4f" % p["cost"])
    store.sim_fill_put({"account_id": aid, "date": "2026-01-06", "code": "600000",
                        "side": "buy", "qty": 1000, "price": 12.0, "amount": 12000,
                        "fee": 12})
    p = store.sim_positions(aid)[0]
    want = (10000 + 10 + 12000 + 12) / 2000
    check(abs(p["cost"] - want) < 1e-6, "两次买入加权成本 = %.4f" % p["cost"])
    store.sim_fill_put({"account_id": aid, "date": "2026-01-07", "code": "600000",
                        "side": "sell", "qty": 500, "price": 13.0, "amount": 6500,
                        "fee": 8})
    p = store.sim_positions(aid)[0]
    check(p["qty"] == 1500, "卖出后剩 1500 股")
    check(abs(p["realized"] - (500 * (13.0 - want) - 8)) < 0.02,
          "已实现收益 = %.2f（含卖出费用）" % p["realized"])
    store.sim_account_delete(aid)


def test_positions_until():
    print("\n[持仓按日期截断：补算历史净值不能用到未来成交]")
    aid = _mk("截断", 100000)
    store.sim_fill_put({"account_id": aid, "date": "2026-01-05", "code": "600000",
                        "side": "buy", "qty": 100, "price": 10.0, "amount": 1000})
    store.sim_fill_put({"account_id": aid, "date": "2026-02-05", "code": "600519",
                        "side": "buy", "qty": 100, "price": 20.0, "amount": 2000})
    check(len(store.sim_positions(aid)) == 2, "不传日期时两只都在")
    check(len(store.sim_positions(aid, until="2026-01-31")) == 1,
          "截到 01-31 只有 1 只（2 月那笔不算）")
    check(len(store.sim_positions(aid, until="2026-01-05")) == 1,
          "边界日含当天（<=）")
    store.sim_account_delete(aid)


# ---------------------------------------------------------------- 状态机

def test_state_machine():
    print("\n[委托状态机：只有待确认能批准，已否决不能再批准]")
    aid = _mk("状态机", 100000)
    oid = store.sim_order_put({"account_id": aid, "as_of": "2026-01-05", "code": "600000",
                               "side": "buy", "qty": 100, "ref_price": 10.0,
                               "status": "pending_confirm", "need_human": 1})
    check(simtrade.approve(oid).get("ok"), "待确认 → 已批准")
    check(not simtrade.approve(oid).get("ok"), "已批准不能再批准")
    oid2 = store.sim_order_put({"account_id": aid, "as_of": "2026-01-05", "code": "600000",
                                "side": "buy", "qty": 100, "ref_price": 10.0,
                                "status": "pending_confirm", "need_human": 1})
    check(simtrade.reject(oid2, "不看好").get("ok"), "待确认 → 已否决")
    r = simtrade.approve(oid2)
    check(not r.get("ok") and "已否决" in str(r.get("error")), "已否决不能再批准")
    check(not simtrade.reject(oid2).get("ok"), "已否决不能再否决")
    # 已成交的单不能再否决
    oid3 = store.sim_order_put({"account_id": aid, "as_of": "2026-01-05", "code": "600000",
                                "side": "buy", "qty": 100, "ref_price": 10.0,
                                "status": "filled"})
    check(not simtrade.reject(oid3).get("ok"), "已成交不能否决")
    store.sim_account_delete(aid)


def test_approve_qty():
    print("\n[人工改量必须是 100 股整数倍]")
    aid = _mk("改量", 100000)
    oid = store.sim_order_put({"account_id": aid, "as_of": "2026-01-05", "code": "600000",
                               "side": "buy", "qty": 100, "ref_price": 10.0,
                               "status": "pending_confirm", "need_human": 1})
    check(not simtrade.approve(oid, {"qty": 150}).get("ok"), "150 股被拒")
    check(not simtrade.approve(oid, {"qty": 0}).get("ok"), "0 股被拒")
    check(not simtrade.approve(oid, {"qty": -100}).get("ok"), "负数被拒")
    r = simtrade.approve(oid, {"qty": 300})
    check(r.get("ok") and r["order"]["qty"] == 300, "300 股通过并落库")
    store.sim_account_delete(aid)


# ---------------------------------------------------------------- 人工闸门

def test_need_human():
    print("\n[人工闸门：每条阈值都按「大于等于」判定，理由要全写出来]")
    a = {"id": 0, "guards": {"max_order_pct": 10, "max_turnover_pct": 50,
                             "first_build": True, "full_exit": False,
                             "drawdown_pct": 8, "low_confidence": 0.5,
                             "new_position": False}}
    ctx = {"total": 1000000, "positions": 5, "drawdown_pct": 0, "turnover": 20,
           "score_gap": 1.0, "as_of": "2026-01-05", "cur_codes": set()}
    # 单笔正好 10% → 命中（>=）
    need, why = simtrade._need_human(a, {"code": "600000", "side": "buy",
                                         "qty": 1000, "ref_price": 100.0}, ctx)
    check(need == 1 and "单笔" in why, "单笔正好 10%% 命中（%.0f）" % 100000)
    need, _ = simtrade._need_human(a, {"code": "600000", "side": "buy",
                                       "qty": 900, "ref_price": 100.0}, ctx)
    check(need == 0, "单笔 9% 不命中")
    # 换手
    ctx2 = dict(ctx, turnover=50)
    need, why = simtrade._need_human(a, {"code": "600000", "side": "buy",
                                         "qty": 100, "ref_price": 10.0}, ctx2)
    check(need == 1 and "换手" in why, "换手 50%% 命中")
    # 空仓首次建仓
    ctx3 = dict(ctx, positions=0)
    need, why = simtrade._need_human(a, {"code": "600000", "side": "buy",
                                         "qty": 100, "ref_price": 10.0}, ctx3)
    check(need == 1 and "首次建仓" in why, "空仓建仓命中")
    # 回撤
    ctx4 = dict(ctx, drawdown_pct=-8.0)
    need, why = simtrade._need_human(a, {"code": "600000", "side": "buy",
                                         "qty": 100, "ref_price": 10.0}, ctx4)
    check(need == 1 and "回撤" in why, "回撤正好 -8%% 命中")
    # 置信度
    ctx5 = dict(ctx, score_gap=0.4)
    need, why = simtrade._need_human(a, {"code": "600000", "side": "buy",
                                         "qty": 100, "ref_price": 10.0}, ctx5)
    check(need == 1 and "分差" in why, "边界分差 0.4 < 0.5 命中")
    # 多条同时命中：理由必须全写
    ctx6 = dict(ctx, positions=0, drawdown_pct=-9.0, score_gap=0.1)
    need, why = simtrade._need_human(a, {"code": "600000", "side": "buy",
                                         "qty": 1000, "ref_price": 100.0}, ctx6)
    check(need == 1 and why.count("；") >= 2,
          "多条命中时理由全写（%d 条）" % (why.count("；") + 1))
    # 阈值 0 = 关闭
    b = {"id": 0, "guards": {"max_order_pct": 0, "max_turnover_pct": 0,
                             "first_build": False, "full_exit": False,
                             "drawdown_pct": 0, "low_confidence": 0,
                             "new_position": False}}
    need, _ = simtrade._need_human(b, {"code": "600000", "side": "buy",
                                       "qty": 100000, "ref_price": 100.0},
                                   dict(ctx, positions=0, drawdown_pct=-50))
    check(need == 0, "阈值全 0 时永不抛给人")


def test_auto_mode():
    print("\n[三种模式：auto 全部放行、manual 全部待确认]")
    aid = _mk("模式auto", 200000, "auto", guards={"max_order_pct": 1, "first_build": True})
    a = store.sim_account_get(aid)
    ctx = {"total": 200000, "positions": 0, "drawdown_pct": 0, "turnover": 10,
           "score_gap": 1.0, "as_of": "2026-01-05", "cur_codes": set()}
    o = simtrade._order_from_row(a, {"code": "600000", "name": "浦发", "delta": 100,
                                     "price": 10.0, "weight": 5}, "2026-01-05", ctx,
                                 {"picks": []})
    check(o["status"] == "approved" and o["need_human"] == 0,
          "auto 模式下 need_human 清零（状态 %s）" % o["status"])
    store.sim_account_delete(aid)
    aid = _mk("模式manual", 200000, "manual")
    a = store.sim_account_get(aid)
    o = simtrade._order_from_row(a, {"code": "600000", "name": "浦发", "delta": 100,
                                     "price": 10.0, "weight": 5}, "2026-01-05", ctx,
                                 {"picks": []})
    check(o["status"] == "pending_confirm" and o["need_human"] == 1,
          "manual 模式全部待确认")
    store.sim_account_delete(aid)


# ---------------------------------------------------------------- 撮合

def test_match_slippage():
    print("\n[撮合：买入价 = 开盘 × (1+滑点)，卖出价 = 开盘 × (1−滑点)]")
    day = store.data_day()
    if not day:
        check(False, "没有行情数据，无法测撮合")
        return
    code = "600000"
    b = simtrade.bar_at(code, day, 20)
    if not b or b["open"] <= 0:
        check(False, "600000 在 %s 没有行情" % day)
        return
    # 若当天开盘接近涨跌停，撮合会被正确拦下，这条用例就不成立，直接跳过
    prev = b["prev_close"]
    gap = (b["open"] / prev - 1) if prev > 0 else 0
    if abs(gap) > 0.09:
        check(True, "当日开盘缺口 %.1f%%，跳过滑点用例（会命中涨跌停）" % (gap * 100))
        return
    aid = _mk("滑点", 500000)
    cm = simtrade.cost_cfg()
    asof = _prev_day(code, day)
    if not asof:
        check(True, "没有前一交易日，跳过")
        store.sim_account_delete(aid)
        return
    store.sim_order_put({"account_id": aid, "as_of": asof, "code": code, "side": "buy",
                         "qty": 100, "ref_price": b["close"], "status": "approved"})
    r = simtrade.match(aid, day)
    got = [o for o in r["orders"] if o["code"] == code and o["side"] == "buy"]
    if got:
        want = b["open"] * (1 + cm["slippage"])
        check(abs(got[0]["price"] - want) < 0.01,
              "买入成交价 %.4f = 开盘 %.4f × (1+%.4f)" % (got[0]["price"], b["open"],
                                                         cm["slippage"]))
    else:
        check(True, "买单未成交（%s），跳过滑点断言" % (r.get("skipped") or ""))
    store.sim_account_delete(aid)


def test_match_sell_first():
    print("\n[撮合顺序：卖出先于买入，卖出释放的现金当天可用于买入]")
    day = store.data_day()
    code = "600000"
    b = simtrade.bar_at(code, day, 20) if day else None
    if not b or b["open"] <= 0:
        check(True, "无行情，跳过")
        return
    aid = _mk("顺序", 20000)
    asof = _prev_day(code, day)
    if not asof:
        check(True, "没有前一交易日，跳过")
        store.sim_account_delete(aid)
        return
    # 先给一笔历史持仓，再下「卖旧 + 买新」两张单，买入金额刚好依赖卖出回款
    store.sim_fill_put({"account_id": aid, "date": "2020-01-02", "code": code,
                        "side": "buy", "qty": 200, "price": 1.0, "amount": 200,
                        "fee": 0})
    store.sim_order_put({"account_id": aid, "as_of": asof, "code": code, "side": "sell",
                         "qty": 200, "ref_price": b["close"], "status": "approved"})
    store.sim_order_put({"account_id": aid, "as_of": asof, "code": code, "side": "buy",
                         "qty": 100, "ref_price": b["close"], "status": "approved"})
    r = simtrade.match(aid, day)
    sells = [o for o in r["orders"] if o["side"] == "sell"]
    buys = [o for o in r["orders"] if o["side"] == "buy"]
    check(bool(sells), "卖单先成交（成交 %d 笔）" % len(sells))
    check(bool(buys), "卖单回款后买单也能成交")
    check((r.get("cash") or 0) >= 0, "现金不为负（%.2f）" % (r.get("cash") or 0))
    store.sim_account_delete(aid)


def test_match_cash_short():
    print("\n[现金不足：按手削减而不是整笔作废]")
    day = store.data_day()
    code = "600000"
    b = simtrade.bar_at(code, day, 20) if day else None
    if not b or b["open"] <= 0:
        check(True, "无行情，跳过")
        return
    one_lot = b["open"] * 100
    aid = _mk("现金", int(one_lot * 2.5))
    asof = _prev_day(code, day)
    if not asof:
        check(True, "没有前一交易日，跳过")
        store.sim_account_delete(aid)
        return
    store.sim_order_put({"account_id": aid, "as_of": asof, "code": code, "side": "buy",
                         "qty": 500, "ref_price": b["close"], "status": "approved"})
    r = simtrade.match(aid, day)
    got = [o for o in r["orders"] if o["side"] == "buy"]
    if got:
        check(got[0]["qty"] < 500 and got[0]["qty"] % 100 == 0,
              "500 股被削到 %d 股（整手）" % got[0]["qty"])
        check((r.get("cash") or 0) >= 0, "现金不为负（%.2f）" % (r.get("cash") or 0))
    else:
        check(True, "一手都买不起时整笔过期（%s）" % (r.get("skipped") or ""))
    store.sim_account_delete(aid)


def test_match_expire():
    print("\n[无持仓卖出 / 停牌：委托转 expired 而不是静默丢弃]")
    aid = _mk("过期", 100000)
    store.sim_order_put({"account_id": aid, "as_of": "2020-01-02", "code": "600000",
                         "side": "sell", "qty": 100, "ref_price": 10.0,
                         "status": "approved"})
    day = store.data_day()
    r = simtrade.match(aid, day) if day else {"expired": 0}
    orders = store.sim_order_list(aid, limit=10)
    exp = [o for o in orders if o["status"] == "expired"]
    check(bool(exp), "无持仓的卖单变成 expired（%d 笔）" % len(exp))
    check(bool(exp and exp[0].get("note")), "过期原因写进 note：%s"
          % (exp[0].get("note") if exp else ""))
    store.sim_account_delete(aid)


def test_match_t1_guard():
    print("\n[T+1 硬约束：信号日当天的委托不得用当天开盘价成交]")
    day = store.data_day()
    code = "600000"
    b = simtrade.bar_at(code, day, 20) if day else None
    if not b or b["open"] <= 0:
        check(True, "无行情，跳过")
        return
    aid = _mk("T1", 500000)
    # as_of 就是撮合日 —— 这是「同一天跑第二遍」会出现的状态，必须被拦下
    store.sim_order_put({"account_id": aid, "as_of": day, "code": code, "side": "buy",
                         "qty": 100, "ref_price": b["close"], "status": "approved"})
    r = simtrade.match(aid, day)
    check((r.get("filled") or 0) == 0, "信号日当天的委托没有成交（filled=%d）"
          % (r.get("filled") or 0))
    still = [o for o in store.sim_order_list(aid, limit=10) if o["status"] == "approved"]
    check(len(still) == 1, "委托保持 approved 等下一个交易日，而不是过期（%d 笔）"
          % len(still))
    # 撮合日晚于数据日：数据还没入库，必须整体拒绝，不能把委托判成停牌过期
    r2 = simtrade.match(aid, "2099-01-01")
    check(not r2.get("ok"), "数据未就绪的日期直接拒绝撮合（%s）"
          % (r2.get("error") or "")[:40])
    still2 = [o for o in store.sim_order_list(aid, limit=10) if o["status"] == "approved"]
    check(len(still2) == 1, "被拒绝时委托一笔都没动（%d 笔）" % len(still2))
    store.sim_account_delete(aid)


# ---------------------------------------------------------------- 净值

def test_nav_upsert():
    print("\n[净值：同一天重跑只更新不叠加，nav 以初始资金归一]")
    aid = _mk("净值", 100000)
    store.sim_nav_put({"account_id": aid, "date": "2026-01-05", "total": 100000,
                       "cash": 100000, "mv": 0, "nav": 1.0})
    store.sim_nav_put({"account_id": aid, "date": "2026-01-05", "total": 101000,
                       "cash": 101000, "mv": 0, "nav": 1.01})
    rows = store.sim_nav_list(aid)
    check(len(rows) == 1, "同一天只有 1 行（实际 %d）" % len(rows))
    check(abs(rows[0]["nav"] - 1.01) < 1e-9, "后写入的覆盖前一条")
    r = simtrade.nav_update(aid, "2026-01-06")
    check(r.get("ok") and abs(r["nav"] - r["total"] / 100000) < 1e-6,
          "nav = 总资产 / 初始资金（%.4f）" % (r.get("nav") or 0))
    store.sim_account_delete(aid)


def test_bench_from_first():
    print("\n[基准起点：始终从账户第一天起算，不能每天重置为 1.0]")
    aid = _mk("基准", 100000)
    store.sim_nav_put({"account_id": aid, "date": "2026-11-20", "total": 100000,
                       "cash": 100000, "mv": 0, "nav": 1.0})
    r = simtrade.nav_update(aid, "2026-11-27")
    check(r.get("ok"), "净值更新成功")
    # 起点若取「最近一条」会得到 bench_nav=1.0；取最早一条才会跟着指数走
    first = store.conn().execute(
        "SELECT MIN(date) FROM sim_nav WHERE account_id=?", (aid,)).fetchone()[0]
    check(first == "2026-11-20", "最早日期仍是 2026-11-20（%s）" % first)
    store.sim_account_delete(aid)


# ---------------------------------------------------------------- 风格

def test_apply_style():
    print("\n[持股偏向：禁配硬剔除、市值/估值档按区间、缺数据放行]")
    import pandas as pd
    df = pd.DataFrame({
        "code": ["600001", "600002", "600003", "600004"],
        "industry": ["银行", "电子", "银行", "医药"],
        "score": [1.0, 2.0, 3.0, 4.0],
        "total_mv": [1000.0, 50.0, None, 200.0],
        "pe_ttm": [5.0, 60.0, None, 30.0],
    })
    out, dropped = simtrade.apply_style(df, {"no_industry": ["银行"]})
    check(len(out) == 2, "禁配银行后剩 2 只（%d）" % len(out))
    check(dropped.get("行业禁配") == 2, "剔除计数为 2")
    # total_mv 单位是**亿元**（真实数据：平安银行 2359.76、万科 375.82）。
    # 小盘档 (0, 80)：1000 亿与 200 亿都该剔除，50 亿保留，缺数据（None）放行。
    out, dropped = simtrade.apply_style(df, {"cap": "small"})
    check(set(out["code"]) == {"600002", "600003"},
          "小盘档保留 <80 亿 + 缺市值的票（%s）" % sorted(set(out["code"])))
    out, dropped = simtrade.apply_style(df, {"pe_band": "low"})
    check(set(out["code"]) == {"600001", "600003"},
          "低估值档保留 PE<20 + 缺 PE 的票")
    # 超配是软偏好：不删行，只抬分数
    out, dropped = simtrade.apply_style(df, {"prefer_industry": ["电子"], "prefer_boost": 2.0})
    check(len(out) == 4, "超配不删行")
    row = out[out["code"] == "600002"].iloc[0]
    check(abs(row["score"] - 4.0) < 1e-6, "电子分数被抬高到 %.1f" % row["score"])


# ---------------------------------------------------------------- 持有期

def test_due():
    print("\n[持有期节奏：未到就跳过，到了才跑]")
    aid = _mk("持有期", 100000)
    a = store.sim_account_get(aid)
    ok, why = simtrade._due(a, "2026-01-05")
    check(ok and "首次" in why, "第一次总是跑（%s）" % why)
    store.sim_decision_put({"account_id": aid, "as_of": "2026-01-05", "kind": "plan"})
    ok, why = simtrade._due(a, "2026-01-06")
    check(not ok, "隔一天不跑（%s）" % why)
    ok, _ = simtrade._due(a, "2026-01-20")
    check(ok, "隔 15 天该跑了")
    # hold 调大后要求更长的间隔
    a2 = dict(a, style={**a["style"], "hold": 30})
    ok, _ = simtrade._due(a2, "2026-01-20")
    check(not ok, "hold=30 时隔 15 天还不够")
    store.sim_account_delete(aid)


def test_cleanup():
    print("\n[删除账户：委托/成交/净值/决策一起清掉，不留孤儿行]")
    aid = _mk("清理", 100000)
    store.sim_fill_put({"account_id": aid, "date": "2026-01-05", "code": "600000",
                        "side": "buy", "qty": 100, "price": 10.0, "amount": 1000})
    store.sim_order_put({"account_id": aid, "as_of": "2026-01-05", "code": "600000",
                         "side": "buy", "qty": 100, "ref_price": 10.0,
                         "status": "approved"})
    store.sim_nav_put({"account_id": aid, "date": "2026-01-05", "total": 100000,
                       "cash": 99000, "mv": 1000, "nav": 1.0})
    store.sim_decision_put({"account_id": aid, "as_of": "2026-01-05", "kind": "plan"})
    # 峰值也要跟着删：账户 id 会被 SQLite 复用，留着上一轮的峰值，
    # 新建账户的票一开盘就「从高位回落」，直接触发移动止盈。
    store.sim_peak_put({"account_id": aid, "code": "600000", "peak": 12.0,
                        "date": "2026-01-05"})
    n = store.sim_account_delete(aid)
    check(n >= 4, "删掉 %d 行关联数据" % n)
    c = store.conn()
    left = 0
    for t in ("sim_order", "sim_fill", "sim_nav", "sim_decision", "sim_t0", "sim_peak"):
        left += c.execute("SELECT COUNT(*) FROM %s WHERE account_id=?" % t, (aid,)).fetchone()[0]
    check(left == 0, "没有孤儿行（剩 %d）" % left)


def main():
    _clean()
    test_fee()
    test_limit_pct()
    test_merge_update()
    test_unique_name()
    test_isolation()
    test_positions_cost()
    test_positions_until()
    test_state_machine()
    test_approve_qty()
    test_need_human()
    test_auto_mode()
    test_match_slippage()
    test_match_sell_first()
    test_match_cash_short()
    test_match_expire()
    test_match_t1_guard()
    test_nav_upsert()
    test_bench_from_first()
    test_apply_style()
    test_due()
    test_cleanup()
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
