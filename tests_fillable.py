# -*- coding: utf-8 -*-
"""P0-4 回归：差额单里不许出现买不到 / 卖不掉的单，成本公式只有一个定义。

为什么值得单独锁：
  · 差额单是给人照着下单的。一字涨停的买单写进去，柜台废单，或者排到收盘
    也买不到 —— 而表上看着像「已计划买入」，组合权重、预计成本全按它算过了，
    等于凭空多出一个仓位。**这个错不会报任何异常。**
  · 成本公式原来在 bench / review 里各写四五遍，其中一处把 2× 滑点漏了。
    每处单独看都像对的，只有放在一起才会发现成本表和曲线对不上。

验收（审计 L3 / A8 / A9）：
  · 差额单不含一字涨停买单；行仍在表里且标 unfillable，不静默消失
  · 回放/差额单都输出 filtered_count
  · 30/60/100% 换手三档成本与单一纯函数一致
"""
import bench
import portfolio
import store

store.plan_put = lambda p: 0
FAILED = []


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


PICKS = [{"code": "60010%d" % i, "name": "S%d" % i, "score": 3 - i,
          "close": 10.0, "industry": "行业%d" % i} for i in range(3)]
BASE = {"mode": "equal", "topk": 3, "n_drop": 0, "turnover_cap": 1.0, "min_trade": 0}
FULL = dict(BASE, cash_floor=0.0, max_w=1.0, ind_cap=1.0)


def old_pos(code="000001", avail=10000, qty=10000):
    return [{"code": code, "name": "OLD", "qty": qty, "avail": avail,
             "cost": 10.0, "price": 10.0, "mv": qty * 10.0}]


def test_fill_block_pure():
    print("\n[可成交性判定是纯函数：不传行情就一律放行]")
    check(portfolio._fill_block(None, "600100") == (True, ""),
          "tradable=None 时放行（portfolio 不该自己联网）")
    t = {"600100": {"ok_buy": False, "why_buy": "一字涨停",
                    "ok_sell": True, "why_sell": ""}}
    check(portfolio._fill_block(t, "600100", "buy") == (False, "一字涨停"),
          "买单被拦并给出原因")
    check(portfolio._fill_block(t, "600100", "sell") == (True, ""),
          "同一只票卖单不受影响（一字涨停照样能卖）")
    check(portfolio._fill_block(t, "999999", "buy") == (True, ""),
          "没提供可成交性的票默认放行")


def test_limit_up_buy_excluded():
    print("\n[一字涨停的买单不进差额单，但行还在表里]")
    tradable = {"600100": {"ok_buy": False, "why_buy": "一字涨停（全天最低价就是涨停价）",
                           "ok_sell": True, "why_sell": ""}}
    r = portfolio.target(PICKS, capital=1000000, current=[], patch=FULL,
                         tradable=tradable)
    codes = [x["code"] for x in r["buys"]]
    check("600100" not in codes, "600100 不在可下发的买单里，实际：%s" % codes)
    check(len(codes) == 2, "另外两只照常买入，实际 %d 只" % len(codes))
    row = next(x for x in r["rows"] if x["code"] == "600100")
    check(row["action"] == "买不到", "行标「买不到」，实际 %r" % row["action"])
    check(row.get("unfillable") is True, "行带 unfillable 标记")
    check(row["delta"] == 0 and row["target_qty"] == 0,
          "delta 与 target_qty 归零，不能按它算仓位")
    check("一字涨停" in (row.get("note") or ""), "备注写清为什么买不到")
    check(r["filtered_count"] == 1, "filtered_count=1，实际 %s" % r["filtered_count"])
    check([x["code"] for x in r["unfillable"]] == ["600100"], "unfillable 列表能查到它")


