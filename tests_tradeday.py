# -*- coding: utf-8 -*-
"""「新」的单位是交易日，不是自然日 / 24 小时。

A 股只在交易日产生新数据：用自然日或挂钟小时判断「数据过没过期」，
周末和长假会把上周五的榜单 / 名单误判成过期，节后第一天又会误催重训。
这里把判据固定到「交易所日历 + 应到交易日」，不依赖真实的今天。
"""
import datetime as dt
import sys

import pipeline
import listing
import industry

OK = [0]
FAIL = [0]


def check(cond, msg):
    if cond:
        OK[0] += 1
    else:
        FAIL[0] += 1
        print("FAIL: " + msg)


def _fixed_cal():
    """2025–2026 的工作日（扣掉静态节假日）；固定下来测试就不吃线上日历文件。"""
    out, d = [], dt.date(2025, 1, 1)
    while d <= dt.date(2026, 12, 31):
        if d.weekday() < 5 and d.isoformat() not in pipeline._STATIC_HOLIDAYS:
            out.append(d.strftime("%Y%m%d"))
        d += dt.timedelta(days=1)
    return out


class FixedCal:
    """把日历钉死；expected 给定时再钉死应到日（测下游模块用），
    不给时保留真实 _expected_day，用来直接测它自己的算法。"""

    def __init__(self, expected=None):
        self.days = _fixed_cal()
        self.expected = expected

    def __enter__(self):
        self.market, self.exp = pipeline._market_days, pipeline._expected_day
        days = self.days
        pipeline._market_days = lambda upto=None: [
            d for d in days if not upto or d <= pipeline._ymd(upto)]
        if self.expected is not None:
            pipeline._expected_day = lambda now=None: self.expected
        return self

    def __exit__(self, *a):
        pipeline._market_days, pipeline._expected_day = self.market, self.exp


def test_expected_day():
    """盘中退回上一交易日、收盘后才要今天、周末落到周五。"""
    with FixedCal():          # 只固定日历，调的是真实的 _expected_day
        cases = [
            ((2026, 12, 2, 10, 0), "2026-12-01", "周三盘中：今天的日线还没入库"),
            ((2026, 12, 2, 18, 0), "2026-12-02", "周三 17:45 后：应到今天"),
            ((2026, 12, 5, 10, 0), "2026-12-04", "周六上午：落到周五"),
            ((2026, 12, 5, 20, 0), "2026-12-04", "周六晚上：仍是周五"),
            ((2026, 12, 6, 20, 0), "2026-12-04", "周日：仍是周五"),
        ]
        for h, want, msg in cases:
            got = pipeline._expected_day(dt.datetime(*h))
            check(got == want, "%s：期望 %s，实际 %s" % (msg, want, got))


def test_trade_lag():
    with FixedCal():
        check(pipeline._trade_lag("2026-12-04", "2026-12-04") == 0,
              "数据在应到交易日：落后 0")
        check(pipeline._trade_lag("2026-12-04", "2026-12-07") == 1,
              "周五 → 周一：只算 1 个交易日，不是 3 个自然日")
        check(pipeline._trade_lag("2026-12-02", "2026-12-04") == 2,
              "周三 → 周五：2 个交易日")
        check(pipeline._trade_lag("2026-12-08", "2026-12-04") == 0,
              "数据比应到日还新：不判落后")


def test_tried_since():
    """估值「各源都试过了」按交易日比，不再比自然日。"""
    check(pipeline._tried_since("2026-12-04", "2026-12-04") is True,
          "周五试过 / 应到周五：算试过")
    check(pipeline._tried_since("2026-12-03", "2026-12-04") is False,
          "周四试过 / 应到周五：不算")
    check(pipeline._tried_since("2026-12-05", "2026-12-04") is True,
          "周六又试过：仍然算（不是只认今天）")
    check(pipeline._tried_since("", "2026-12-04") is False, "没试过：不算")
    check(pipeline._tried_since("2026-12-04", "") is False, "日历不可用：不假装试过")


