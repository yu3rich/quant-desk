# -*- coding: utf-8 -*-
"""第 0 层验收的纯计算回归：PIT 过滤、样本外指标口径、Gate A 六项判定、实验失效判据。

这些都是「结论对不对」的守门员，一旦被改错，Gate A 会变成假绿灯 —— 比没有更危险。
"""
import pandas as pd

import recorder
import review
import screener

FAILED = []


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


def _patch(obj, name, value):
    """临时替换属性，返回 restore()。"""
    old = getattr(obj, name)

    def restore():
        setattr(obj, name, old)
    setattr(obj, name, value)
    return restore


# ---------------------------------------------------------------- PIT 过滤

def test_pit_filter():
    print("\n[PIT：上市前 / 退市后必须剔除，查不到区间的一律放行]")
    import listing
    ds = pd.DataFrame({
        "code": ["sh.600001", "sh.600001", "sh.600002", "sh.600002", "bj.430047"],
        "date": ["2019-03-01", "2021-06-01", "2018-01-05", "2020-01-05", "2020-01-05"],
        "close": [1.0, 2.0, 3.0, 4.0, 5.0],
    })
    restore = _patch(listing, "windows", lambda codes: {
        "sh.600001": ("2020-01-01", ""),        # 2020 年才上市
        "sh.600002": ("", "2019-06-30"),        # 2019 年中退市
    })
    try:
        out = screener.pit_filter(ds)
    finally:
        restore()
    keep = list(zip(out["code"], out["date"]))
    check(("sh.600001", "2019-03-01") not in keep, "上市前的行被剔除")
    check(("sh.600001", "2021-06-01") in keep, "上市后的行保留")
    check(("sh.600002", "2020-01-05") not in keep, "退市后的行被剔除")
    check(("sh.600002", "2018-01-05") in keep, "退市前的行保留")
    check(("bj.430047", "2020-01-05") in keep, "名单里没有的代码放行（不误杀北交所）")
    check(len(out) == 3, "共保留 3 行（实际 %d）" % len(out))


def test_pit_filter_empty():
    print("\n[PIT：空表与异常不炸]")
    check(screener.pit_filter(pd.DataFrame()).empty, "空 DataFrame 原样返回")
    restore = _patch(__import__("listing"), "windows",
                     lambda codes: (_ for _ in ()).throw(RuntimeError("boom")))
    try:
        out = screener.pit_filter(pd.DataFrame({"code": ["sh.600000"],
                                                "date": ["2020-01-05"]}))
        check(len(out) == 1, "listing 抛异常时整体放行（不静默丢样本）")
    finally:
        restore()


# ------------------------------------------------------------ 指标口径

def _periods(net_ex, hold=10, bench=None, spread=None):
    """构造 periods：net = ew + net_ex，top 可单独拉开。"""
    out = []
    for i, e in enumerate(net_ex):
        sp = (spread[i] if spread else 2.0)
        out.append({"net": e, "ew": 0.0, "top": sp,
                    "net_excess": e, "gross_excess": e + 0.1,
                    "bench": (bench[i] if bench else None)})
    return out


def test_wf_metrics_zero():
    print("\n[指标：净超额恒为 0 → IR/胜率有定义、盈亏平衡滑点为负]")
    m = review._wf_metrics(_periods([0.0] * 20), 10)
    check(m["n"] == 20, "样本数 20（实际 %s）" % m["n"])
    check(abs(m["net_excess"]) < 1e-9, "净超额 0")
    check(m["ir"] is None, "无波动时 IR 为 None 而不是 0/极大值（实际 %s）" % m["ir"])
    check(m["win_rate"] == 0.0, "全部不 >0 → 胜率 0（实际 %s）" % m["win_rate"])
    # 毛超额 0.1% 恰好等于固定成本 0.1% → 剩余为 0，盈亏平衡滑点是 0 而不是负
    check(abs(m["breakeven_bp"]) < 0.05,
          "毛超额刚好覆盖固定成本 → 盈亏平衡滑点 0（实际 %s）" % m["breakeven_bp"])


