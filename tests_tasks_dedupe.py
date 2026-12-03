# -*- coding: utf-8 -*-
"""回归：同一次行情下载不能在 /api/tasks 里报成两条任务。

背景：定时任务每天跑数据链（pipeline），第 6/6 步就是 bulkdata 的行情增量。
两个模块各自都有 running 标志，聚合时各报一条，状态灯悬停里就并排出现
「行情增量」与「增量行情」两条进度条、详情一字不差 —— 看起来像排了两个
更新任务，总进度也被同一段重复加权。

口径：一条真实任务只报一行；流水线在跑哪一段就以它为准（它带「第 i/n 步」），
bulkdata 单独跑（股票池页点「增量更新」）时照旧单独报。
"""
import app as A
import bulkdata
import pipeline

FAILED = []


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


def _tasks():
    with A.app.test_client() as c:
        return (c.get("/api/tasks").get_json() or {}).get("tasks") or []


def _names(tasks):
    return [str(t.get("name") or "") for t in tasks]


def test_pipeline_on_quote_reports_one_task():
    print("\n[流水线跑行情增量时只报一条]")
    saved_run = dict(pipeline.RUN)
    saved_status = bulkdata.status
    try:
        bulkdata.status = lambda: {"ok": True, "ok_count": 320, "running": True,
                                   "done": 2340, "total": 5580,
                                   "ok_n": 320, "skip": 2000, "fail": 20}
        pipeline.RUN.clear()
        pipeline.RUN.update({
            "running": True, "level": "auto", "started": "2026-12-03 08:58:49",
            "step": {"index": 6, "total": 6, "key": "quote", "name": "行情增量",
                     "detail": "2340 / 5580 只 · 成功 320 · 跳过 2000 · 失败 20",
                     "pct": 0.42},
            "steps": [],
        })
        tasks = _tasks()
        names = _names(tasks)
        check(names.count("行情增量") == 1,
              "只应有一条「行情增量」，实际：%s" % names)
        check("增量行情" not in names, "不应再出现词序相反的「增量行情」")
        # 剩下的那条必须是流水线那条：带「第 6 / 6 步」，信息更全
        t = next((x for x in tasks if x.get("name") == "行情增量"), None)
        if t:
            check(t.get("key") == "pipeline", "留下的应是流水线那条（key=pipeline）")
            check("第 6 / 6 步" in str(t.get("detail") or ""),
                  "detail 应带「第 6 / 6 步」，实际：%s" % t.get("detail"))
            # 成功只数取的是 status() 的 ok_count；取错字段会写成「成功 True」
            check("成功 320" in str(t.get("detail") or ""),
                  "detail 应写成功只数 320，实际：%s" % t.get("detail"))
            check("True" not in str(t.get("detail") or ""),
                  "detail 不应出现 True（ok 是接口标志，不是只数）")
            check(abs((t.get("pct") or 0) - 0.42) < 0.01,
                  "pct 应是透传过来的 0.42，实际 %s" % t.get("pct"))
    finally:
        bulkdata.status = saved_status
        pipeline.RUN.clear()
        pipeline.RUN.update(saved_run)


def test_quote_alone_still_reported():
    print("\n[单独跑增量更新时照常报一条]")
    saved_run = dict(pipeline.RUN)
    saved_status = bulkdata.status
    try:
        bulkdata.status = lambda: {"running": True, "done": 1200, "total": 5580,
                                   "ok": 1100, "skip": 80, "fail": 20}
        pipeline.RUN.clear()
        pipeline.RUN.update({"running": False, "step": None, "steps": []})
        tasks = _tasks()
        t = next((x for x in tasks if x.get("key") == "quote"), None)
        check(t is not None, "股票池页点「增量更新」时应有一条 key=quote 的任务")
        if t:
            check(t.get("name") == "行情增量", "任务名应为「行情增量」")
            check(t.get("done") == 1200 and t.get("total") == 5580, "done/total 应原样带出")
    finally:
        bulkdata.status = saved_status
        pipeline.RUN.clear()
        pipeline.RUN.update(saved_run)


def test_pipeline_on_other_step_keeps_both():
    print("\n[流水线跑别的段时两条都在]")
    saved_run = dict(pipeline.RUN)
    saved_status = bulkdata.status
    try:
        # 边界情况：流水线已经走过 quote，bulkdata 还在收尾写库 —— 这确实是两件事
        bulkdata.status = lambda: {"running": True, "done": 5570, "total": 5580,
                                   "ok": 5500, "skip": 50, "fail": 20}
        pipeline.RUN.clear()
        pipeline.RUN.update({
            "running": True, "level": "auto", "started": "2026-12-03 09:10:00",
            "step": {"index": 1, "total": 3, "key": "snapshot", "name": "横截面快照",
                     "detail": "", "pct": None},
            "steps": [],
        })
        names = _names(_tasks())
        check("行情增量" in names and "横截面快照" in names,
              "流水线在跑别的段时，bulkdata 与流水线各报一条，实际：%s" % names)
    finally:
        bulkdata.status = saved_status
        pipeline.RUN.clear()
        pipeline.RUN.update(saved_run)


if __name__ == "__main__":
    test_pipeline_on_quote_reports_one_task()
    test_quote_alone_still_reported()
    test_pipeline_on_other_step_keeps_both()
    if FAILED:
        print("\n失败 %d 项：%s" % (len(FAILED), "；".join(FAILED)))
        raise SystemExit(1)
    print("\n全部通过")
