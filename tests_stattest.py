# -*- coding: utf-8 -*-
"""P0-1 / P0-3 回归：显著性口径统一 + 多重检验校正。

为什么必须单锁：
  项目原来的两条 t 只在**样本外净超额**上做了自相关调整；而**选模型**用的
  验证集 IC（IC_IR 0.74）和**选因子**用的体检 RankIC 一直是朴素 t —— 那是
  在重叠标签上算的（horizon=10 / step=5，相邻两期重叠 5 天），虚高。
  同时 walk_forward 的 5 组参数里挑最好的一组报告 = 做了 5 次检验，
  单次门槛必须从 t=1.96 抬到 t=2.58。

  这一组测试锁三件事：
    1. 滞后阶数由 horizon/step 推出来，不是随手填的
    2. 试验次数越多，DSR 越低（单调）—— 这是「挑选会抬高 SR」的数学形式
    3. Gate 结论是三态（通过 / 待验证 / 未过），且**未校正不能显示成通过**
"""
import math

import numpy as np

import review
import stattest

FAILED = []


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


def test_lag():
    print("\n[滞后阶数：由标签重叠天数推出]")
    # horizon=10 / step=5：标签跨 10 天、每 5 天采一次 → 相邻两期重叠 1 个采样间隔
    check(stattest.nw_lag(10, 5) == 1, "horizon=10/step=5 → 1 阶（重叠 5 天）")
    # horizon=5 / step=1：日频采样、标签跨 5 天 → 重叠 4 天
    check(stattest.nw_lag(5, 1) == 4, "horizon=5/step=1 → 4 阶（重叠 4 天）")
    check(stattest.nw_lag(1, 1) == 0, "horizon=1/step=1 无重叠 → 0 阶（不做调整）")
    check(stattest.nw_lag(0, 0) == 0, "非法入参不炸，按无重叠处理")
    check(stattest.nw_lag(10, 1) == 9, "horizon=10/step=1 → 9 阶")


def test_norm_ppf():
    print("\n[逆正态：与 CDF 互逆，几个关键分位对得上]")
    for p in (0.025, 0.5, 0.975, 0.995):
        z = stattest.norm_ppf(p)
        back = stattest.norm_cdf(z)
        check(abs(back - p) < 1e-6, "ppf(%.3f)=%.4f，cdf 回代=%.6f" % (p, z, back))
    check(abs(stattest.norm_ppf(0.975) - 1.959964) < 1e-4, "97.5% 分位 = 1.96")


def test_bonferroni():
    print("\n[Bonferroni 门槛：试验越多门槛越高，且单调]")
    t1, t5, t20 = (stattest.bonferroni_t(n) for n in (1, 5, 20))
    check(abs(t1 - 1.96) < 0.01, "单次检验门槛仍是 1.96")
    check(abs(t5 - 2.576) < 0.01, "5 组参数 → 2.58")
    check(abs(t20 - 3.023) < 0.01, "20 组参数 → 3.02")
    check(t1 < t5 < t20, "门槛随试验次数单调上升（%.2f < %.2f < %.2f）" % (t1, t5, t20))
    check(stattest.bonferroni_t(0) == t1, "试验次数为 0 时按 1 次处理，不返回 nan")


def test_dsr_monotone():
    print("\n[DSR：同样的序列，试验次数越多越难通过]")
    rng = np.random.default_rng(7)
    r = rng.normal(0.35, 1.0, 60)          # 每期 SR ≈ 0.35
    d1 = stattest.deflated_sharpe(list(r), 1)
    d5 = stattest.deflated_sharpe(list(r), 5)
    d50 = stattest.deflated_sharpe(list(r), 50)
    check(d1 and d5 and d50, "三次都能算出来")
    check(d1["sr0"] < d5["sr0"] < d50["sr0"],
          "门槛把 SR0 一路抬高：%.3f → %.3f → %.3f"
          % (d1["sr0"], d5["sr0"], d50["sr0"]))
    check(d1["dsr"] > d5["dsr"] > d50["dsr"],
          "DSR 单调下降：%.3f → %.3f → %.3f" % (d1["dsr"], d5["dsr"], d50["dsr"]))
    check(d1["T"] == 60 and d1["n_trials"] == 1, "返回里带 T 与试验次数")
    check(stattest.deflated_sharpe([1.0, 2.0], 5) is None, "样本 < 5 返回 None")
    check(stattest.deflated_sharpe([0.1] * 20, 5) is None, "零波动返回 None 而不是除零崩")


def test_multi_report():
    print("\n[汇总报告：两条 t、门槛、DSR 与判定一致]")
    rng = np.random.default_rng(3)
    weak = rng.normal(0.05, 1.0, 30)       # t 很小，不显著
    rep = stattest.multi_trial_report(list(weak), 5)
    check(rep["n"] == 30 and rep["n_trials"] == 5, "样本数与试验次数带上")
    check(rep["t_need"] == round(stattest.bonferroni_t(5), 2), "门槛与 bonferroni_t 一致")
    check(rep["pass_adj"] is False and rep["pass_bonf"] is False, "弱信号判不显著")
    check(rep["dsr"] is not None and rep["dsr"]["dsr"] < 0.95, "DSR < 0.95")

    strong = rng.normal(1.2, 1.0, 60)
    rep2 = stattest.multi_trial_report(list(strong), 1)
    check(rep2["pass_bonf"] is True, "强信号（t=%.2f）在单次门槛下通过" % rep2["t"])

    # 试验次数增加后，同一条序列的 DSR 必须下降（这是「挑选」的代价）
    # 强信号下 DSR 会饱和到 1.000（四舍五入后相等），所以比较 z 而不是概率
    a = stattest.multi_trial_report(list(strong), 1)["dsr"]["z"]
    b = stattest.multi_trial_report(list(strong), 30)["dsr"]["z"]
    check(a > b, "同一序列，30 次试验的 z(%.2f) 低于 1 次(%.2f)" % (b, a))
    empty = stattest.multi_trial_report([], 5)
    check(empty["t"] is None and empty["dsr"] is None, "空输入不炸，字段留空")


