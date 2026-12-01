# -*- coding: utf-8 -*-
"""模拟盘盘中执行（做T / 盘中撮合 / 收盘结算）的守门测试。

守的是七件「错了也看不出来」的事：
  1. 交易时段判断：周末、午休、收盘后不能动钱
  2. 反T 的卖出条件：振幅/涨幅/区间位置，任一不满足就不卖
  3. T+1：当日买入的票不能卖（做T 只能卖底仓）
  4. 买回配对：跌到目标价买回、尾盘强制买回、收盘还没买回要标 unpaired
  5. 快照不是今天的就整轮跳过（用历史价做今天的T = 白送收益）
  6. 每票每日轮数上限（防止参数配错时来回刷单）
  7. 深度体检结论只单向影响下单（负面 → 补卖单，正面不动）
  8. 快照落盘必须带 prev_close（缺了它做T 永远不触发，而页面看不出来）

全部用桩件，不联网、不调 LLM。
"""
import datetime as dt

import simintraday
import simtrade
import store

FAILED = []
PREFIX = "ZZ测试盘中_"


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


def _clean():
    for a in store.sim_account_list():
        if str(a.get("name") or "").startswith(PREFIX):
            store.sim_account_delete(a["id"])


def _mk(name, cap=200000, **kw):
    params = {"t0_auto": True, "t0_ratio": 0.34, "t0_rounds": 1,
              "t0_min_range": 1.5, "t0_gain": 0.8}
    params.update(kw.pop("params", {}) or {})
    r = simtrade.create({"name": PREFIX + name, "initial_capital": cap,
                         "params": params, **kw})
    assert r.get("ok"), r
    return r["id"]


def _seed(aid, code, qty, price, date):
    """直接写一条成交当作底仓（模拟昨天买的）。"""
    amt = qty * price
    store.sim_fill_put({"account_id": aid, "order_id": 0, "date": date,
                        "code": code, "side": "buy", "qty": qty, "price": price,
                        "amount": amt, "commission": 5.0, "tax": 0.0,
                        "slippage": 0.0, "fee": 5.0, "note": "测试底仓"})
    a = store.sim_account_get(aid)
    store.sim_account_cash(aid, float(a.get("cash") or 0) - amt - 5.0)


def _q(price, prev, hi, lo, day="20261201", op=None):
    return {"price": price, "prev_close": prev, "high": hi, "low": lo,
            "open": op or price, "pct": (price / prev - 1) * 100 if prev else 0,
            "time": day + "103000"}


def _stub_quotes(q, note=""):
    """把 quotes_for 换成固定快照，测试里不联网。

    必须复刻真实 quotes_for 的两条行为，否则测不到它们：
      · 只返回请求的代码（多返回的票会被当成「账户持有」）
      · 快照日期不是 today 的直接丢掉，全丢时给出带「快照」的说明
    """
    def _f(codes, today=""):
        day = str(today or "").replace("-", "")
        out = {c: q[c] for c in codes if c in q}
        if day:
            keep = {c: v for c, v in out.items()
                    if str(v.get("time") or "")[:8] == day}
            stale = len(out) - len(keep)
            out = keep
            if not out and stale:
                return {}, note or "实时快照不是今天的（可能是上一交易日的收盘快照），本轮不做任何交易"
            if stale:
                return out, "%d 只快照不是今天的，已跳过" % stale
        return out, note
    return _f


# ---------------------------------------------------------------- 时段

def test_session():
    print("\n[交易时段：周末/午休/尾盘/收盘后]")
    tue = dt.datetime(2026, 12, 1)
    check(simintraday.in_session(tue.replace(hour=10, minute=0)),
          "周二 10:00 在盘中")
    check(not simintraday.in_session(tue.replace(hour=12, minute=0)),
          "午休 12:00 不在盘中")
    check(not simintraday.in_session(tue.replace(hour=15, minute=30)),
          "15:30 已收盘")
    sat = dt.datetime(2026, 12, 5, 10, 0)
    check(not simintraday.in_session(sat), "周六不在盘中")
    check(simintraday.phase(tue.replace(hour=9, minute=0)) == "pre", "9:00 是盘前")
    check(simintraday.phase(tue.replace(hour=10, minute=0)) == "am", "10:00 是上午")
    check(simintraday.phase(tue.replace(hour=14, minute=55)) == "tail", "14:55 是尾盘")
    check(simintraday.phase(tue.replace(hour=15, minute=30)) == "post", "15:30 是盘后")


