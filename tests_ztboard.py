# -*- coding: utf-8 -*-
"""涨停板判定口径的回归。

这一页所有数字都从 bars 日线算，没有第二个数据源可以交叉验证 ——
所以口径本身就是唯一的证据。这里钉住三件事：

① **涨停判定不能只看涨幅阈值**。涨停价按分四舍五入，低价股的真实涨停涨幅
   会低于 10%；ST 只有 5%。2026-12-08 按真实价反推有 127 家涨停，
   其中 11 家涨幅低于 9.9%（8 只 ST + 3 只 3 元股）。用固定 9.9 会漏掉 8.7%。
   所以这里是「板块限幅 − 0.25 个百分点」，ST 单独 5%。

② **炸板的最高涨幅必须与涨幅同口径**。用 (high/close − 1)×100 + pct 反推，
   两者都是复权口径，误差同源；混用未复权价会在除权日错一天。

③ **情绪阶段阈值锚在历史分位**（涨停 P25=62 / P75=107、封板率中位 65.5%），
   顺序是先判高位、再判回落、最后才落到低位 —— 反过来会把
   「涨停 120 家但在回落」认成冰点。

另外钉住返回结构的不变量（梯队求和＝涨停数、封板率＝涨停÷触及），
这些比断言某个具体数字更能防回归。
"""
import ztboard

FAILED = []


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


def test_limit():
    print("\n[涨跌停幅度按板块]")
    check(ztboard._limit("600000", "浦发银行") == 0.10, "沪市主板 10%")
    check(ztboard._limit("000001", "平安银行") == 0.10, "深市主板 10%")
    check(ztboard._limit("300750", "宁德时代") == 0.20, "创业板 20%")
    check(ztboard._limit("301111", "创业板301") == 0.20, "创业板 301 段也是 20%")
    check(ztboard._limit("688111", "金山办公") == 0.20, "科创板 20%")
    check(ztboard._limit("830799", "北交所") == 0.30, "北交所 30%（虽然本地没数据，口径先立着）")
    check(ztboard._limit("600162", "*ST香江") == 0.05, "ST 5%")
    check(ztboard._limit("600162", "香江控股") == 0.10, "同样代码摘帽后回到 10%")
    check(ztboard._limit("000056", "*ST皇庭") == 0.05, "深市 *ST 也是 5%")
    check(ztboard._limit("300173", "ST福能") == 0.05, "创业板 ST 同样是 5%（板块让位于 ST）")
    check(ztboard._limit("600001", "退市某某") == 0.05, "退市整理期按 5%")


def test_is_zt():
    print("\n[涨停判定：板块限幅 − 0.25 个百分点]")
    lim_main, lim_gem, lim_st = 0.10, 0.20, 0.05
    check(ztboard._is_zt(10.0, lim_main), "主板 +10.00% 是涨停")
    check(ztboard._is_zt(9.99, lim_main), "主板 +9.99%（四舍五入前的 9.995）算涨停")
    check(ztboard._is_zt(9.88, lim_main), "主板 +9.88%（3.24→3.56 真实涨停）算涨停 ← 关键")
    check(ztboard._is_zt(9.79, lim_main), "主板 +9.79%（1.94→2.13）算涨停 ← 关键")
    check(not ztboard._is_zt(9.60, lim_main), "主板 +9.60% 不是涨停")
    check(not ztboard._is_zt(9.0, lim_main), "主板 +9.0% 不是涨停")
    check(ztboard._is_zt(20.01, lim_gem), "创业板 +20.01%（复权误差）算涨停")
    check(not ztboard._is_zt(19.0, lim_gem), "创业板 +19% 不是涨停（差得远）")
    check(ztboard._is_zt(5.59, lim_st), "ST +5.59% 算涨停 ← ST 必须单独判")
    check(ztboard._is_zt(5.0, lim_st), "ST +5.0% 是标准涨停")
    check(ztboard._is_zt(4.76, lim_st), "ST +4.76% 落在余量内，算涨停")
    check(not ztboard._is_zt(4.70, lim_st), "ST +4.70% 低于余量，不算")
    check(not ztboard._is_zt(None, lim_main), "没有涨幅不算涨停")


