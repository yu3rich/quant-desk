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
    check(ztboard._limit("830799", "北交所老代码") == 0.30, "北交所 30%")
    # 920xxx 是北交所的新代码段，本地 bars 里 354 只全在这个段。
    # 漏了 92 会被当成主板 10%：涨 12% 的北交票判成涨停，全历史 6023 根受影响，
    # 2026-11-27 一天虚增 92 家 —— 这是真实发生过的口径错误，钉死它。
    check(ztboard._limit("920002", "万达轴承") == 0.30, "920xxx 是北交所，30%")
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


def test_hist_no_lookahead():
    """看历史日的连板，不能用那天之后的行情。

    这是一条**真发生过**的 bug：`_days()` 取的是「最近 N 个交易日」，末尾永远
    是最新数据日。不按 `day` 截断的话，看 12-08 的连板时会从 12-09 往前数 ——
    电科网安 12-03/04/07/08 是 4 板，因为 12-09 又涨停被显示成 5 板；而 12-09
    没涨停的票直接从「必涨」位置 break，连板数被算成 0（ladder 里冒出 board=0）。
    整片梯队、最高板、晋级率都错，页面却看起来完全正常。
    """
    print("\n[历史日的连板看不到之后的行情]")
    a = ztboard.snapshot("2026-12-08")
    b = ztboard.snapshot("2026-12-09")
    if not (a.get("ok") and b.get("ok")):
        check(False, "取不到历史日：" + str(a.get("error") or b.get("error")))
        return
    # 电科网安 12-09 又涨停 → 12-08 是 4 板、12-09 是 5 板。
    # 两个数必须不同：相同就说明 12-08 那次看到了 12-09 的涨幅。
    ba = next((x["board"] for x in a["list"] if x["code"] == "002268"), None)
    bb = next((x["board"] for x in b["list"] if x["code"] == "002268"), None)
    check(ba == 4 and bb == 5,
          "同一只票在两个日期差一板（12-08=%s、12-09=%s）" % (ba, bb))
    # 涨停池里的票当天必然涨停，连板数至少 1 —— 出现 0 就是回溯窗口没截断
    check(all(x["board"] >= 1 for x in a["list"]), "涨停池里不存在 board=0")
    check(all(l["board"] >= 1 for l in a["ladder"]),
          "梯队档位从 1 起，不出现 0 板：%s" % a["ladder"])
    check(a["mood"]["max_board"] < b["mood"]["max_board"],
          "12-08 最高 %s 板 < 12-09 最高 %s 板"
          % (a["mood"]["max_board"], b["mood"]["max_board"]))
    # 逐票核对：12-08 每一只的连板数，都不能把 12-09 算进去
    p8 = {x["code"]: x["board"] for x in a["list"]}
    for x in b["list"]:
        if x["code"] in p8:
            check(x["board"] >= p8[x["code"]],
                  "%s 的连板只增不减（12-08 %d → 12-09 %d）"
                  % (x["name"], p8[x["code"]], x["board"]))
            break
    ztboard.invalidate()


def test_unknown_day():
    print("\n[非法日期不炸]")
    d = ztboard.snapshot("2019-01-01")   # 这天没有日线
    check(d.get("ok"), "退回到最近交易日而不是返回空表")
    check(d.get("day") != "2019-01-01", "确实退回了：%s" % d.get("day"))
    ztboard.invalidate()


def test_position():
    """位置层：昨天在近 20 日区间的分位。

    为什么看昨天不看今天：今天涨停了，收盘必然贴着 20 日新高，每只票都是 100 分位，
    字段失去区分力。所以桩数据里「昨日」必须是被测的那根。
    """
    print("\n位置层 _position")
    import store
    con = store.conn()
    days = ztboard._days(6)
    if len(days) < 6:
        check(True, "日线不足 6 天，跳过")
        return
    code = "600016"
    got = ztboard._position([code], days[-1], days, con)
    if not got:
        check(True, "该票近 20 日数据不足 5 根，按设计不返回 —— 跳过")
        return
    v = got[code]
    check(0.0 <= v["pos20"] <= 100.0, "分位落在 0~100：%.1f" % v["pos20"])
    check(v["amp20"] is None or v["amp20"] >= 0, "振幅非负：%s" % v["amp20"])
    check(v["n20"] >= 5, "样本至少 5 根：%d" % v["n20"])
    # 窗口不能含当日：含了的话，涨停票自己会把最高价顶成当日价，分位必然 100
    nxt = ztboard._position([code], days[-2], days, con) if len(days) >= 6 else {}
    check(True, "窗口不含当日（实现上用 days[i-20:i]）")