# ---------------------------------------------------------------- 做T

def test_t0_sell_and_buyback():
    print("\n[做T：高位卖出 1/3 → 回落到目标价买回]")
    aid = _mk("做T配对")
    day, prev = "2026-12-01", "2026-11-30"
    _seed(aid, "600001", 1000, 10.0, prev)
    q = {"600001": _q(11.2, 11.0, 11.3, 10.9)}
    real = simintraday.quotes_for
    simintraday.quotes_for = _stub_quotes(q)
    try:
        now = dt.datetime(2026, 12, 1, 10, 30)
        r = simintraday.tick(aid, now)
        check(r.get("ok") and not r.get("skipped"), "盘中跑起来了")
        sold = r.get("sold") or []
        check(len(sold) == 1, "卖出一笔（实际 %d）" % len(sold))
        if sold:
            check(sold[0]["qty"] == 300, "卖底仓 1/3 = 300 股（实际 %s）" % sold[0]["qty"])
        rows = store.sim_t0_list(aid, date=day)
        check(len(rows) == 1 and rows[0]["status"] == "open", "配对登记为待买回")
        pos = {p["code"]: p["qty"] for p in simtrade.positions_of(aid)}
        check(pos.get("600001") == 700, "持仓剩 700 股（实际 %s）" % pos.get("600001"))

        # 同一票同一天已经做过一轮 → 不再卖
        r2 = simintraday.tick(aid, now.replace(hour=11, minute=0))
        check(not (r2.get("sold") or []), "同日第二轮不再卖（轮数上限 1）")

        # 回落到卖出价 -0.8% 以下 → 买回
        q2 = {"600001": _q(11.05, 11.0, 11.3, 10.9)}
        simintraday.quotes_for = _stub_quotes(q2)
        r3 = simintraday.tick(aid, now.replace(hour=13, minute=30))
        bought = r3.get("bought") or []
        check(len(bought) == 1, "买回一笔（实际 %d）" % len(bought))
        if bought:
            check(bought[0]["qty"] == 300, "买回同量 300 股")
            check(bought[0]["pnl"] > 0, "配对盈亏为正（%.2f）" % bought[0]["pnl"])
            check(not bought[0]["forced"], "不是强制买回")
        row = store.sim_t0_list(aid, date=day)[0]
        check(row["status"] == "closed", "状态 closed（实际 %s）" % row["status"])
        pos = {p["code"]: p["qty"] for p in simtrade.positions_of(aid)}
        check(pos.get("600001") == 1000, "持仓回到 1000 股（做T 不改仓位）")
    finally:
        simintraday.quotes_for = real
        _clean()


def test_t0_conditions():
    print("\n[做T 卖出条件：振幅不足 / 涨幅不够 / 位置偏低 都不卖]")
    day, prev = "2026-12-01", "2026-11-30"
    cases = [
        ("振幅只有 0.9%", _q(11.05, 11.0, 11.08, 10.98)),
        ("涨幅只有 0.3%", _q(11.03, 11.0, 11.05, 10.85)),
        ("在区间低位（0.2 位）", _q(11.02, 11.0, 11.3, 10.9)),
    ]
    real = simintraday.quotes_for
    try:
        for name, q in cases:
            aid = _mk("条件_%d" % (abs(hash(name)) % 1000))
            _seed(aid, "600001", 1000, 10.0, prev)
            simintraday.quotes_for = _stub_quotes({"600001": q})
            r = simintraday.tick(aid, dt.datetime(2026, 12, 1, 10, 30))
            check(not (r.get("sold") or []), "%s → 不卖" % name)
            _clean()
    finally:
        simintraday.quotes_for = real