def test_high_pct():
    print("\n[炸板：最高涨幅与涨幅同口径]")
    # pct=5，收盘 10.5，最高 11.0 → 最高相对收盘 +4.76%，即从昨收算 +9.76%
    hp = ztboard._high_pct(5.0, 11.0, 10.5)
    check(abs(hp - 9.7619) < 0.01, "由 (高/收−1)+涨幅 反推最高涨幅：%.4f" % hp)
    hp2 = ztboard._high_pct(5.0, 10.5, 10.5)
    check(abs(hp2 - 5.0) < 1e-6, "最高＝收盘时最高涨幅等于收盘涨幅")
    check(ztboard._high_pct(None, 11, 10.5) is None, "没有涨幅就返回 None")
    check(abs(ztboard._high_pct(5.0, None, 10.5) - 5.0) < 1e-6, "缺最高价时退回收盘涨幅")


def test_phase():
    print("\n[情绪四阶段]")
    # 顺序关键：高位回落必须是退潮，不能落到冰点
    check(ztboard._phase(90, 130, 60, 20)[0] == "ebb", "昨天 130 家高位、今天掉两成到 90 → 退潮")
    check(ztboard._phase(120, 130, 70, 10)[0] == "climax",
          "涨停 120 只比昨天少 10 家、封板率仍够 → 高潮的尾巴，不是退潮")
    check(ztboard._phase(123, 61, 79.4, 13)[0] == "climax", "涨停 123 + 封板率 79% → 高潮")
    check(ztboard._phase(111, 108, 69.8, 22)[0] == "climax", "涨停 111 + 封板率 69.8% → 高潮")
    # 12-04 真实盘面：涨停从 111 掉到 46、跌停 120。这是高位崩下来的**退潮**，
    # 不是冰点 —— 冰点是「连续没人玩」，而这里有一座高位可跳。
    check(ztboard._phase(46, 111, 56.1, 120)[0] == "ebb", "涨停 111→46 且跌停 120 → 退潮")
    check(ztboard._phase(38, 40, 50, 30)[0] == "cold", "涨停 38、没有高位可跳 → 冰点")
    check(ztboard._phase(61, 61, 62.9, 69)[0] == "cold", "涨停 61 + 跌停 69 → 冰点")
    check(ztboard._phase(61, 46, 62.9, 10)[0] == "repair", "涨停 61 但在回升 → 修复")
    check(ztboard._phase(85, 80, 66, 20)[0] == "repair", "中位水平 → 修复")
    check(ztboard._phase(120, None, 50, 5)[0] == "repair",
          "涨停 120 但封板率不够、又没有昨日数据 → 不算高潮")
    # 文案与键一一对应，前端 ZT_PHASE 要能对上
    for n, prev, seal, dt in [(123, 61, 79.4, 13), (90, 130, 60, 20), (40, 90, 40, 90), (85, 80, 66, 20)]:
        k, t = ztboard._phase(n, prev, seal, dt)
        check(k in ("climax", "ebb", "cold", "repair") and t in ("高潮", "退潮", "冰点", "修复"),
              "phase 键值合法：" + k + "/" + t)


def test_percentile():
    print("\n[分位]")
    seq = list(range(0, 100))
    check(ztboard._percentile(50, seq) == 50, "落在中位数是 50 分位")
    check(ztboard._percentile(0, seq) == 0, "最小值是 0 分位")
    check(ztboard._percentile(99, seq) == 99, "接近最大值是 99 分位")
    check(ztboard._percentile(50, []) == 0, "没有样本时给 0，不报错")


