# -*- coding: utf-8 -*-
"""模拟盘自主决策层（simauto）的守门测试。

守的是八件「错了也看不出来」的事：
  1. 止损：跌到阈值卖出全部可卖量，理由里带现价与成本
  2. 移动止盈的「启动」看峰值不看当前浮盈 —— 涨到 +25% 再回落到 +17% 必须触发
  3. 每票每日只风控一次（卖出不改成本，条件仍成立，没这道闸门一天卖光）
  4. T+1：当日买入触发止损也卖不出去，且必须写清原因，不能静默跳过
  5. 风控与做T 互斥：有未买回的做T 时跳过，否则止损完立刻买回
  6. 暂停只停自动动作，手动下单仍可用
  7. 手动下单与自动单共用校验：代码格式 / 整手 / 可卖量 / 现金
  8. 每日复查的权重分母是总资产（含现金），不是持仓市值

全部用桩件，不联网、不调 LLM。
"""
import datetime as dt

import simauto
import simintraday
import simtrade
import store

FAILED = []
PREFIX = "ZZ测试自主_"
DAY = "2026-12-01"          # 周二
PREV = "2026-11-30"


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


def _clean():
    for a in store.sim_account_list():
        if str(a.get("name") or "").startswith(PREFIX):
            store.sim_peak_del(a["id"])
            store.sim_account_delete(a["id"])


def _mk(name, cap=200000, **kw):
    params = {"risk_auto": True, "stop_loss": 8.0, "take_profit": 20.0,
              "trail": 6.0, "review_daily": True, "t0_auto": False,
              "t0_rounds": 0}
    params.update(kw.pop("params", {}) or {})
    r = simtrade.create({"name": PREFIX + name, "initial_capital": cap,
                         "params": params, **kw})
    assert r.get("ok"), r
    return r["id"]


def _seed(aid, code, qty, price, date):
    """直接写一条成交当作底仓。date=PREV 是「昨天买的」，=DAY 是「今天买的」。"""
    amt = qty * price
    store.sim_fill_put({"account_id": aid, "order_id": 0, "date": date,
                        "code": code, "side": "buy", "qty": qty, "price": price,
                        "amount": amt, "commission": 5.0, "tax": 0.0,
                        "slippage": 0.0, "fee": 5.0, "note": "测试底仓"})
    a = store.sim_account_get(aid)
    store.sim_account_cash(aid, float(a.get("cash") or 0) - amt - 5.0)


def _q(price, hi=None):
    return {"price": price, "high": hi if hi is not None else price}


def _at(h, m=30):
    return dt.datetime(2026, 12, 1, h, m)


# ---------------------------------------------------------------- 止损

def test_stop_loss():
    print("\n[止损：-9% 触发，卖出全部可卖量]")
    aid = _mk("止损")
    _seed(aid, "600001", 1000, 10.0, PREV)
    a = store.sim_account_get(aid)
    r = simauto.risk_exits(a, {"600001": _q(9.1)}, DAY, _at(10))
    sold = r.get("sold") or []
    check(len(sold) == 1, "卖出一笔（实际 %d）" % len(sold))
    if sold:
        check(sold[0]["qty"] == 1000, "卖出全部 1000 股（实际 %s）" % sold[0]["qty"])
        check("止损" in (sold[0].get("why") or ""), "理由写明止损")
        check(abs(sold[0]["gain"] + 9.0) < 0.2, "浮亏记为 -9%%（实际 %.2f）" % sold[0]["gain"])
    pos = {p["code"]: p["qty"] for p in simtrade.positions_of(aid)}
    check("600001" not in pos, "持仓已清掉（真的减仓，不是做T）")
    ords = [o for o in store.sim_order_list(aid, limit=50)
            if str(o.get("source")) == "risk"]
    check(len(ords) == 1 and ords[0]["status"] == "filled", "留了一笔 source=risk 的已成交委托")
    check(not store.sim_peak_get(aid, "600001"), "清仓后峰值记录已删除")
    _clean()


def test_stop_loss_off():
    print("\n[风控关闭：同一个跌幅不动作]")
    aid = _mk("风控关", params={"risk_auto": False})
    _seed(aid, "600001", 1000, 10.0, PREV)
    a = store.sim_account_get(aid)
    r = simauto.risk_exits(a, {"600001": _q(9.1)}, DAY, _at(10))
    check(not (r.get("sold") or []), "没有卖出")
    check("关闭" in (r.get("skipped") or ""), "跳过原因写明「风控自动出场已关闭」")
    _clean()


# ---------------------------------------------------------------- 移动止盈

