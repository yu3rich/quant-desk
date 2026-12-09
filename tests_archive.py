# -*- coding: utf-8 -*-
"""落库回归：资讯攒样本、分时存涨停相关。

两件事的共同点：**都没有历史源**。今天不存，这一天就永远缺 —— 所以幂等、
不覆盖、日期口径这三件事必须钉住，错一天等于这一天的样本永远补不回来。
"""
import csv
import sqlite3
import tempfile
from pathlib import Path

import minute
import newsfeed

FAILED = []


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


def _tmpdir():
    return Path(tempfile.mkdtemp(prefix="qd_arc_"))


def _news(rows):
    return lambda force=False: {"ok": True, "list": rows, "at": "2026-12-09 18:20"}


def test_news_archive():
    print("\n[资讯落库：幂等、只追加、不评情绪]")
    root = _tmpdir()
    old_dir, old_market = newsfeed.NEWS_DIR, newsfeed.market
    newsfeed.NEWS_DIR = root
    batch = [
        {"id": "3", "title": "第三条", "digest": "", "url": "u3", "at": "2026-12-09 10:00:00"},
        {"id": "1", "title": "第一条", "digest": "d1", "url": "u1", "at": "2026-12-09 08:00:00"},
        {"id": "2", "title": "第二条", "digest": "", "url": "u2", "at": "2026-12-09 09:00:00"},
    ]
    newsfeed.market = _news(batch)
    try:
        r1 = newsfeed.archive("2026-12-09")
        check(r1["ok"] and r1["added"] == 3, "首轮落库 3 条：%s" % r1)
        p = root / "2026-12-09.csv"
        check(p.exists(), "按日一个文件：%s" % p.name)
        with p.open("r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        check([r["id"] for r in rows] == ["1", "2", "3"], "按时间升序写入：%s" % [r["id"] for r in rows])
        check(list(rows[0].keys()) == list(newsfeed._ARC_FIELDS),
              "列就是时间/ID/标题/摘要/链接，没有任何情绪标签：%s" % list(rows[0].keys()))
        check(not any("sentiment" in k or "score" in k or "标签" in k for k in rows[0]),
              "没有掺进「利好/利空」这类加工字段")

        r2 = newsfeed.archive("2026-12-09")
        check(r2["ok"] and r2["added"] == 0 and r2["total"] == 3,
              "同一批再落一次 → 0 新增、总数不变（幂等）：%s" % r2)

        # 晚一点再抓会拿到新条目：必须追加，不能覆盖掉早上那批
        newsfeed.market = _news(batch + [
            {"id": "4", "title": "晚间新增", "digest": "", "url": "u4",
             "at": "2026-12-09 18:00:00"}])
        r3 = newsfeed.archive("2026-12-09")
        check(r3["added"] == 1 and r3["total"] == 4, "新条目追加而不是覆盖：%s" % r3)
        with p.open("r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        check(len(rows) == 4 and rows[0]["id"] == "1", "早上的条目还在，顺序没乱")

        h = newsfeed.history()
        check(h["days"] == 1 and h["rows"] == 4, "history 报 1 天 4 条：%s" % h)
        d = newsfeed.read("2026-12-09")
        check(d["ok"] and d["count"] == 4, "能读回来核对：%d 条" % d.get("count", 0))
        check(newsfeed.read("2026-12-01")["ok"] is False, "没落库的日子明确返回 False，不返回空列表充数")

        newsfeed.market = lambda force=False: {"ok": False, "error": "接口失败"}
        r4 = newsfeed.archive("2026-12-09")
        check(r4["ok"] is False, "接口挂了不写空文件：%s" % r4.get("error"))
        check(len(list(csv.DictReader(p.open("r", encoding="utf-8-sig")))) == 4, "原有内容没被抹掉")
    finally:
        newsfeed.NEWS_DIR, newsfeed.market = old_dir, old_market


def _memdb():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE minute_bars(code TEXT, date TEXT, t TEXT, "
              "price REAL, avg REAL, vol REAL, PRIMARY KEY(code,date,t))")
    return c


def _patch_db(c):
    minute.store.conn = lambda: c


def test_minute_save():
    print("\n[分时落库：日期以接口为准、未到的分钟点不写]")
    c = _memdb()
    real_conn, real_intra = minute.store.conn, None
    import chartdata
    real_intra = chartdata.intraday
    _patch_db(c)
    try:
        chartdata.intraday = lambda code: {
            "ok": True, "date": "20261209",          # 接口给的是 8 位日期
            "axis": ["09:30", "09:31", "09:32"],
            "price": [10.0, None, 10.2],             # 09:31 还没成交
            "avg": [10.0, None, 10.1],
            "vol": [100.0, None, 200.0],
        }
        r = minute.save_one("000001", "2026-12-10")   # 故意传错日子
        check(r["ok"] and r["day"] == "2026-12-09",
              "日期取接口返回的 2026-12-09，不用调用方传的：%s" % r.get("day"))
        check(r["rows"] == 2, "只写有价的分钟点（跳过 None）：%d" % r["rows"])
        got = c.execute("SELECT t,price FROM minute_bars ORDER BY t").fetchall()
        check([g[0] for g in got] == ["09:30", "09:32"], "落库的分钟点正确：%s" % [g[0] for g in got])

        chartdata.intraday = lambda code: {"ok": False}
        bad = minute.save_one("000002")
        check(bad["ok"] is False, "接口失败不落库：%s" % bad.get("error"))
        check(c.execute("SELECT COUNT(DISTINCT code) FROM minute_bars").fetchone()[0] == 1,
              "失败那只没有留下半截数据")

        chartdata.intraday = lambda code: {"ok": True, "date": "", "axis": ["09:30"],
                                           "price": [None], "avg": [None], "vol": [0]}
        r2 = minute.save_one("000003", "")
        check(r2["ok"] is False and "日期" in (r2.get("error") or ""),
              "没有日期就拒绝写入（否则整天数据会被标成错的日子）")
    finally:
        minute.store.conn, chartdata.intraday = real_conn, real_intra


def test_seal_stats():
    print("\n[封板统计：首封 / 炸板 / 封板时长]")
    real = minute.load
    try:
        minute.load = lambda code, day: {"ok": True, "list": [
            {"t": "09:30", "price": 10.0, "avg": 10.0, "vol": 1.0},
            {"t": "10:00", "price": 11.0, "avg": 10.2, "vol": 1.0},
            {"t": "10:01", "price": 11.0, "avg": 10.3, "vol": 1.0},
            {"t": "14:30", "price": 10.5, "avg": 10.4, "vol": 1.0},
            {"t": "14:59", "price": 11.0, "avg": 10.5, "vol": 1.0},
        ]}
        s = minute.seal_stats("000001", "2026-12-09", limit_price=11.0)
        check(s["sealed"] is True, "摸到涨停 → sealed")
        check(s["first"] == "10:00", "首封时刻 10:00：%s" % s["first"])
        check(s["broken"] == "14:30", "炸板时刻 14:30：%s" % s["broken"])
        check(s["seal_len"] == 3, "封在涨停价的分钟数 3（开板后回封也计入）：%d" % s["seal_len"])
        s2 = minute.seal_stats("000001", "2026-12-09", limit_price=12.0)
        check(s2["sealed"] is False and s2["seal_len"] == 0, "从没摸到 → 不算封板")

        # 没传涨停价时会自己去当日快照取；快照里没有这只票就明说算不了。
        # 这里把 spot.load 换成空表来模拟（真实快照里有 000001，会算出结果）。
        import spot
        real_spot = spot.load
        spot.load = lambda: {}
        try:
            s3 = minute.seal_stats("000001", "2026-12-09")
        finally:
            spot.load = real_spot
        check(s3["ok"] is False and "涨停价" in s3["error"], "没有涨停价就明说算不了，不猜")
    finally:
        minute.load = real


if __name__ == "__main__":
    test_news_archive()
    test_minute_save()
    test_seal_stats()
    print("\n%s" % ("全部通过" if not FAILED else "失败 %d 项：%s" % (len(FAILED), FAILED)))
    raise SystemExit(1 if FAILED else 0)
