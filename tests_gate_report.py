# -*- coding: utf-8 -*-
"""P0-5 回归：Gate A 的报告增强 —— 区间、自相关 t、逐窗口明细、边界通过。

为什么值得单锁：
  Gate A 是「能不能往下建」的唯一开关，六项条件一个字不放宽。但它原来只给
  一句「通过」和一个点估计（+0.203%/期），读者没法判断这个数是稳稳为正还是
  刚好越过 0。这里补的是**证据强度**，不是门槛：
    · 95% bootstrap 区间（分布右偏，不用正态近似）
    · Newey-West t（持仓期重叠 → 正自相关 → 朴素 t 被高估）
    · 逐窗口明细（「3/5 为正」要能查到是哪两窗翻的、翻多少）
    · 「边界通过」标志（六项都过但贴线，不能读成「模型很好」）

验收（审计 A2）：压线时显示「边界通过」；能复现 3/5 与 t=1.41；条件数量不变。
"""
import numpy as np

import review

FAILED = []


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


def _win(ne, ir=0.6, n=12, frm="2023-01-01", to="2023-06-30"):
    return {"test_from": frm, "test_to": to,
            "metrics": {"net_excess": ne, "ir": ir, "n": n}}


def _surf(n=5, ne=0.2):
    return [{"key": "v%d" % i, "label": "v%d" % i, "topn": 10, "hold": 10,
             "metrics": {"net_excess": ne}} for i in range(n)]


def _res(ne=0.10, ir=0.55, be=20.0, wins=None, surf=None, oos=320,
         t=1.41, t_nw=1.2, ci=(-0.02, 0.22)):
    return {
        "oos_days": oos,
        "main": {
            "metrics": {"net_excess": ne, "ir": ir, "breakeven_bp": be,
                        "n": 30, "t": t, "t_nw": t_nw,
                        "ci_lo": ci[0], "ci_hi": ci[1],
                        "net_excess_index": 0.05, "ir_index": 0.12,
                        "net_excess_index_tr": 0.02},
            "windows": wins if wins is not None else [
                _win(0.30), _win(0.20), _win(-0.10), _win(0.15), _win(-0.05)],
        },
        # 默认给满邻域：真实跑出来 surface 总是非空（变体 5 组），
        # 给空的话 Gate A 应该判不过，那是另一条用例专门测的。
        "surface": _surf() if surf is None else surf,
    }


def test_bootstrap():
    print("\n[bootstrap 区间：可复现、含均值、样本太少返回空]")
    x = [0.5, -0.2, 0.8, 0.1, -0.3, 0.6, 0.2, -0.1, 0.4, 0.0]
    a = review._bootstrap_ci(x)
    b = review._bootstrap_ci(x)
    check(a == b, "同一份数据两次跑出的区间必须一模一样（种子固定），%s vs %s" % (a, b))
    lo, hi = a
    check(lo < float(np.mean(x)) < hi, "均值落在区间内：%.4f < %.4f < %.4f"
          % (lo, float(np.mean(x)), hi))
    check(review._bootstrap_ci([1.0, 2.0]) == (None, None), "样本 < 3 返回 (None, None)")


def test_nw_t():
    print("\n[Newey-West t：正自相关时变小，白噪声时不系统性缩放]")
    rng = np.random.default_rng(11)
    e = rng.normal(0, 1, 300)
    # 造一个强正自相关的序列（每期 = 上期一半 + 噪声）
    x = np.zeros(300)
    for i in range(1, 300):
        x[i] = 0.8 * x[i - 1] + e[i]
    x = x + 0.15                       # 加上正漂移，避免均值恰好为 0
    naive = float(x.mean() / (x.std(ddof=1) / np.sqrt(len(x))))
    nw = review._nw_t(x)
    check(nw is not None, "能算出 NW-t")
    check(abs(nw) < abs(naive),
          "正自相关时 NW-t(%.2f) 应小于朴素 t(%.2f)" % (nw, naive))

    # 白噪声：NW 不该系统性变小。注意单条样本上 NW 可能比朴素 t 大一点
    # （各阶样本自协方差之和为负时），所以不能断言「一定 ≤」，只能看多组平均。
    ratios = []
    for s in range(40):
        w = np.random.default_rng(1000 + s).normal(0.2, 1.0, 300)
        a = float(w.mean() / (w.std(ddof=1) / np.sqrt(len(w))))
        b = review._nw_t(w)
        if b is not None and a:
            ratios.append(b / a)
    avg = float(np.mean(ratios))
    check(0.85 < avg < 1.15,
          "白噪声下 40 组的 NW/朴素 t 平均 %.3f，接近 1 说明不是无脑缩小" % avg)
    check(review._nw_t([1.0, 2.0]) is None, "样本 < 3 返回 None")