def test_trail_from_peak():
    print("\n[移动止盈：启动看峰值，不看当前浮盈]")
    aid = _mk("移动止盈")
    _seed(aid, "600002", 1000, 10.0, PREV)
    a = store.sim_account_get(aid)
    # 第一轮：涨到 12.5（+25%），已过 20% 启动线，但没有回落，不该卖
    r1 = simauto.risk_exits(a, {"600002": _q(12.4, 12.5)}, DAY, _at(10))
    check(not (r1.get("sold") or []), "涨到 +25% 不卖（还没回落）")
    pk = store.sim_peak_get(aid, "600002") or {}
    check(abs(float(pk.get("peak") or 0) - 12.5) < 1e-6,
          "峰值记为 12.5（实际 %s）" % pk.get("peak"))
    # 第二轮：回落到 11.7 —— 当前浮盈只剩 +17%，低于 20% 启动线，
    # 但峰值曾到 +25%，所以必须触发。这条是回归：用当前 gain 当启动条件会永不触发。
    r2 = simauto.risk_exits(a, {"600002": _q(11.7)}, DAY, _at(13))
    sold = r2.get("sold") or []
    check(len(sold) == 1, "回落 6.4%% 触发卖出（实际 %d）" % len(sold))
    if sold:
        check("移动止盈" in (sold[0].get("why") or ""), "理由写明移动止盈")
        check(sold[0]["gain"] < 20, "当前浮盈 %.1f%% 已低于启动线，仍触发" % sold[0]["gain"])
    _clean()


def test_trail_not_armed():
    print("\n[移动止盈：没到过启动线，回落也不卖]")
    aid = _mk("未启动")
    _seed(aid, "600003", 1000, 10.0, PREV)
    a = store.sim_account_get(aid)
    r1 = simauto.risk_exits(a, {"600003": _q(11.0, 11.5)}, DAY, _at(10))
    check(not (r1.get("sold") or []), "峰值 +15% 未到 20%，不启动")
    # 从 11.5 回落 7% 到 10.7（-7%，还没到 -8% 止损）→ 不该卖
    r2 = simauto.risk_exits(a, {"600003": _q(10.7)}, DAY, _at(13))
    check(not (r2.get("sold") or []), "回落 7% 但未启动过，不卖")
    _clean()


# ---------------------------------------------------------------- 闸门

def test_risk_once_per_day():
    print("\n[每票每日只风控一次]")
    aid = _mk("每日一次")
    _seed(aid, "600004", 700, 10.0, PREV)     # 可卖 700
    _seed(aid, "600004", 300, 10.0, DAY)      # 当日买入，不可卖
    a = store.sim_account_get(aid)
    r1 = simauto.risk_exits(a, {"600004": _q(9.0)}, DAY, _at(10))
    check(len(r1.get("sold") or []) == 1, "第一次触发卖出")
    r2 = simauto.risk_exits(a, {"600004": _q(9.0)}, DAY, _at(10, 32))
    check(not (r2.get("sold") or []), "第二轮不再卖")
    kept = r2.get("kept") or []
    check(any("今日已风控卖出过" in (k.get("why") or "") for k in kept),
          "留在 kept 里写明「今日已风控卖出过」")
    _clean()


def test_t1_kept():
    print("\n[T+1：当日买入触发止损也卖不出去，原因要写清]")
    aid = _mk("T+1")
    _seed(aid, "600005", 1000, 10.0, DAY)     # 今天买的
    a = store.sim_account_get(aid)
    r = simauto.risk_exits(a, {"600005": _q(8.5)}, DAY, _at(14))
    check(not (r.get("sold") or []), "没有卖出（T+1）")
    kept = r.get("kept") or []
    check(any("当日买入" in (k.get("why") or "") for k in kept),
          "kept 写明「当日买入，T+1 才能卖」")
    _clean()


def test_open_t0_skip():
    print("\n[风控与做T 互斥：有未买回的做T 就跳过]")
    aid = _mk("做T互斥")
    _seed(aid, "600006", 1000, 10.0, PREV)
    store.sim_t0_put({"account_id": aid, "date": DAY, "code": "600006",
                      "name": "测试", "qty": 300, "sell_px": 10.5,
                      "sell_at": DAY + " 10:00:00", "sell_fill": 1,
                      "status": "open", "reason": "测试做T"})
    a = store.sim_account_get(aid)
    r = simauto.risk_exits(a, {"600006": _q(9.0)}, DAY, _at(11))
    check(not (r.get("sold") or []), "没有卖出")
    kept = r.get("kept") or []
    check(any("做T" in (k.get("why") or "") for k in kept),
          "kept 写明「有未买回的做T，等它走完再风控」")
    _clean()