def test_retrain_overdue():
    """长假里自然日走满 35 天、交易日没到 25，不该催重训。"""
    check(pipeline._retrain_overdue(24, 40) is False,
          "24 个交易日 / 40 自然日：不催（核心回归）")
    check(pipeline._retrain_overdue(26, 3) is True, "超过 25 个交易日：催")
    check(pipeline._retrain_overdue(25, 3) is False, "刚好 25 个交易日：不催")
    check(pipeline._retrain_overdue(None, 40) is True, "日历不可用：自然日兜底仍会催")
    check(pipeline._retrain_overdue(None, 10) is False, "日历不可用 / 才 10 天：不催")
    check(pipeline.RETRAIN_TRADE_DAYS == 25 and pipeline.RETRAIN_CAL_DAYS == 35,
          "阈值：25 交易日 / 35 自然日兜底")


def test_listing_fresh():
    """周末名单停在周五是新的；用自然日会天天误报。"""
    with FixedCal("2026-12-04"):
        check(listing._fresh("2026-12-04") is True, "周五同步 / 应到周五：fresh")
        check(listing._fresh("2026-12-03") is False, "停在周四：不 fresh")
        check(listing._fresh("2026-12-05") is True, "周六又同步过：仍 fresh")
        check(listing._fresh("") is False, "没同步过：不 fresh")


def test_industry_stale():
    """行业分类按交易日算过期，空数据仍要判旧。"""
    with FixedCal("2026-12-04"):
        check(industry._stale("2026-12-04") is False, "当天同步：不过期")
        check(industry._stale("2026-12-03") is False, "落后 1 个交易日：不过期")
        check(industry._stale("2026-01-05") is True, "落后大半年：过期")
        check(industry._stale("") is True, "从未同步：过期")
        check(industry.STALE_TRADE_DAYS == 21, "阈值 21 个交易日")


def test_source_guard():
    """判据里不许再混进自然日 / 挂钟小时。"""
    from pathlib import Path
    root = Path(__file__).resolve().parent
    src = (root / "pipeline.py").read_text(encoding="utf-8")
    check("tried_today" not in src, "pipeline 里不再有 tried_today 自然日判据")
    check("_retrain_overdue(train_lag, train_age)" in src, "重训判据走交易日函数")
    check("_tried_since(tried, vexp)" in src, "估值判据走交易日函数")
    js = (root / "web" / "app.js").read_text(encoding="utf-8")
    check("24 * 3600 * 1000" not in js, "前端不再用 24 小时判过期")
    check("scrLastRunDay() === todayStr()" not in js, "前端不再用自然日判今天选过")


def test_quote_todo_gate():
    """覆盖缺口类待办只在 17:45 之后提示（当天，不等第二天）。

    盘中数据源还在补最后几只，催「重跑一次增量即可补齐」只会让人白跑一趟，
    跑完缺口仍在又催一次。17:45 是系统认定「当天该有数据」的时点，提示挪到这里。
    """
    D = dt.datetime
    check(pipeline._quote_todo_ready(D(2026, 12, 3, 9, 0)) is False, "09:00 不提示覆盖缺口")
    check(pipeline._quote_todo_ready(D(2026, 12, 3, 15, 0)) is False, "收盘 15:00 也不提示")
    check(pipeline._quote_todo_ready(D(2026, 12, 3, 17, 44)) is False, "17:44 仍不提示")
    check(pipeline._quote_todo_ready(D(2026, 12, 3, 17, 45)) is True, "17:45 起提示（当天）")
    check(pipeline._quote_todo_ready(D(2026, 12, 3, 21, 30)) is True, "晚上照常提示")
    # 「行情落后」不走这条闸：昨晚没跑成时，早上是唯一的兜底
    src = (__import__("pathlib").Path(__file__).resolve().parent / "pipeline.py").read_text(
        encoding="utf-8")
    check("if quote_stale and _quote_todo_ready" not in src,
          "行情落后不受 17:45 限制（早上仍要提醒昨晚没跑成）")
    check('"今天的行情还没入库' in src, "17:45 之后的落后文案要说「今天」")


def main():
    test_expected_day()
    test_trade_lag()
    test_tried_since()
    test_retrain_overdue()
    test_listing_fresh()
    test_industry_stale()
    test_quote_todo_gate()
    test_source_guard()
    print("交易日判据：%d 通过 / %d 失败" % (OK[0], FAIL[0]))
    return 1 if FAIL[0] else 0


if __name__ == "__main__":
    sys.exit(main())