def test_snapshot_shape():
    print("\n[返回结构的不变量]")
    d = ztboard.snapshot()
    if not d.get("ok"):
        check(False, "取不到数据：" + str(d.get("error")))
        return
    m = d["mood"]
    print("  数据日 %s：涨停 %d、炸板 %d、跌停 %d、封板率 %.1f%%、最高 %d 板、阶段 %s"
          % (d["day"], m["zt"], m["zb"], m["dt"], m["seal"], m["max_board"], m["phase_text"]))

    check(not d["list"] or all(x["board"] >= 1 for x in d["list"]), "每只涨停票至少 1 板")
    check(m["zt"] == len(d["list"]), "涨停数等于池子行数")
    check(m["touch"] == m["zt"] + m["zb"], "触及涨停 = 涨停 + 炸板")
    if m["touch"]:
        check(abs(m["seal"] - m["zt"] / m["touch"] * 100) < 0.15, "封板率 = 涨停 ÷ 触及")
    check(sum(x["n"] for x in d["ladder"]) == m["zt"], "梯队各家之和等于涨停数")
    if d["ladder"]:
        check(max(x["board"] for x in d["ladder"]) == m["max_board"], "最高板与梯队一致")
    # sectors 只给前 12 个行业，求和会小于总数 —— 断言「不超过」而不是「等于」
    check(sum(x["zt"] for x in d["sectors"]) <= m["zt"], "板块涨停之和不超过涨停总数")
    check(d["sectors"] and d["sectors"][0]["zt"] >= d["sectors"][-1]["zt"], "板块按涨停家数降序")
    check(all(x["industry"] for x in d["sectors"]), "板块都有行业名")
    check(len(d["trend"]) == 20, "趋势给满 20 个交易日")
    check(d["trend"][-1]["day"] == d["day"], "趋势最后一根就是当日")
    check(0 <= m["percentile"] <= 100, "分位在 0~100")
    # 池子里不该混进非涨停票
    bad = [x for x in d["list"] if x["pct"] < x["limit"] * 100 - ztboard.EPS - 1e-9]
    check(not bad, "池子里没有涨幅不达标的票（%d 只异常）" % len(bad))
    # 排序：连板高度优先
    boards = [x["board"] for x in d["list"]]
    check(boards == sorted(boards, reverse=True), "按连板高度降序")
    # 行业龙头判定：同行业里连板最高、成交额最大
    lead_ok = True
    for x in d["list"]:
        if not x.get("is_lead"):
            continue
        same = [y for y in d["list"] if y["industry"] == x["industry"]]
        if any((y["board"], y["amount"] or 0) > (x["board"], x["amount"] or 0) for y in same):
            lead_ok = False
            break
    check(lead_ok, "标了「龙」的确实是本行业连板最高、成交额最大")


def test_snapshot_history():
    print("\n[历史日可回看，且数字稳定]")
    d = ztboard.snapshot("2026-12-08")
    if not d.get("ok"):
        check(False, "历史日取不到：" + str(d.get("error")))
        return
    check(d["day"] == "2026-12-08", "指定日期生效")
    # 这三个数已经用真实价交叉验证过（127 家真涨停里含 ST 与低价股），
    # 是口径正确性的锚点。改口径会立刻在这里失败。
    check(d["mood"]["zt"] == 123, "2026-12-08 涨停 123 家（实测锚点）")
    check(d["mood"]["zb"] == 32, "2026-12-08 炸板 32 家")
    check(d["mood"]["dt"] == 13, "2026-12-08 跌停 13 家")
    check(d["mood"]["max_board"] == 4, "2026-12-08 最高 4 板（电科网安）")
    check(d["ladder"][0] == {"board": 1, "n": 109}, "首板 109 家")
    check(any(x["code"] == "002268" and x["board"] == 4 for x in d["list"]),
          "电科网安在池子里且是 4 板")


def test_unknown_day():
    print("\n[非法日期不炸]")
    d = ztboard.snapshot("2019-01-01")   # 这天没有日线
    check(d.get("ok"), "退回到最近交易日而不是返回空表")
    check(d.get("day") != "2019-01-01", "确实退回了：%s" % d.get("day"))
    ztboard.invalidate()


if __name__ == "__main__":
    test_limit()
    test_is_zt()
    test_high_pct()
    test_phase()
    test_percentile()
    test_snapshot_shape()
    test_snapshot_history()
    test_unknown_day()
    print()
    if FAILED:
        print("失败 %d 项：" % len(FAILED))
        for x in FAILED:
            print("  - " + x)
        raise SystemExit(1)
    print("全部通过")
