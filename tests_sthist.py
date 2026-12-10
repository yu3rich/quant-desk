"""名称/ST 每日快照：只增不改、绝不前视、空名单不许落盘。

这个模块存在的唯一目的，是让「某只票在某天叫什么」以后查得到 ——
在此之前 ST 层只能拿今天的名字回溯历史，等于提前知道谁会被 ST。
所以三条性质必须钉住：**不往后找**、**空快照不写**、**同一天不重复覆盖**。
"""
import shutil
import sys
import tempfile
from pathlib import Path

import sthist


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print("  OK  %s" % msg)


def _use_tmp():
    """把落盘目录换成临时目录。真实 data/st 不许被测试写脏。"""
    root = Path(tempfile.mkdtemp(prefix="sthist-"))
    sthist.ST_DIR = root / "st"
    sthist.META = sthist.ST_DIR / "_meta.json"
    return root


def _src(rows):
    """替换数据来源：{code: name, listed} 直接给，不碰 listing.csv。"""
    def f():
        return [{"code": c, "name": nm, "listed": "1" if ok else ""}
                for c, nm, ok in rows]
    sthist._source = f


def _pad(rows):
    """补足到 MIN_ROWS 以上：低于门槛会被当成「名单抓空了」而拒绝落盘。"""
    out = list(rows)
    i = 10
    while len(out) < sthist.MIN_ROWS + 10:
        out.append(("%06d" % i, "填充%d" % i, True))
        i += 1
    return out


def test_archive_and_meta():
    _src([])                       # 先用空来源：这一步测的是「拒绝落盘」
    check(sthist.archive(day="2026-12-10", force=True).get("ok") is False,
          "名单不足 %d 行时拒绝落盘（空快照会被读成「那天没有 ST」）" % sthist.MIN_ROWS)
    check(not (sthist.ST_DIR / "2026-12-10.csv").exists(), "拒绝时一个文件都不留")

    rows = [("000001", "平安银行", True), ("000002", "*ST海控", True),
            ("000003", "神城A退", False)] + [("%06d" % i, "普通%d" % i, True)
                                            for i in range(4, 1200)]
    _src(rows)
    r = sthist.archive(day="2026-12-10", force=True)
    check(r["ok"] is True, "名单够数才落盘")
    check(r["rows"] == len(rows), "行数如实，实际 %d" % r["rows"])
    check(r["st"] == 1, "在市的 ST 只数只算 listed=1 的（1 只），实际 %d" % r["st"])
    check(r["st_all"] == 2, "含退市整理的合计另记（2 只），实际 %d" % r["st_all"])
    check((sthist.ST_DIR / "2026-12-10.csv").exists(), "CSV 落盘")
    check(sthist.META.exists(), "元数据落盘（天数与 ST 数要能对账）")


def test_idempotent():
    r = sthist.archive(day="2026-12-10")
    check(r.get("skipped") is True, "同一天重跑不覆盖（名单可能已包含更全的数据）")
    r2 = sthist.archive(day="2026-12-10", force=True)
    check(r2.get("skipped") is not True and r2["ok"], "force 时才重写")
    check(len(sthist.days()) == 1, "重跑不增加天数，实际 %d" % len(sthist.days()))


def test_no_lookahead():
    """前视是本模块存在的理由：查第 1 天必须拿到第 1 天的名字，不能拿第 2 天的。"""
    _src(_pad([("000002", "海控", True)]))
    sthist.archive(day="2026-12-09", force=True)
    _src(_pad([("000002", "*ST海控", True)]))
    sthist.archive(day="2026-12-10", force=True)

    a = sthist.name_as_of("000002", "2026-12-09")
    b = sthist.name_as_of("000002", "2026-12-10")
    check(a and a["name"] == "海控", "12-09 查到的还是「海控」，实际 %r" % (a or {}).get("name"))
    check(a["st"] is False, "12-09 那天不算 ST")
    check(b and b["name"] == "*ST海控" and b["st"] is True, "12-10 才变成 ST")
    check(b["source_day"] == "2026-12-10", "返回值里带出处日，便于核对")
    check(sthist.name_as_of("000002", "2026-12-08") is None,
          "快照之前的日子返回 None —— 返回空串会被当成「那天叫空名字」")
    check(sthist.name_as_of("999999", "2026-12-10") is None, "没有的票返回 None")