def test_wf_metrics_direction():
    print("\n[指标：每期净超额 +0.5% 且稳定 → IR 很大、t 很大]")
    m = review._wf_metrics(_periods([0.5, 0.45, 0.55, 0.5, 0.5] * 4), 10)
    check(m["net_excess"] > 0, "净超额为正（%s）" % m["net_excess"])
    check(m["ir"] is not None and m["ir"] > 10, "稳定正超额 → IR 很大（%s）" % m["ir"])
    check(m["t"] is not None and m["t"] > 10, "t 值很大（%s）" % m["t"])
    check(m["win_rate"] == 100.0, "胜率 100（%s）" % m["win_rate"])


def test_wf_metrics_ir_scales_with_hold():
    """同样的每期超额，hold 越长期数越少 —— IR 的 √(250/hold) 年化必须跟着变。"""
    print("\n[指标：IR 年化随 hold 变化，不能把「一期」当「一天」]")
    ps = _periods([0.5, -0.1, 0.3, 0.2, 0.4] * 4)
    ir10 = review._wf_metrics(ps, 10)["ir"]
    ir20 = review._wf_metrics(ps, 20)["ir"]
    check(ir10 is not None and ir20 is not None, "两档都算得出来")
    check(abs(ir20 / ir10 - 0.5 ** 0.5) < 0.02,
          "hold 20 的 IR 应≈ hold 10 的 1/√2（%.2f vs %.2f）" % (ir20, ir10))
    check(review._wf_metrics(ps, 10)["t"] == review._wf_metrics(ps, 20)["t"],
          "t 值与 hold 无关（只取决于 n 与分布）")


def test_wf_metrics_short():
    print("\n[指标：少于 3 期不下结论]")
    m = review._wf_metrics(_periods([1.0, 2.0]), 10)
    check(m["n"] == 2 and m["net_excess"] is None, "2 期返回空指标")
    check(m["ir"] is None and m["breakeven_bp"] is None, "IR / 盈亏平衡也应为 None")


def test_wf_metrics_index():
    print("\n[指标：相对指数的净超额单独算，不能被同池超额掩盖]")
    # 同池等权 −2%/期、组合 −1.5%/期（相对同池 +0.5%）、指数 −0.5%/期
    # → 相对指数 = −1.5 − (−0.5) = −1.0%，与相对同池的正负号相反
    ps = [{"net": -1.5, "ew": -2.0, "top": 1.0, "net_excess": 0.5,
           "gross_excess": 0.6, "bench": -0.5} for _ in range(10)]
    m = review._wf_metrics(ps, 10)
    check(abs(m["net_excess"] - 0.5) < 1e-9, "相对同池应为 +0.5%%（实际 %s）" % m["net_excess"])
    check(abs(m["net_excess_index"] + 1.0) < 0.01,
          "相对指数应为 −1%%（实际 %s）" % m["net_excess_index"])
    check(m["n_index"] == 10, "有 bench 的期数计入 n_index（%s）" % m["n_index"])