def test_paused():
    print("\n[暂停：自动动作全停，手动仍可用]")
    aid = _mk("暂停")
    _seed(aid, "600007", 1000, 10.0, PREV)
    r = simauto.pause(aid, True)
    check(r.get("ok") and r.get("status") == "paused", "已暂停")
    check(store.sim_account_get(aid)["status"] == "paused", "库里状态是 paused")
    real = simintraday.quotes_for
    simintraday.quotes_for = lambda codes, today="": (
        {c: {"price": 9.0, "prev_close": 10.0, "high": 10.2, "low": 8.9,
             "time": DAY.replace("-", "") + "103000"} for c in codes}, "")
    try:
        t = simintraday.tick(aid, _at(10))
        check(t.get("skipped"), "盘中 tick 被跳过")
        check("停用" in (t.get("note") or ""), "跳过原因写明账户已停用")
        # 暂停不影响手动下单
        m = simauto.manual_order(aid, "600007", "sell", 100, DAY, _at(10))
        check(m.get("ok"), "暂停后手动卖出仍然成交（%s）" % (m.get("error") or ""))
    finally:
        simintraday.quotes_for = real
        _clean()


# ---------------------------------------------------------------- 手动下单

def test_manual():
    print("\n[手动下单：与自动单共用校验]")
    aid = _mk("手动", cap=100000)
    real = simintraday.quotes_for
    simintraday.quotes_for = lambda codes, today="": (
        {c: {"price": 10.0} for c in codes}, "")
    try:
        r = simauto.manual_order(aid, "60005", "buy", 100, DAY, _at(10))
        check(not r.get("ok") and "6 位" in (r.get("error") or ""),
              "5 位代码被拒（不会被补成 060005）")
        r = simauto.manual_order(aid, "600008", "buy", 150, DAY, _at(10))
        check(not r.get("ok") and "100 股" in (r.get("error") or ""), "非整手被拒")
        r = simauto.manual_order(aid, "600008", "sell", 100, DAY, _at(10))
        check(not r.get("ok") and "可卖" in (r.get("error") or ""), "无持仓卖出被拒")
        r = simauto.manual_order(aid, "600008", "buy", 20000, DAY, _at(10))
        check(not r.get("ok") and "现金不足" in (r.get("error") or ""), "现金不足被拒")
        cash0 = float(store.sim_account_get(aid)["cash"])
        r = simauto.manual_order(aid, "600008", "buy", 1000, DAY, _at(10))
        check(r.get("ok") and r.get("filled"), "正常买入立刻成交")
        cash1 = float(store.sim_account_get(aid)["cash"])
        check(cash1 < cash0, "现金已扣（%.2f → %.2f）" % (cash0, cash1))
        check(abs((cash0 - cash1) - 10000) < 60,
              "扣款约 1 万（含费用，实际 %.2f）" % (cash0 - cash1))
        # 当日买入不可卖：T+1
        r = simauto.manual_order(aid, "600008", "sell", 1000, DAY, _at(11))
        check(not r.get("ok") and "可卖" in (r.get("error") or ""),
              "当日买入当天卖出被拒（T+1）")
        # 成交记进决策档案，事后能查「人工干预了几次」
        kinds = [d.get("kind") for d in store.sim_decision_list(aid, limit=20)]
        check("manual" in kinds, "写了一条 kind=manual 的决策记录")
    finally:
        simintraday.quotes_for = real
        _clean()


# ---------------------------------------------------------------- 每日复查

def test_review_drop_out():
    print("\n[每日复查：跌出候选池全卖]")
    aid = _mk("复查出池", cap=100000)
    _seed(aid, "600011", 1000, 10.0, PREV)
    _seed(aid, "600012", 1000, 10.0, PREV)
    real_pm, real_pick = simtrade.price_map, simtrade.pick_for
    simtrade.price_map = lambda codes, date="": {}      # 用成本价，结果可预期
    simtrade.pick_for = lambda a, as_of="": {"ok": True, "picks": [{"code": "600011"}]}
    try:
        r = simauto.daily_review(store.sim_account_get(aid), DAY)
        sold = r.get("sold") or []
        codes = [x["code"] for x in sold]
        check(codes == ["600012"], "只卖跌出池的那只（实际 %s）" % codes)
        if sold:
            check(sold[0]["qty"] == 1000, "全卖 1000 股（实际 %s）" % sold[0]["qty"])
            check("跌出候选池" in (sold[0].get("why") or ""), "理由写明跌出候选池")
        # 复查不按现价成交：只生成 approved 委托，等下一次撮合
        o = store.sim_order_get(sold[0]["id"]) if sold else {}
        check(o.get("status") == "approved", "委托状态 approved（等撮合，不假设收盘价成交）")
    finally:
        simtrade.price_map, simtrade.pick_for = real_pm, real_pick
        _clean()