def test_coverage():
    c = sthist.coverage()
    check(c["ok"] and c["days"] == 2, "两天都数到了，实际 %d" % c.get("days"))
    check(c["earliest"] == "2026-12-09" and c["latest"] == "2026-12-10", "首末日期正确")
    check("250" in c["note"], "说明里要写清还差多少天才敢当 PIT 名称用")

    root = _use_tmp()
    try:
        empty = sthist.coverage()
        check(empty["ok"] is False and empty["days"] == 0, "一天都没有时 ok=False，不冒充可用")
        check("补不回来" in empty["note"], "要说清历史补不回来，别让人以为以后能补")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_stale_detection():
    """归档线程里是 `except Exception: pass` —— 每天失败也无声无息。

    没有这条自证，卡片会一直显示「已攒 N 天」，那个数一天天不动，而它看起来
    完全正常；丢掉的这几天名称上游不给历史，永远补不回来。所以判据必须是
    「快照日期 vs 应有交易日」，不是「文件数多了没有」。
    """
    import pipeline
    import store
    root = _use_tmp()           # 上一个用例把目录删掉了，这里重建一份
    d0, m0 = store.data_day, pipeline._market_days
    try:
        _src(_pad([("000002", "*ST海控", True)]))
        sthist.archive(day="2026-12-10", force=True)
    except Exception as e:
        shutil.rmtree(root, ignore_errors=True)
        raise e
    # 必须用**紧凑格式**：pipeline._market_days() 的真实返回是 '20261209' 这种，
    # 第一版测试拿带横线的字符串去桩，于是测试全绿而生产恒不触发。
    CAL = ["20261208", "20261209", "20261210",
           "20261211", "20261212", "20261215"]
    try:
        pipeline._market_days = lambda upto=None: list(CAL)
        # 快照停在 12-10，数据日已到 12-15
        store.data_day = lambda: "2026-12-15"
        c = sthist.coverage()
        check(c["stale"] is True, "落后数据日时必须标 stale")
        check(c["missing"] == ["2026-12-11", "2026-12-12", "2026-12-15"],
              "缺哪几天要列出来，实际 %r" % (c["missing"],))
        check("落后数据日" in c["note"] and "3 个交易日" in c["note"],
              "说明里写清落后几天，实际：%s" % c["note"][:60])
        check("补不回来" in c["note"], "还要说清这几天的名称补不回来")

        # 快照正好跟上：不许报警
        store.data_day = lambda: "2026-12-10"
        c = sthist.coverage()
        check(c["stale"] is False and c["missing"] == [], "跟上时不报警")
        check("落后" not in c["note"], "跟上了就不能写「落后」吓人")

        # 快照比数据日**新**是正常的：名称实时、日线要等收盘入库
        store.data_day = lambda: "2026-12-09"
        c = sthist.coverage()
        check(c["stale"] is False, "名称比日线早一天不算落后")
        check("早一天是正常的" in c["note"], "差一天的原因要说出来，否则像少落了一天")

        # 日历取不到：落后是「不确定」，绝不能报成「已跟上」
        # 先进到「确实落后」的状态，否则一进入函数就因 latest >= expect 短路，
        # 日历压根不会被调用，这条断言测的就不是它想测的东西。
        store.data_day = lambda: "2026-12-15"

        def _boom(upto=None):
            raise RuntimeError("交易日历不可用")
        pipeline._market_days = _boom
        c = sthist.coverage()
        check(c["stale"] is None, "日历算不出来时 stale=None（不确定），实际 %r" % c["stale"])
        check("算不出" in c["note"], "要明说算不出缺几天，实际：%s" % c["note"][:40])

        # 取不到数据日：不能凭空判落后
        pipeline._market_days = lambda upto=None: list(CAL)
        store.data_day = lambda: ""
        c = sthist.coverage()
        check(c["stale"] is False, "拿不到数据日时不判落后（宁可不报，不可错报）")
    finally:
        store.data_day, pipeline._market_days = d0, m0
        shutil.rmtree(root, ignore_errors=True)


def test_days_ignores_junk_files():
    """实测踩过：把快照备份成 `_bak_20261210.csv` 放进 data/st，它字典序最大，
    成了「最新快照日」—— latest 变成非日期字符串，「落后」判据被绕过，
    卡片显示「已跟上」，天数还多算一天。编辑器临时文件、写到一半的文件同理。
    """
    root = _use_tmp()
    try:
        _src(_pad([("000002", "*ST海控", True)]))
        sthist.archive(day="2026-12-10", force=True)
        junk = sthist.ST_DIR / "_bak_20261210.csv"
        junk.write_text("code,name,listed\n", encoding="utf-8")
        (sthist.ST_DIR / "tmp_20261211.csv").write_text("x\n", encoding="utf-8")
        check(sthist.days() == ["2026-12-10"],
              "只认 YYYY-MM-DD 的文件名，实际 %r" % (sthist.days(),))
        c = sthist.coverage()
        check(c["latest"] == "2026-12-10", "最新日必须还是真日期，实际 %r" % c["latest"])
        check(c["days"] == 1, "杂文件不许把天数灌水，实际 %d" % c["days"])
        check(c["latest_st"] == 1, "ST 只数照常读得到")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def main():
    print("名称/ST 每日快照")
    root = _use_tmp()
    try:
        for t in (test_archive_and_meta, test_idempotent, test_no_lookahead,
                  test_coverage, test_stale_detection,
                  test_days_ignores_junk_files):
            print("\n[%s]" % t.__name__)
            t()
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print("\n全部通过 6/6")
    return 0


if __name__ == "__main__":
    sys.exit(main())