def test_limit_down_sell_excluded():
    print("\n[一字跌停的卖单同样不进差额单]")
    tradable = {"000001": {"ok_buy": True, "why_buy": "",
                           "ok_sell": False, "why_sell": "一字跌停（全天最高价就是跌停价）"}}
    r = portfolio.target(PICKS, capital=1000000, current=old_pos(), patch=BASE,
                         tradable=tradable)
    sells = [x["code"] for x in r["sells"]]
    check("000001" not in sells, "一字跌停的持仓不出现在卖单里，实际：%s" % sells)
    row = next(x for x in r["rows"] if x["code"] == "000001")
    check(row["action"] == "卖不掉", "行标「卖不掉」，实际 %r" % row["action"])
    check(row["target_qty"] == 10000, "卖不掉就还是满仓，target_qty 不能归零")


def test_suspended_blocked():
    print("\n[停牌：买不了也卖不了]")
    tradable = {"600100": {"ok_buy": False, "why_buy": "当日无成交价（停牌）",
                           "ok_sell": False, "why_sell": "当日无成交价（停牌）"}}
    r = portfolio.target(PICKS, capital=1000000, current=[], patch=FULL,
                         tradable=tradable)
    check("600100" not in [x["code"] for x in r["buys"]], "停牌的票不下买单")
    check(r["filtered_count"] == 1, "计入 filtered_count")


def test_partial_limit_up_allowed():
    print("\n[涨停但盘中打开过：放行，只在备注里提醒]")
    tradable = {"600100": {"ok_buy": True, "why_buy": "涨停但盘中打开过，能否买到看排队",
                           "ok_sell": True, "why_sell": ""}}
    r = portfolio.target(PICKS, capital=1000000, current=[], patch=FULL,
                         tradable=tradable)
    codes = [x["code"] for x in r["buys"]]
    check("600100" in codes, "能买到的涨停票不该被拦掉（替用户择时是越界）")
    row = next(x for x in r["rows"] if x["code"] == "600100")
    check("排队" in (row.get("note") or ""), "备注要说明取决于排队")


def test_cost_single_source():
    print("\n[成本公式只有一个定义：30/60/100% 三档必须与它一致]")
    for k in (0.3, 0.6, 1.0):
        for s in (0, 10, 30):
            got = bench.period_cost(k, s)
            want = k * (bench.FIXED_COST + 2.0 * s / 10000.0)
            check(abs(got - want) < 1e-12,
                  "period_cost(%s, %s) = %s" % (k, s, got))
    rows = bench.cost_grid(0.10, hold=10, slip_bps=(0, 10, 30),
                           turnovers=(0.3, 0.6, 1.0), actual_turnover=None)
    check(len(rows) == 3, "三档换手都在（实际 %d 行）" % len(rows))
    for row in rows:
        for cell in row["cells"]:
            want = (bench.TRADING_DAYS / 10.0) * bench.period_cost(row["turnover"], cell["slip_bp"])
            check(abs(cell["cost"] - round(want * 100, 2)) < 0.02,
                  "换手 %s / 滑点 %s：表里 %.2f vs 纯函数 %.2f"
                  % (row["turnover"], cell["slip_bp"], cell["cost"], want * 100))


def test_breakeven_roundtrip():
    print("\n[盈亏平衡滑点是 period_cost 的反解]")
    for gross in (0.01, 0.02, 0.05):
        s = bench.breakeven_slip_bp(gross)            # bp
        back = bench.period_cost(1.0, s)              # 换手 1 时应等于 gross
        check(abs(back - gross) < 1e-9,
              "gross=%.2f%% → 盈亏平衡 %.1fbp → 反解回 %.6f" % (gross * 100, s, back))


if __name__ == "__main__":
    test_fill_block_pure()
    test_limit_up_buy_excluded()
    test_limit_down_sell_excluded()
    test_suspended_blocked()
    test_partial_limit_up_allowed()
    test_cost_single_source()
    test_breakeven_roundtrip()
    if FAILED:
        print("\n失败 %d 项：%s" % (len(FAILED), "；".join(FAILED)))
        raise SystemExit(1)
    print("\n全部通过")