def test_borderline_pass():
    print("\n[压线通过：六项都过但贴线 → 必须标「边界通过」]")
    r = review._gate_a(_res(ne=0.10, ir=0.55, be=12.0), slip_bp=5.0)
    check(r["pass"] is True, "六项都过，pass=True")
    check(r["borderline"] is True, "标为边界通过")
    check(len(r["border_edges"]) >= 2,
          "至少两条贴线证据，实际：%s" % "；".join(r["border_edges"]))
    check("边界通过" in r["verdict"], "结论文字必须写明边界，实际：%s" % r["verdict"])
    check("不是「模型很好」" in r["verdict"], "要把「压线」和「模型很好」区分开")
    check(len(r["checks"]) == 6, "六项条件一个不多一个不少，实际 %d" % len(r["checks"]))
    # 3/5 与 t=1.41 要能复现
    chk = {c["name"]: c for c in r["checks"]}
    check(chk["窗口不翻转"]["value"] == "3/5 个窗口为正",
          "窗口计数复现 3/5，实际 %r" % chk["窗口不翻转"]["value"])
    check(any("t 值 1.41" in w for w in r["warns"]), "t=1.41 要出现在告警里")
    check(any("自相关调整后 t=1.20" in w for w in r["warns"]),
          "NW-t 也要报，并说明朴素 t 高估")
    check(any("bootstrap 区间" in w for w in r["warns"]), "区间跨 0 要明说")


def test_solid_pass():
    print("\n[稳稳通过：不该误标边界]")
    wins = [_win(0.4), _win(0.5), _win(0.3), _win(0.6), _win(0.35)]
    r = review._gate_a(_res(ne=0.45, ir=0.9, be=40.0, wins=wins, oos=400,
                            t=2.8, t_nw=2.4, ci=(0.2, 0.7)), slip_bp=5.0)
    check(r["pass"] is True, "pass=True")
    check(r["borderline"] is False, "不标边界，实际 edges=%s" % r["border_edges"])
    check("边界通过" not in r["verdict"], "结论文字不该出现「边界通过」")


def test_fail_stays_fail():
    print("\n[不通过：边界逻辑不能把它救回来]")
    r = review._gate_a(_res(ne=-0.05, ir=0.2, be=3.0), slip_bp=5.0)
    check(r["pass"] is False, "净超额为负 → 不过")
    check(r["borderline"] is False, "不过就没有「边界通过」")
    check("未过" in r["verdict"], "结论文字说明未过")


def test_surface_missing():
    print("\n[邻域没算出来：不能悄悄少一项条件就说通过]")
    r = review._gate_a(_res(ne=0.45, ir=0.9, be=40.0,
                            wins=[_win(0.4), _win(0.5), _win(0.3),
                                  _win(0.6), _win(0.35)],
                            oos=400, t=2.8, t_nw=2.4, ci=(0.2, 0.7),
                            surf=[]), slip_bp=5.0)
    check(len(r["checks"]) == 6, "条件数仍是 6，实际 %d" % len(r["checks"]))
    chk = {c["name"]: c for c in r["checks"]}
    check(chk["参数邻域不翻转"]["ok"] is False, "邻域缺数据 → 该项判不过")
    check(r["pass"] is False, "整体不能通过")