def test_wf_metrics_tr():
    """基准双口径：价格指数 vs 全收益。

    组合收益来自后复权价（含分红再投资），价格指数不含分红。两者相减得到的
    「净超额」把股息算成了选股能力，量级 2~3pp/年。这里锁住三件事：
      1. 两个口径必须各算各的，不能拿价格指数顶替全收益；
      2. 全收益口径下净超额必须更小（股息不会让组合更差）；
      3. 拿不到全收益数据时，相关字段是 None/0，而不是偷偷退回价格指数。
    """
    print("\n[指标：全收益口径必须与价格指数并列，缺数据就缺席而不是顶替]")
    ps = [{"net": -1.5, "ew": -2.0, "top": 1.0, "net_excess": 0.5,
           "gross_excess": 0.6, "bench": -0.5, "bench_tr": -0.3} for _ in range(10)]
    m = review._wf_metrics(ps, 10)
    check(abs(m["net_excess_index"] + 1.0) < 0.01,
          "价格指数口径 −1%%（实际 %s）" % m["net_excess_index"])
    check(abs(m["net_excess_index_tr"] + 1.2) < 0.01,
          "全收益口径应为 −1.2%%（实际 %s）" % m["net_excess_index_tr"])
    check(m["net_excess_index_tr"] < m["net_excess_index"],
          "全收益口径的净超额必须更小（股息不该算成能力）")
    check(m["n_index_tr"] == 10, "全收益期数计入 n_index_tr（%s）" % m["n_index_tr"])
    check(m["bench_tr_ann"] is not None and m["bench_tr_ann"] > m["bench_ann"],
          "全收益基准年化应高于价格指数（%s vs %s）"
          % (m["bench_tr_ann"], m["bench_ann"]))
    check(m["breakeven_bp_index_tr"] is not None
          and m["breakeven_bp_index_tr"] < m["breakeven_bp_index"],
          "全收益口径下盈亏平衡滑点应更小（%s vs %s）"
          % (m["breakeven_bp_index_tr"], m["breakeven_bp_index"]))
    # 缺数据：整块缺席，绝不退回价格指数
    ps2 = [{k: v for k, v in p.items() if k != "bench_tr"} for p in ps]
    m2 = review._wf_metrics(ps2, 10)
    check(m2["net_excess_index_tr"] is None and m2["ir_index_tr"] is None
          and m2["n_index_tr"] == 0 and m2["breakeven_bp_index_tr"] is None,
          "没有全收益序列时相关字段一律为空，不拿价格指数顶替")
    check(m2["net_excess_index"] == m["net_excess_index"],
          "价格指数口径不受全收益缺失影响")


def test_tr_code_map():
    print("\n[全收益代码映射：价格指数 → 全收益，没有映射就返回空串]")
    import bench
    check(bench.tr_code_of("sh.000300") == "csi.H00300", "沪深300 → H00300")
    check(bench.tr_code_of("sh.000905") == "csi.H00905", "中证500 → H00905")
    check(bench.tr_code_of("sh.000852") == "csi.H00852", "中证1000 → H00852")
    check(bench.tr_code_of("sh.000016") == "", "没有映射的指数返回空串（不能瞎猜）")
    check(bench.tr_daily_returns("sh.000016") == {},
          "无映射时返回空 dict，调用方据此整块跳过")


def test_gate_caliber_warn():
    """口径差异必须变成告警，否则「相对沪深300 +X%」会被当 alpha 引用。"""
    print("\n[Gate A：基准口径差异要明说，翻转结论时更要明说]")
    r = _res(ne_idx=0.113)
    r["main"]["metrics"]["net_excess_index_tr"] = 0.02
    g = _gate(r, 5.0)
    joined = " ".join(g["warns"])
    check("口径差异" in joined, "两个口径差 0.09pp 时给出「口径差异」告警")
    # 价格指数正、全收益负 → 必须明说翻转
    r2 = _res(ne_idx=0.05)
    r2["main"]["metrics"]["net_excess_index_tr"] = -0.06
    g2 = _gate(r2, 5.0)
    check("口径翻转" in " ".join(g2["warns"]), "换口径后由正转负 → 明确写「口径翻转」")
    # 缺全收益 → 提示当前是偏乐观的价格指数口径
    r3 = _res(ne_idx=0.113)
    g3 = _gate(r3, 5.0)
    check("全收益基准未同步" in " ".join(g3["warns"]),
          "缺全收益数据时提示偏乐观，而不是当作同口径")


# ------------------------------------------------------------ Gate A

def _res(net_ex=0.66, ir=1.28, t=1.41, wins=(0.6, 0.9, 1.2, -0.3, 0.8),
         be=38.0, oos=300, surf=(0.66, 1.12, 0.647, 0.332, 0.636), ne_idx=0.113):
    return {
        "oos_days": oos,
        "main": {"metrics": {"net_excess": net_ex, "ir": ir, "t": t,
                             "breakeven_bp": be, "n": 30,
                             "net_excess_index": ne_idx, "ir_index": 0.14},
                 "windows": [{"metrics": {"net_excess": w}} for w in wins]},
        "surface": [{"metrics": {"net_excess": s}} for s in surf],
    }