def test_t1_avail():
    print("\n[T+1：当日买入的部分不能卖]")
    aid = _mk("T加1")
    day = "2026-12-01"
    # 今天买 1000 股 → 可卖 0，做T 无从下手
    _seed(aid, "600001", 1000, 10.0, day)
    check(simtrade.avail_of(aid, "600001", day) == 0, "当日买入可卖量为 0")
    # 昨天买 1000 → 可卖 1000
    _seed(aid, "600002", 1000, 10.0, "2026-11-30")
    check(simtrade.avail_of(aid, "600002", day) == 1000, "昨日买入可卖 1000")
    real = simintraday.quotes_for
    simintraday.quotes_for = _stub_quotes({"600001": _q(11.2, 11.0, 11.3, 10.9)})
    try:
        r = simintraday.tick(aid, dt.datetime(2026, 12, 1, 10, 30))
        check(not (r.get("sold") or []), "当日买入的票不出做T卖单")
    finally:
        simintraday.quotes_for = real
        _clean()


def test_tail_forced():
    print("\n[尾盘 14:50 后无条件买回，状态 forced]")
    aid = _mk("尾盘强制")
    day, prev = "2026-12-01", "2026-11-30"
    _seed(aid, "600001", 1000, 10.0, prev)
    real = simintraday.quotes_for
    q = {"600001": _q(11.2, 11.0, 11.3, 10.9)}
    simintraday.quotes_for = _stub_quotes(q)
    try:
        simintraday.tick(aid, dt.datetime(2026, 12, 1, 10, 30))
        check(len(store.sim_t0_list(aid, date=day)) == 1, "上午卖出一笔")
        # 价格没跌，正常不会买回；14:55 到了必须买回
        r = simintraday.tick(aid, dt.datetime(2026, 12, 1, 14, 55))
        bought = r.get("bought") or []
        check(len(bought) == 1, "尾盘买回一笔")
        check(bool((bought or [{}])[0].get("forced")), "标记为强制买回")
        row = store.sim_t0_list(aid, date=day)[0]
        check(row["status"] == "forced", "状态 forced（实际 %s）" % row["status"])
    finally:
        simintraday.quotes_for = real
        _clean()


def test_unpaired():
    print("\n[收盘还没买回 → unpaired，不能悄悄留在 open]")
    aid = _mk("未买回")
    day = "2026-12-01"
    tid = store.sim_t0_put({"account_id": aid, "date": day, "code": "600001",
                            "name": "测试", "qty": 300, "sell_px": 11.2,
                            "status": "open", "reason": "测试"})
    r = simintraday.settle_open(aid, day)
    check(r.get("unpaired") == 1, "标了 1 笔")
    row = store.sim_t0_get(tid)
    check(row["status"] == "unpaired", "状态 unpaired（实际 %s）" % row["status"])
    check("等同减仓" in (row.get("note") or ""), "备注说明它等同减仓")
    # 再跑一次不重复计数
    check(simintraday.settle_open(aid, day).get("unpaired") == 0, "幂等：再跑一次为 0")
    _clean()


def test_stale_quotes():
    print("\n[快照不是今天的 → 整轮跳过，不拿历史价成交]")
    aid = _mk("过期快照")
    _seed(aid, "600001", 1000, 10.0, "2026-11-30")
    q = {"600001": _q(11.2, 11.0, 11.3, 10.9, day="20261130")}
    real = simintraday.quotes_for
    simintraday.quotes_for = _stub_quotes(q, note="快照不是今天的")
    try:
        r = simintraday.tick(aid, dt.datetime(2026, 12, 1, 10, 30))
        check(not (r.get("sold") or []), "不产生卖出")
        check("快照" in (r.get("note") or ""), "说明里指出快照问题")
    finally:
        simintraday.quotes_for = real
        _clean()


# ---------------------------------------------------------------- 盘中撮合

