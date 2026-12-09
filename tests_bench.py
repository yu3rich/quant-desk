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


def test_cost_grid_actual():
    print("\n[成本表：把实际换手放进网格，不用读者插值]")
    # 实际日均换手 12%、假设滑点 5bp、10 日持有
    g = bench.cost_grid(0.20, 10, slip_bps=(0, 5, 10), turnovers=(0.3, 0.6, 1.0),
                        actual_turnover=0.12, actual_slip=5)
    ks = [r["turnover"] for r in g]
    check(0.12 in ks, "实际换手 12%% 成为独立一行：%s" % ks)
    check(ks == sorted(ks), "行按换手升序排列：%s" % ks)
    act = [r for r in g if r["actual"]]
    check(len(act) == 1, "只有一行被标为 actual：%d" % len(act))
    check(abs(act[0]["turnover"] - 0.12) < 1e-9, "标的是 12%% 那行")
    marked = [c["slip_bp"] for c in act[0]["cells"] if c["actual"]]
    check(marked == [5], "只有 5bp 那一格标 actual（实际 %s）" % marked)
    check(not any(c["actual"] for r in g for c in r["cells"] if not r["actual"]),
          "假设档位上不带 actual 标记")

    # 数值自证：10 日持有 → 年 25.2 次 × 12% × (0.1% 固定 + 2×5bp) ≈ 0.6 个百分点/年
    c = next(x for x in act[0]["cells"] if x["slip_bp"] == 5)
    check(abs(c["cost"] - 0.6) < 0.02, "12%% 换手 5bp 的年成本 ≈0.60pp（实际 %s）" % c["cost"])
    # 与实际日均换手 100% 那行对比，差 8 倍 —— 这正是原来会看错的地方
    row100 = next(r for r in g if abs(r["turnover"] - 1.0) < 1e-9)
    c100 = next(x for x in row100["cells"] if x["slip_bp"] == 5)
    check(c100["cost"] > 8 * c["cost"],
          "100%% 换手那行的成本是 12%% 的 8 倍以上（%s vs %s）" % (c100["cost"], c["cost"]))

    # 与实际档位几乎重合时，丢掉的是**假设档位**：标签和数字必须一致，
    # 不能让「30%」这一行装 31% 的成本
    g2 = bench.cost_grid(0.2, 10, slip_bps=(5,), turnovers=(0.3, 0.6, 1.0),
                         actual_turnover=0.31, actual_slip=5)
    check(len(g2) == 3, "实际 31%% ≈ 30%% 档位 → 删掉 30%%、保留 31%%，仍 3 行：%d" % len(g2))
    check(all(abs(r["turnover"] - 0.3) > 1e-9 for r in g2), "30%% 那行被丢掉")
    a2 = [r for r in g2 if r["actual"]]
    check(len(a2) == 1 and abs(a2[0]["turnover"] - 0.31) < 1e-9,
          "标 actual 的是 31%% 那行本身：%s" % [r["turnover"] for r in g2])

    # 不给实际值时行为与旧版一致（老调用方不受影响）
    g3 = bench.cost_grid(0.2, 10, slip_bps=(0, 5), turnovers=(1.0,))
    check(len(g3) == 1 and not g3[0]["actual"] and not g3[0]["cells"][0]["actual"],
          "不传实际值时全部不标 actual")


if __name__ == "__main__":
    test_metrics_identity()
    test_metrics_direction()
    test_metrics_short_sample()
    test_cost_grid()
    test_cost_grid_actual()
    test_breakeven()
    print("\n%s" % ("全部通过" if not FAILED else "失败 %d 项" % len(FAILED)))
    raise SystemExit(1 if FAILED else 0)