def _gate(res, slip=5.0):
    return review._gate_a(res, slip)


def test_gate_pass():
    print("\n[Gate A：六项全过 → pass，且 t<2 时给告警]")
    g = _gate(_res())
    check(g["pass"], "应通过（未过项：%s）" %
          [c["name"] for c in g["checks"] if not c["ok"]])
    check(len(g["checks"]) == 6, "固定 6 项检查（实际 %d）" % len(g["checks"]))
    check(any("t 值" in w for w in g["warns"]), "t=1.41 < 2 应告警")
    check(not any("相对沪深300" in w for w in g["warns"]),
          "相对指数为正时不告警")


def test_gate_index_warn():
    print("\n[Gate A：相对指数 ≤0 必须告警（防止把「同池 alpha」当成「值得替代指数」）]")
    g = _gate(_res(ne_idx=-0.5))
    check(g["pass"], "相对指数为负不否决 Gate A（它考的是选股能力）")
    check(any("相对沪深300" in w for w in g["warns"]), "必须出现相对指数告警")


def test_gate_fail_each():
    print("\n[Gate A：任一项不过就必须整体不过]")
    cases = [
        ("样本外太短", _res(oos=120), "样本外长度"),
        ("净超额为负", _res(net_ex=-0.1), "扣成本净超额"),
        ("IR 不够", _res(ir=0.3), "信息比率 IR"),
        ("窗口翻转", _res(wins=(1.0, -0.5, -0.8, -1.0, 0.2)), "窗口不翻转"),
        ("滑点不够", _res(be=6.0), "盈亏平衡滑点"),
        ("参数邻域翻转", _res(surf=(0.6, 0.5, -0.2, -0.4, -0.6)), "参数邻域不翻转"),
    ]
    for name, res, expect in cases:
        g = _gate(res)
        bad = [c["name"] for c in g["checks"] if not c["ok"]]
        check(not g["pass"], "%s → 整体不过" % name)
        check(expect in bad, "%s → 命中「%s」（实际未过：%s）" % (name, expect, bad))


def test_gate_boundary():
    print("\n[Gate A：边界值按「>」还是「≥」逐条对齐]")
    # 净超额必须严格 >0，等于 0 不算过
    check(not _gate(_res(net_ex=0.0))["pass"], "净超额 =0 不过（要求 > 0）")
    # IR 门槛是 ≥0.5，正好 0.5 应过
    g = _gate(_res(ir=0.5, t=2.5))
    check(g["pass"], "IR =0.5 应通过（实际未过：%s）" %
          [c["name"] for c in g["checks"] if not c["ok"]])
    # 窗口比例 60%：3/5 = 0.6 应过，2/5 不过
    check(_gate(_res(wins=(1, 1, 1, -1, -1)))["pass"], "3/5 为正 → 过")
    check(not _gate(_res(wins=(1, 1, -1, -1, -1)))["pass"], "2/5 为正 → 不过")
    # 盈亏平衡滑点要求 ≥ 2× 假设滑点：slip=5 时 10bp 恰好过
    check(_gate(_res(be=10.0), slip=5.0)["pass"], "be=10、slip=5 → 恰好过")
    check(not _gate(_res(be=9.9), slip=5.0)["pass"], "be=9.9、slip=5 → 不过")
    # 参数邻域 75%：4/5=0.8 过，3/5=0.6 不过
    check(_gate(_res(surf=(1, 1, 1, 1, -1)))["pass"], "4/5 参数为正 → 过")
    check(not _gate(_res(surf=(1, 1, 1, -1, -1)))["pass"], "3/5 参数为正 → 不过")


