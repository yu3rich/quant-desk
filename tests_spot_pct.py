# -*- coding: utf-8 -*-
"""行情快照的「当日涨跌」有效性：开盘前的快照 pct 恒为 0，不能当成当日涨跌。

踩过的坑：09:13 启动服务，腾讯快照里 price 就是昨收、pct 全是 0.00，
候选榜「当日」整列变成 0.00%，看着像没数据；随后又会被误当成「今日涨跌」。
"""
import app
import spot

FAILED = []


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


def _with_snapshot(tm, price="3.54", pct="0.00"):
    """把 spot.load / spot.status 换成指定时间的单只快照，返回 _local_spot_qmap 的结果。"""
    row = {"code": "600016", "name": "民生银行", "price": price, "pct": pct,
           "open": "0.00", "high": "0.00", "low": "0.00", "volume": "0",
           "amount": "0", "turnover": "0.00", "time": tm}
    old_load, old_status = spot.load, spot.status
    spot.load = lambda: {"600016": row}
    spot.status = lambda: {"updated": "2026-12-01 09:13:43", "count": 1}
    try:
        qmap, at = app._local_spot_qmap()
        return qmap.get("600016") or {}, at
    finally:
        spot.load, spot.status = old_load, old_status


def test_pre_open():
    print("\n[开盘前快照：只能换算价格，不能给涨跌]")
    q, at = _with_snapshot("20261201091315")
    check(q.get("pct") == 0.0, "快照本身 pct 是 0.00（腾讯开盘前的占位值）")
    check(q.get("pct_ok") is False, "09:13 的快照 pct 必须标记为不可用")
    check(q.get("prev_close") == 3.54, "昨收仍可用于换算真实价")
    check(q.get("stale") is True, "开盘前也算 stale，real_price 不会拿它当收盘价")
    check(at == "2026-12-01 09:13:43", "快照时间原样返回（界面要标注来源）")


def test_intraday_and_close():
    print("\n[盘中 / 收盘后的快照：涨跌可用]")
    for tm, label in (("20261201103015", "10:30 盘中"), ("20261201150500", "15:05 收盘后")):
        q, _ = _with_snapshot(tm, price="3.60", pct="1.69")
        check(q.get("pct_ok") is True, label + " 的 pct 应可用")
        check(q.get("pct") == 1.69, label + " pct 原样保留")


def test_no_price():
    print("\n[没有成交价：不给涨跌]")
    q, _ = _with_snapshot("20261201103015", price="0.00", pct="0.00")
    # price=0 且反推不出昨收时整行被跳过（没有可用价格），这里只要求「不会当成可用涨跌」
    check(q.get("pct") is None, "price=0 时没有可用的 pct")
    check(q.get("pct_ok") is not True, "price=0 时 pct 不可用")


if __name__ == "__main__":
    test_pre_open()
    test_intraday_and_close()
    test_no_price()
    print("\n%s" % ("全部通过" if not FAILED else "失败 %d 项" % len(FAILED)))
    raise SystemExit(1 if FAILED else 0)