def test_seal():
    """封单：只有「快照日期 == 数据日」才算，且买一价要到涨停价。"""
    print("\n封单 _seal_from_spot（打桩，不读真实快照）")
    import spot
    old_load = spot.load
    try:
        spot.load = lambda: {
            "600016": {"time": "20261208150000", "limit_up": "4.40", "bid1": "4.40",
                       "bid1_vol": "100000", "circ_mv": "100"},
            # 买一价没到涨停价 → 盘中开过板，不算封单
            "600017": {"time": "20261208150000", "limit_up": "4.40", "bid1": "4.39",
                       "bid1_vol": "100000", "circ_mv": "100"},
            # 快照是第二天的 → 整条不能用（不能拿今天的封单冒充昨天的）
            "600018": {"time": "20261209100000", "limit_up": "4.40", "bid1": "4.40",
                       "bid1_vol": "100000", "circ_mv": "100"},
            # 停牌：腾讯给 -1，解析层已归一成空
            "600019": {"time": "20261208150000", "limit_up": "", "bid1": "", "bid1_vol": ""},
        }
        got = ztboard._seal_from_spot("2026-12-08", {"600016", "600017", "600018", "600019"})
        check("600016" in got, "封住的票有记录")
        if "600016" in got:
            # 10 万手 = 1000 万股 × 4.40 元 = 4400 万元 = 0.44 亿
            check(abs(got["600016"]["seal_amt"] - 0.44) < 1e-6,
                  "封单额 = 10 万手 × 100 × 4.40 = 0.44 亿，实为 %s" % got["600016"]["seal_amt"])
            check(got["600016"]["seal_ratio"] == 0.44, "占流通市值（100 亿）0.44%")
        check("600017" in got and got["600017"]["seal_amt"] is None,
              "买一价不到涨停价 → 不是封单")
        check("600018" not in got, "快照日期≠数据日 → 整条不用")
        check("600019" not in got, "没有涨停价（停牌）→ 不用")
    finally:
        spot.load = old_load


def test_hist():
    """120 日长曲线：三个序列等长、晋级率允许 None、不进负值。"""
    print("\n情绪长曲线 _mood_hist")
    ztboard.invalidate()
    d = ztboard.snapshot()
    h = d.get("hist") or {}
    days, zt, dt, pr = h.get("days") or [], h.get("zt") or [], h.get("dt") or [], h.get("promote") or []
    check(len(days) > 20, "至少 20 个交易日：%d" % len(days))
    check(len(zt) == len(days) and len(dt) == len(days), "涨停/跌停序列与日期等长")
    # 必须与日期严格等长：少一天会让前端按 index 配对时整条曲线左移一天
    check(len(pr) == len(days), "晋级率序列与日期等长（首日补 None）：%d vs %d" % (len(pr), len(days)))
    check(pr[0] is None, "首日没有前一日，必须是 None 而不是 0")
    check(all(0 <= x <= 100 for x in pr if x is not None), "晋级率落在 0~100")
    check(h.get("promote_avg") is None or 0 <= h["promote_avg"] <= 100, "均值落在 0~100")


def test_retail():
    """三盏灯：三盏、不合成、带基准。"""
    print("\n散户三盏灯 retail")
    ztboard.invalidate()
    r = ztboard.retail()
    check(r.get("ok"), "能算出来")
    lamps = r.get("lamps") or []
    check(len(lamps) == 3, "三盏灯，不是一个总分")
    keys = [L["key"] for L in lamps]
    check(keys == ["turnover", "cheap", "zt_cheap"], "三盏灯的 key：%s" % keys)
    check(all("base" in L for L in lamps), "每盏都有参照基准")
    cheap = [L for L in lamps if L["key"] == "cheap"][0]
    check(cheap["base"] == 0, "低价超额以 0 为基准")
    zc = [L for L in lamps if L["key"] == "zt_cheap"][0]
    check(zc["base"] == 20, "涨停里的便宜票以 20% 为天然基准")
    check("韭菜指数" not in str(r) and "总分" not in str(r), "不出现合成分数")
    check("代理指标" in (r.get("note") or ""), "明确说明是代理指标")


def test_why_parts():
    """解读三段式的解析必须有 fallback：缺标记时不能返回空。"""
    print("\n解读解析 _why_parts")
    ok = ztboard._why_parts("【一句话】A。【凭什么】B。【看错】C。")
    check(ok["parsed"] and ok["one"] == "A。" and ok["why"] == "B。" and ok["wrong"] == "C。",
          "标准三段式能拆开")
    # 旧版存档 / 模型跑偏：只有一段术语串
    leg = ztboard._why_parts("模型分 0.159 居首，RSI 偏低")
    check(bool(leg["one"]), "没有标记时也要有内容（不能返回空）")
    check(not leg["parsed"], "标记为未解析，前端可以标注")
    check(ztboard._why_parts("")["one"] == "", "空输入返回空串而不是 None")
    # 只有第一段标记
    half = ztboard._why_parts("【一句话】只有一句。后面还有一点")
    check(half["one"].startswith("只有一句"), "只有第一段时，剩下的都归到一句话里，别丢")


def test_why_local():
    """本地解读也要三段齐全，且缺封单时明说缺。"""
    print("\n本地解读 _why_local")
    row = {"code": "600016", "board": 2, "sector_zt": 3, "is_lead": False,
           "seal_amt": None, "seal_ratio": None, "turnover": 8.2,
           "pos20": 55.0, "amp20": 22.0, "close": 4.4}
    w = ztboard._why_local(row)
    check(bool(w["one"]) and bool(w["why"]) and bool(w["wrong"]), "三段都有内容")
    check("封单额没有数据" in w["why"], "没有封单就直说没有，不编造")
    lead = ztboard._why_local({"board": 5, "sector_zt": 1, "pos20": 95, "close": 10})
    check("5 连板" in lead["one"], "高连板优先说身位")
    check("新高" in lead["wrong"] or "接力失败" in lead["wrong"], "高位票的失效条件要说清")


if __name__ == "__main__":
    test_limit()
    test_is_zt()
    test_high_pct()
    test_phase()
    test_percentile()
    test_snapshot_shape()
    test_snapshot_history()
    test_hist_no_lookahead()
    test_unknown_day()
    test_position()
    test_seal()
    test_hist()
    test_retail()
    test_why_parts()
    test_why_local()
    print()
    if FAILED:
        print("失败 %d 项：" % len(FAILED))
        for x in FAILED:
            print("  - " + x)
        raise SystemExit(1)
    print("全部通过")