def test_gate_no_surface():
    print("\n[Gate A：参数曲面没算出来时必须判不过，不能少一项就宣布通过]")
    # 这条口径 2026-12-09 反转过。原来的写法是「缺项不等于否决」：曲面没算出来
    # 就把这一项从列表里摘掉，Gate 用剩下 5 项判。问题是摘掉之后 Gate A 会宣布
    # 「通过」，而缺的正好是唯一一项防「只有这一组参数好看」的检查 —— 条件数少
    # 一项没人会去数，结论却看着完全正常。现在缺项一律判不过，并在值里写明原因。
    g = _gate(_res(surf=()))
    check(len(g["checks"]) == 6, "缺曲面时仍是 6 项检查（实际 %d）" % len(g["checks"]))
    chk = {c["name"]: c for c in g["checks"]}
    check("参数邻域不翻转" in chk, "该项要在列表里，而不是被摘掉")
    check(chk["参数邻域不翻转"]["ok"] is False, "缺数据 → 该项判不过")
    check("未计算" in str(chk["参数邻域不翻转"]["value"]),
          "值要写明未计算，不能显示成 0/0 这种像算过的样子")
    check(not g["pass"], "整体不能通过")
    check(g["verdict"].startswith("Gate A 未过"), "结论文案为未过")


def test_gate_empty():
    print("\n[Gate A：空结果必须判不过，不能因为「没数据」而通过]")
    g = review._gate_a({}, 5.0)
    check(not g["pass"], "空 dict → 不过")
    check(g["verdict"].startswith("Gate A 未过"), "结论文案为未过")


# ------------------------------------------------------- 实验失效判定

def test_recorder_stale():
    print("\n[实验记录：只有数据/因子版本变化才判失效，改代码只提示]")
    r1 = _patch(recorder, "data_hash", lambda force=False: "aaaa1111")
    r2 = _patch(recorder, "snapshot", lambda: {"feature_version": 3,
                                               "git_sha": "abc", "data_hash": "aaaa1111"})
    r3 = _patch(recorder, "git_sha", lambda: "abc")
    try:
        exp = {"data_hash": "aaaa1111", "feature_version": 3, "git_sha": "abc"}
        s = recorder.stale(exp)
        check(s["stale"] is False, "完全一致 → 未失效（%s）" % s["reasons"])
        check(s["same_code"] is True, "代码一致")

        s = recorder.stale(dict(exp, data_hash="bbbb2222"))
        check(s["stale"] is True, "数据变了 → 失效")
        check(any("行情数据" in x for x in s["reasons"]), "原因写明行情更新")

        s = recorder.stale(dict(exp, feature_version=2))
        check(s["stale"] is True, "因子版本变了 → 失效")
        check(any("因子版本" in x for x in s["reasons"]), "原因写明因子版本")

        s = recorder.stale(dict(exp, git_sha="zzz"))
        check(s["stale"] is False, "只改代码 → 不判失效（否则每次改 CSS 全红）")
        check(s["same_code"] is False, "但 same_code=False 作为提示")

        s = recorder.stale(None)
        check(s["stale"] is True, "记录不存在 → 失效")
    finally:
        r1(); r2(); r3()


def test_recorder_hash_stable():
    print("\n[实验记录：data_hash 同一天重复调用必须一致（否则每条记录都会秒失效）]")
    a = recorder.data_hash()
    b = recorder.data_hash()
    check(a == b, "两次调用一致（%s vs %s）" % (a, b))
    check(len(a) == 12, "12 位短哈希（实际 %d）" % len(a))


def main():
    test_pit_filter()
    test_pit_filter_empty()
    test_wf_metrics_zero()
    test_wf_metrics_direction()
    test_wf_metrics_ir_scales_with_hold()
    test_wf_metrics_short()
    test_wf_metrics_index()
    test_wf_metrics_tr()
    test_tr_code_map()
    test_gate_pass()
    test_gate_index_warn()
    test_gate_fail_each()
    test_gate_boundary()
    test_gate_no_surface()
    test_gate_empty()
    test_gate_caliber_warn()
    test_recorder_stale()
    test_recorder_hash_stable()
    print("\n" + ("=" * 60))
    if FAILED:
        print("FAILED %d 项：" % len(FAILED))
        for m in FAILED:
            print("  - " + m)
        raise SystemExit(1)
    print("全部通过")


if __name__ == "__main__":
    main()