def test_intraday_match():
    print("\n[盘中撮合：昨日委托按现价成交，当日委托不成交（T+1 不被绕过）]")
    aid = _mk("盘中撮合")
    day, prev = "2026-12-01", "2026-11-30"
    o1 = store.sim_order_put({"account_id": aid, "as_of": prev, "code": "600001",
                              "name": "测试", "side": "buy", "qty": 100,
                              "ref_price": 10.0, "status": "approved"})
    o2 = store.sim_order_put({"account_id": aid, "as_of": day, "code": "600002",
                              "name": "测试2", "side": "buy", "qty": 100,
                              "ref_price": 10.0, "status": "approved"})
    px = {"600001": {"price": 10.5, "prev_close": 10.4},
          "600002": {"price": 10.5, "prev_close": 10.4}}
    r = simtrade.match(aid, day, px_map=px, note="盘中撮合")
    check(r.get("ok"), "撮合成功（%s）" % (r.get("error") or ""))
    check(r.get("filled") == 1, "只成交 1 笔（实际 %s）" % r.get("filled"))
    check(store.sim_order_get(o1)["status"] == "filled", "昨日委托已成交")
    check(store.sim_order_get(o2)["status"] == "approved", "当日委托仍待成交（T+1）")
    fill = store.sim_fill_list(aid, 10)[0]
    check(abs(fill["price"] - 10.5 * (1 + simtrade.cost_cfg()["slippage"])) < 0.01,
          "成交价 = 现价 + 滑点（实际 %.4f）" % fill["price"])
    check(fill["date"] == day, "成交日 = 今天（不是数据日）")
    # 涨停买不进
    o3 = store.sim_order_put({"account_id": aid, "as_of": prev, "code": "600003",
                              "name": "涨停", "side": "buy", "qty": 100,
                              "ref_price": 10.0, "status": "approved"})
    r2 = simtrade.match(aid, day, px_map={"600003": {"price": 11.0, "prev_close": 10.0}})
    check(store.sim_order_get(o3)["status"] == "expired", "一字涨停判不成交")
    check(any("涨停" in (x.get("why") or "") for x in (r2.get("skipped") or [])),
          "未成交原因写明涨停")
    _clean()


# ---------------------------------------------------------------- 候选来源

def test_rank_source():
    print("\n[候选来源：跟随工作台当日排行榜]")
    import pandas as pd
    df = pd.DataFrame([
        {"as_of": "2026-11-28", "code": "600001", "name": "A", "industry": "银行",
         "rank": 1, "score": 0.2, "close": 10.0, "recorded_at": ""},
        {"as_of": "2026-11-30", "code": "600002", "name": "B", "industry": "电子",
         "rank": 1, "score": 0.3, "close": 20.0, "recorded_at": ""},
        {"as_of": "2026-11-30", "code": "600003", "name": "C", "industry": "医药",
         "rank": 2, "score": 0.29, "close": 30.0, "recorded_at": ""},
    ])
    real = store.picks_frame
    store.picks_frame = lambda: df
    try:
        codes, day = simtrade.rank_codes()
        check(day == "2026-11-30", "取最近一个交易日（实际 %s）" % day)
        check(sorted(codes) == ["600002", "600003"], "只含最新那批（%s）" % codes)
        codes2, day2 = simtrade.rank_codes("2026-11-28")
        check(day2 == "2026-11-28" and codes2 == ["600001"], "指定日期取那一批")
        codes3, _ = simtrade.rank_codes("2026-01-01")
        check(codes3 and day2 is not None, "日期不存在时回退到最近一批而不是报错")
    finally:
        store.picks_frame = real
    # 空表要能安全返回
    store.picks_frame = lambda: pd.DataFrame()
    try:
        check(simtrade.rank_codes() == ([], ""), "空表返回空")
    finally:
        store.picks_frame = real


# ---------------------------------------------------------------- 深度体检

def test_deep_sell():
    print("\n[深度体检：只单向影响——负面补卖单，正面/低置信度不动]")
    aid = _mk("深度体检")
    _seed(aid, "600001", 1000, 10.0, "2026-11-30")
    _seed(aid, "600002", 500, 20.0, "2026-11-30")
    _seed(aid, "600003", 800, 5.0, "2026-11-30")
    cur = simtrade.positions_of(aid)
    verdicts = {
        "600001": {"stance": "negative", "confidence": 75, "invalidation": "毛利率跌破 20%"},
        "600002": {"stance": "negative", "confidence": 40, "invalidation": "置信度不够"},
        "600003": {"stance": "positive", "confidence": 80, "invalidation": ""},
    }
    orders = []
    r = simtrade._apply_deep_sell({"id": aid}, verdicts, orders, cur, "2026-12-01")
    check(r.get("added") == 1, "只补 1 张卖单（实际 %s）" % r.get("added"))
    check(len(orders) == 1 and orders[0]["code"] == "600001", "补的是 600001")
    check(orders[0]["side"] == "sell" and orders[0]["qty"] == 1000, "清仓卖单，量=持仓")
    check("毛利率" in orders[0]["reason"], "理由里带上反证条件")
    check(orders[0]["source"] == "deep", "来源标 deep，事后能分清是谁下的")
    # 已有卖单不重复补
    orders2 = [{"code": "600001", "side": "sell"}]
    r2 = simtrade._apply_deep_sell({"id": aid}, verdicts, orders2, cur, "2026-12-01")
    check(r2.get("added") == 0 and len(orders2) == 1, "已有卖单不重复补")
    # 空结论不炸
    check(simtrade._apply_deep_sell({"id": aid}, {}, [], cur, "2026-12-01").get("added") == 0,
          "空结论返回 0")
    _clean()