def test_review_trim():
    print("\n[每日复查：权重超标减到上限，分母是总资产]")
    aid = _mk("复查减仓", cap=100000)
    _seed(aid, "600011", 3000, 10.0, PREV)     # 3 万市值 / 总资产 10 万 = 30%
    real_pm, real_pick = simtrade.price_map, simtrade.pick_for
    simtrade.price_map = lambda codes, date="": {}
    simtrade.pick_for = lambda a, as_of="": {"ok": True, "picks": [{"code": "600011"}]}
    try:
        r = simauto.daily_review(store.sim_account_get(aid), DAY)
        sold = r.get("sold") or []
        check(len(sold) == 1, "生成一笔减仓（实际 %d）" % len(sold))
        if sold:
            # 30% → 减到 10%：目标 1 万，现 3 万，卖 (30000-10000)/10 = 2000 股
            check(sold[0]["qty"] == 2000, "减 2000 股（实际 %s）" % sold[0]["qty"])
            check("超过上限" in (sold[0].get("why") or ""), "理由写明超过上限")
            # 若分母错用「持仓市值之和」，w 会是 100%，会减到只剩 300 股
            check(sold[0]["qty"] != 2700, "没有按「持仓市值之和」当分母过度减仓")
    finally:
        simtrade.price_map, simtrade.pick_for = real_pm, real_pick
        _clean()


def test_review_off():
    print("\n[每日复查关闭时不动作]")
    aid = _mk("复查关", cap=100000, params={"review_daily": False})
    _seed(aid, "600011", 1000, 10.0, PREV)
    r = simauto.daily_review(store.sim_account_get(aid), DAY)
    check(not (r.get("sold") or []), "没有卖出")
    check("关闭" in (r.get("skipped") or ""), "跳过原因写明已关闭")
    _clean()


# ---------------------------------------------------------------- 参数与状态

def test_clamp():
    print("\n[参数夹取：止损 2~30%、trail 必须小于 take_profit]")
    aid = _mk("夹取", params={"stop_loss": 0.5, "take_profit": 20, "trail": 25})
    p = simtrade._params_of(store.sim_account_get(aid))
    check(p["stop_loss"] == 2.0, "止损 0.5 被抬到 2（实际 %s）" % p["stop_loss"])
    check(p["trail"] == 10.0, "trail 25 ≥ tp 20 被压到 10（实际 %s）" % p["trail"])
    aid2 = _mk("夹取2", params={"stop_loss": 90, "take_profit": 200, "trail": 0})
    p2 = simtrade._params_of(store.sim_account_get(aid2))
    check(p2["stop_loss"] == 30.0, "止损 90 被压到 30（实际 %s）" % p2["stop_loss"])
    check(p2["take_profit"] == 100.0, "止盈 200 被压到 100（实际 %s）" % p2["take_profit"])
    check(p2["trail"] == 1.0, "trail 0 被抬到 1（实际 %s）" % p2["trail"])
    _clean()


def test_status():
    print("\n[自主状态：在不在跑 / 为什么不动]")
    aid = _mk("状态")
    s = simauto.status(aid)
    check(s.get("ok"), "返回 ok")
    check(s.get("enabled"), "默认是启用的")
    check(s["params"]["risk_auto"] is True, "默认开了盘中风控")
    check("why" in s and s["why"], "给了不动作的原因：%s" % s.get("why"))
    # 持有期未到时，原因里不能出现两层「持有期未到」这种叠字
    simauto.pause(aid, True)
    s2 = simauto.status(aid)
    check(not s2.get("enabled"), "暂停后 enabled=False")
    check("暂停" in (s2.get("why") or ""), "原因写明已暂停")
    _clean()


def main():
    print("=" * 60)
    _clean()
    try:
        test_stop_loss()
        test_stop_loss_off()
        test_trail_from_peak()
        test_trail_not_armed()
        test_risk_once_per_day()
        test_t1_kept()
        test_open_t0_skip()
        test_paused()
        test_manual()
        test_review_drop_out()
        test_review_trim()
        test_review_off()
        test_clamp()
        test_status()
    finally:
        _clean()
    print("\n" + "=" * 60)
    if FAILED:
        print("%d 项失败：" % len(FAILED))
        for x in FAILED:
            print("  - " + x)
        raise SystemExit(1)
    print("全部通过")


if __name__ == "__main__":
    main()