def _res(ne=0.707, ir=0.98, be=40.3, oos=320, t=1.07, t_nw=1.0,
         multi=None, n_trials=5, trial_log=None):
    surf = [{"key": "v%d" % i, "label": "v%d" % i, "topn": 10, "hold": 10,
             "metrics": {"net_excess": 0.2}} for i in range(5)]
    wins = [{"test_from": "2023-01-01", "test_to": "2023-06-30",
             "metrics": {"net_excess": 0.3, "ir": 0.9, "n": 12}}
            for _ in range(5)]
    m = {"net_excess": ne, "ir": ir, "breakeven_bp": be, "n": 30,
         "t": t, "t_nw": t_nw, "ci_lo": 0.1, "ci_hi": 0.9,
         "net_excess_index": 0.3, "ir_index": 0.4,
         "net_excess_index_tr": 0.25}
    if multi is not None:
        m["multi"] = multi
    return {"oos_days": oos, "n_trials": n_trials,
            "trial_log": trial_log or [{"topn": 10 + i, "hold": 10} for i in range(5)],
            "main": {"metrics": m, "windows": wins}, "surface": surf}


def test_gate_three_states():
    print("\n[Gate 三态：口径无硬伤但校正不过 → 「待验证」，不是「通过」]")
    weak = stattest.multi_trial_report(
        list(np.random.default_rng(9).normal(0.1, 1.0, 30)), 5)
    r = review._gate_a(_res(multi=weak), slip_bp=5.0)
    # 六项口径检查与「证据强度」必须分开：口径是好的，只是证据薄
    check(r["pass"] is True, "六项口径检查仍然全过（不被校正拖死）")
    check(r["caliber"]["state"] == "待验证", "状态标成「待验证」")
    check(r["verdict"].startswith("Gate A 待验证"), "结论词换成「待验证」：%s"
          % r["verdict"][:40])
    check("多重检验" in " ".join(r["warns"]), "告警里点名多重检验")
    check("未通过多重检验校正" in r["verdict"], "结论自己说出来，不只藏在告警里")
    check(r["caliber"]["ir_adj"] is not None and r["caliber"]["ir_adj"] < r["caliber"]["ir"],
          "校正后 IR(%s) 低于主口径 IR(%s)"
          % (r["caliber"]["ir_adj"], r["caliber"]["ir"]))

    print("\n[Gate 三态：校正后仍显著 → 维持「通过」]")
    strong = stattest.multi_trial_report(
        list(np.random.default_rng(21).normal(1.5, 1.0, 60)), 5)
    r2 = review._gate_a(_res(ir=2.4, t=4.6, t_nw=4.2, multi=strong), slip_bp=5.0)
    check(r2["caliber"]["state"] == "通过", "状态「通过」")
    check(r2["verdict"].startswith("Gate A "), "结论以 Gate A 开头")
    check("待验证" not in r2["verdict"], "显著时不出现「待验证」")

    print("\n[旧存档没有 multi：如实说「未校正」，不假装做过]")
    r3 = review._gate_a(_res(), slip_bp=5.0)
    check(r3["caliber"]["state"] == "未校正", "状态「未校正」")
    check(r3["caliber"]["pass"] is None, "pass 为 None 而不是 True/False")
    check("未校正" in r3["caliber"]["note"], "note 说明要重跑")
    check(r3["pass"] is True and "待验证" not in r3["verdict"],
          "没有 multi 时不改变原结论（向后兼容旧存档）")


def test_metrics_carries_multi():
    print("\n[_wf_metrics：试验次数进指标，且不改变绩效读数]")
    periods = [{"net_excess": 0.5 + 0.3 * math.sin(i), "gross_excess": 0.7,
                "net": 1.0, "ew": 0.5, "top": 1.5, "bench": 0.3,
                "bench_tr": 0.25} for i in range(30)]
    a = review._wf_metrics(periods, 10, n_trials=1)
    b = review._wf_metrics(periods, 10, n_trials=5)
    check(a["net_excess"] == b["net_excess"] and a["ir"] == b["ir"],
          "试验次数不改任何绩效读数（净超额 %s / IR %s）" % (a["net_excess"], a["ir"]))
    check(a["multi"]["t_need"] < b["multi"]["t_need"],
          "但门槛从 %.2f 抬到 %.2f" % (a["multi"]["t_need"], b["multi"]["t_need"]))
    check(b["multi"]["n_trials"] == 5, "试验次数写进表达式")
    tiny = review._wf_metrics(periods[:2], 10, n_trials=5)
    check(tiny["multi"] is None, "样本不足时 multi 为 None，不硬算")


def main():
    test_lag()
    test_norm_ppf()
    test_bonferroni()
    test_dsr_monotone()
    test_multi_report()
    test_gate_three_states()
    test_metrics_carries_multi()
    print()
    if FAILED:
        print("失败 %d 项：" % len(FAILED))
        for x in FAILED:
            print("  -", x)
        raise SystemExit(1)
    print("全部通过")


if __name__ == "__main__":
    main()