def test_windows_detail():
    print("\n[逐窗口明细：汇总之外要能查到每一窗]")
    r = review._gate_a(_res(), slip_bp=5.0)
    d = r["windows_detail"]
    check(len(d) == 5, "5 个窗口都在，实际 %d" % len(d))
    check([x["i"] for x in d] == [1, 2, 3, 4, 5], "编号连续")
    neg = [x for x in d if (x["net_excess"] or 0) < 0]
    check(len(neg) == 2, "能定位到翻负的两窗，实际 %d" % len(neg))
    check(all(x["from"] and x["to"] for x in d), "每窗带起止日期")


def _with_cal(res, mc_p, dsr=0.99, t_adj=8.0, t_need=2.58, ir=1.2):
    """给主口径塞进「多重检验校正 + 蒙特卡洛」两段证据。

    取 t_adj=8 是为了让 ir_adj 明显大于 0.5（1.2×(8−2.58)/8 ≈ 0.81），
    这样 DSR 与 IR 两条都过，唯一变量只剩蒙特卡洛的 p —— 否则测不出
    「蒙特卡洛没过」是不是真能把状态从通过压成待验证。
    """
    m = res["main"]["metrics"]
    m["ir"] = ir
    m["multi"] = {"n_trials": 5, "t": 6.0, "t_adj": t_adj, "t_need": t_need,
                  "n": 30, "dsr": {"dsr": dsr}}
    if mc_p is not None:
        m["mc"] = {"M": 400, "periods": 30, "obs": 0.12, "p": mc_p,
                   "q05": -0.30, "q50": 0.01, "q95": 0.31, "beat": 55.0,
                   "n": 20, "pool": 300}
    return res


def test_mc_blocks_caliber():
    print("\n[蒙特卡洛：与多重检验是两个运气来源，任一不过就是待验证]")
    ok = review._gate_a(_with_cal(_res(ne=0.6, ir=1.2, be=60.0), mc_p=0.01),
                        slip_bp=5.0)["caliber"]
    check(ok["pass"] is True and ok["state"] == "通过",
          "DSR 与 IR 都过、蒙特卡洛 p=0.01 → 通过，实际 %s" % ok["state"])
    check(ok.get("mc_p") == 0.01, "caliber 里带 p 值供界面引用")

    bad = review._gate_a(_with_cal(_res(ne=0.6, ir=1.2, be=60.0), mc_p=0.42),
                         slip_bp=5.0)["caliber"]
    check(bad["pass"] is False and bad["state"] == "待验证",
          "同一组数字、只有蒙特卡洛 p=0.42 → 待验证，实际 %s" % bad["state"])
    check("蒙特卡洛" in (bad.get("note") or ""), "note 里写明蒙特卡洛读数，不能只在字段里")
    # 方向不能写反：beat=55 是「模拟比我们差」的比例，p=0.42 才是「运气超过我们」。
    # 曾把 beat 写成「纯运气能超过的比例」，与 p 自相矛盾，页面照样显示。
    note = bad.get("note") or ""
    check("42.0%" in note and "p=0.42" in note, "「运气超过我们」要给 p 那一侧，实际：%s" % note[-80:])
    check("55.0% 的模拟比它差" in note, "beat 要按「比它差」表述，不能写成「超过」")

    old = review._gate_a(_with_cal(_res(ne=0.6, ir=1.2, be=60.0), mc_p=None),
                         slip_bp=5.0)["caliber"]
    check(old["pass"] is True, "旧存档没有 mc 时不惩罚（不能因为缺字段就判不过）")


if __name__ == "__main__":
    test_bootstrap()
    test_nw_t()
    test_borderline_pass()
    test_solid_pass()
    test_fail_stays_fail()
    test_surface_missing()
    test_windows_detail()
    test_mc_blocks_caliber()
    if FAILED:
        print("\n失败 %d 项：%s" % (len(FAILED), "；".join(FAILED)))
        raise SystemExit(1)
    print("\n全部通过")
