# -*- coding: utf-8 -*-
"""基准与成本体检的纯计算回归：指标口径、成本表、盈亏平衡滑点。"""
import bench

FAILED = []


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


def test_metrics_identity():
    print("\n[指标：组合=基准 时超额为 0、beta=1、TE=0]")
    r = [0.001, -0.002, 0.003, 0.0, 0.0015] * 40
    m = bench.metrics(r, r)
    check(m["n"] == 200, "样本数应为 200（实际 %s）" % m["n"])
    check(abs(m["excess_ann"] or 0) < 0.01, "超额年化应≈0（实际 %s）" % m["excess_ann"])
    check(abs((m["beta"] or 0) - 1) < 0.01, "beta 应≈1（实际 %s）" % m["beta"])
    check((m["te"] or 0) < 0.01, "跟踪误差应≈0（实际 %s）" % m["te"])
    check(m["ir"] is None or abs(m["ir"]) < 0.01, "IR 应≈0（实际 %s）" % m["ir"])
    check(m["excess_dd"] == 0, "超额回撤应为 0（实际 %s）" % m["excess_dd"])


def test_metrics_direction():
    print("\n[指标：组合每天多 0.1% → 超额为正]")
    m = bench.metrics([0.001] * 100, [0.0] * 100)
    check((m["excess_ann"] or 0) > 0, "超额应为正（实际 %s）" % m["excess_ann"])
    check(m["beta"] in (None, 0), "基准无波动时 beta 应为 0/None（实际 %s）" % m["beta"])
    check(m["win_rate"] == 100.0, "每日都跑赢 → 胜率 100（实际 %s）" % m["win_rate"])


def test_metrics_short_sample():
    print("\n[指标：样本不足 20 天不下结论]")
    m = bench.metrics([0.01] * 5, [0.0] * 5)
    check(m["n"] == 5 and m["ann"] is None, "5 天应返回空年化")


def test_cost_grid():
    print("\n[成本表：换手 100%、10 日持有、0 滑点 = 年 25.2 次 × 0.1%]")
    g = bench.cost_grid(0.20, 10, slip_bps=(0, 5), turnovers=(1.0,))
    row = g[0]
    check(row["turnover"] == 1.0, "换手档应为 1.0")
    c0 = row["cells"][0]
    check(abs(c0["cost"] - 2.52) < 0.01, "固定成本应 2.52%%（实际 %s）" % c0["cost"])
    check(abs(c0["net"] - 17.48) < 0.01, "净收益应 17.48（实际 %s）" % c0["net"])
    c5 = row["cells"][1]
    check(abs(c5["cost"] - 5.04) < 0.01, "5bp 滑点往返后成本 5.04%%（实际 %s）" % c5["cost"])


def test_breakeven():
    print("\n[盈亏平衡：日超额 0.05%、日换手 10%]")
    r = [0.0005] * 252
    t = [0.1] * 252
    s = bench.breakeven_slippage(r, t, 0.0)
    check(s is not None and 15 <= s <= 30, "平衡滑点应在 15~30bp（实际 %s）" % s)
    check(bench.breakeven_slippage([-0.001] * 252, t, 0.0) == 0.0,
          "已经亏钱时应返回 0")
    check(bench.breakeven_slippage([0.01] * 252, t, 0.0) is None,
          "20bp 以内都吃不掉时应返回 None")


if __name__ == "__main__":
    test_metrics_identity()
    test_metrics_direction()
    test_metrics_short_sample()
    test_cost_grid()
    test_breakeven()
    print("\n%s" % ("全部通过" if not FAILED else "失败 %d 项" % len(FAILED)))
    raise SystemExit(1 if FAILED else 0)