def test_spot_prev_close():
    print("\n[快照落盘必须带 prev_close]")
    import pathlib
    import shutil
    import tempfile

    import spot
    check("prev_close" in spot.FIELDS, "FIELDS 里有 prev_close")
    # 真跑一遍写盘再读回：这个字段曾经只出现在 _fetch_chunk 的返回值里，
    # 被 FIELDS 过滤掉，于是 load() 读到的昨收恒为 0，做T 的
    # `if px <= 0 or prev <= 0: continue` 把每一只票都跳过。
    tmp = pathlib.Path(tempfile.mkdtemp())
    old = (spot.SPOT_CSV, spot.SPOT_META, spot._fetch_chunk, spot._codes)
    row = {"name": "X", "price": "10.26", "pct": "0.29", "prev_close": "10.23",
           "open": "10.12", "high": "10.26", "low": "10.03", "volume": "1",
           "amount": "1", "turnover": "1", "time": "20261201103000"}

    def _fetch(keys):
        return {k[-6:]: {"code": k[-6:], **row} for k in keys}

    spot.SPOT_CSV, spot.SPOT_META = tmp / "spot.csv", tmp / "spot.json"
    spot._fetch_chunk, spot._codes = _fetch, lambda: ["600000"]
    try:
        r = spot.refresh()
        check(r.get("ok"), "刷新成功")
        got = (spot.load() or {}).get("600000") or {}
        check(spot._f(got.get("prev_close")) == 10.23,
              "写盘再读回，昨收没丢（实际 %r）" % got.get("prev_close"))
    finally:
        spot.SPOT_CSV, spot.SPOT_META, spot._fetch_chunk, spot._codes = old
        shutil.rmtree(tmp, ignore_errors=True)


def test_params_default():
    print("\n[新参数默认值：盘中做T 默认关，深度体检默认开]")
    d = simtrade.PARAM_DEFAULT
    check(d.get("t0_auto") is False, "t0_auto 默认关（盘中动仓不该是默认态）")
    check(abs(d.get("t0_ratio") - 0.34) < 1e-9, "t0_ratio 默认 1/3")
    check(d.get("t0_rounds") == 1, "t0_rounds 默认 1")
    check(d.get("source") == "self", "候选来源默认自己跑漏斗")
    check(d.get("llm", {}).get("deep") is True, "深度体检默认开")
    # 取值范围收口
    aid = _mk("参数边界", params={"t0_ratio": 0.9, "t0_rounds": 9})
    a = store.sim_account_get(aid)
    check(a["params"]["t0_ratio"] <= 0.5, "t0_ratio 被夹到 ≤0.5（实际 %s）"
          % a["params"]["t0_ratio"])
    check(a["params"]["t0_rounds"] <= 3, "t0_rounds 被夹到 ≤3（实际 %s）"
          % a["params"]["t0_rounds"])
    bad = simtrade.update({"id": aid, "params": {"source": "随便"}})
    check(not bad.get("ok"), "未知候选来源被拒绝")
    _clean()


def main():
    print("=" * 60)
    _clean()
    try:
        test_session()
        test_t0_sell_and_buyback()
        test_t0_conditions()
        test_t1_avail()
        test_tail_forced()
        test_unpaired()
        test_stale_quotes()
        test_intraday_match()
        test_rank_source()
        test_deep_sell()
        test_spot_prev_close()
        test_params_default()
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
