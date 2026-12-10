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


def main():
    print("名称/ST 每日快照")
    root = _use_tmp()
    try:
        for t in (test_archive_and_meta, test_idempotent, test_no_lookahead,
                  test_coverage):
            print("\n[%s]" % t.__name__)
            t()
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print("\n全部通过 4/4")
    return 0


if __name__ == "__main__":
    sys.exit(main())
