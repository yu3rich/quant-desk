# -*- coding: utf-8 -*-
"""第 6/7 项回归：重排结果按批次落盘 + 重排前后 TopN 的离线 A/B。

落盘测试用内存 SQLite，不碰真实 quant.db；A/B 用桩件造到期批次，不读行情。
"""
import json
import sqlite3

import review
import store

FAILED = []


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


def test_llm_put_keeps_batch():
    print("\n[重排存档按批次回读，recorded_at 不能丢]")
    mem = sqlite3.connect(":memory:", check_same_thread=False)
    mem.execute("CREATE TABLE pick_llm(as_of TEXT NOT NULL, recorded_at TEXT NOT NULL, "
                "at TEXT, mode TEXT, model TEXT, payload TEXT, "
                "PRIMARY KEY(as_of,recorded_at)) WITHOUT ROWID")
    orig = store.conn
    try:
        store.conn = lambda: mem
        store.llm_put("2026-11-30", "2026-12-01 10:00:00",
                      {"mode": "llm", "model": "m", "rows": [
                          {"code": "600101", "rank": 1, "rank_llm": 2,
                           "llm_score": 80, "score": 0.05, "reason": "x"}]},
                      mode="llm", model="m")
        store.llm_put("2026-11-30", "2026-12-01 11:00:00",
                      {"mode": "local", "rows": [
                          {"code": "600102", "rank": 1, "rank_llm": 1}]},
                      mode="local")
        d = store.llm_get("2026-11-30", "2026-12-01 10:00:00")
        check(bool(d) and d.get("recorded_at") == "2026-12-01 10:00:00",
              "回读带回批次号（前端据此校验，不能为空）")
        check(d["items"][0]["rank"] == 1 and d["items"][0]["score"] == 0.05,
              "原始名次与模型分一起存档，A/B 才比得了")
        # 12-01 之前写入的旧存档：body 里没有 recorded_at，读的时候从列回填
        mem.execute("INSERT INTO pick_llm VALUES(?,?,?,?,?,?)",
                    ("2026-11-29", "2026-11-30 09:00:00", "", "llm", "m",
                     json.dumps({"as_of": "2026-11-29", "items": [
                         {"code": "600101", "rank": 1, "rank_llm": 1}]})))
        old = store.llm_get("2026-11-29", "2026-11-30 09:00:00")
        check(old.get("recorded_at") == "2026-11-30 09:00:00",
              "历史存档也能回读批次号，前端校验不会漏过旧数据")
        lst = store.llm_list(limit=10)
        check(len(lst) == 3 and lst[0]["mode"] == "local", "按批次时间倒序列出")
        check({x["mode"] for x in lst} == {"llm", "local"}, "本地解读也在库里，由 A/B 过滤")
    finally:
        store.conn = orig
        mem.close()


def _items(order):
    """6 只候选：rank 是 1..6，rank_llm 按 order 给的名次。"""
    return [{"code": "60010%d" % i, "rank": i, "score": 0.5 - i * 0.05,
             "rank_llm": order.index(i) + 1, "llm_score": 95 - order.index(i) * 10,
             "reason": "x"} for i in range(1, 7)]


def _run_ab(llm_better=True, n_batches=6):
    """桩件：6 个已到期批次，base_top=[1,2,3]，llm_top 由 order 决定。"""
    order = [5, 6, 1, 2, 3, 4]
    ret = {"60010%d" % i: (3.0 if i in (5, 6) else 1.0) for i in range(1, 7)}
    if not llm_better:
        ret = {"60010%d" % i: (-2.0 if i in (5, 6) else 1.0) for i in range(1, 7)}
    recs = [{"as_of": "2026-%02d-%02d" % (1 + i // 28, 1 + i % 28),
             "recorded_at": "2026-01-%02d 10:00:00" % (i + 1),
             "mode": "llm", "model": "fake",
             "payload": {"items": _items(order)}} for i in range(n_batches)]
    recs.append({"as_of": "2026-01-01", "recorded_at": "local", "mode": "local",
                 "model": "", "payload": {"items": _items(order)}})
    bench = {"BENCH": object()}
    orig = (store.llm_list, review._panel_close, review._bench_panel,
            review._calendar, review._fwd)
    try:
        store.llm_list = lambda limit=50: recs[:limit]
        review._panel_close = lambda codes: {c: object() for c in codes}
        review._bench_panel = lambda limit=800: (bench, 1)
        review._calendar = lambda bench=None: ["2026-01-01"]
        def fake_fwd(panel, date, h, entry_lag=1, cal=None):
            if panel is bench:
                return {"idx": 0.0}, {}
            return {c: ret[c] for c in panel}, {}
        review._fwd = fake_fwd
        return review.rerank_ab(limit=50, topn=3)
    finally:
        (store.llm_list, review._panel_close, review._bench_panel,
         review._calendar, review._fwd) = orig


def test_rerank_ab_positive():
    print("\n[重排更好：delta 为正、判为有效]")
    r = _run_ab(llm_better=True)
    check(r["ok"] and r["rows"] == 6 and r["batches_seen"] == 6,
          "6 批 llm 到期，local 那批被跳过（rows=%s）" % r["rows"])
    s5 = next((x for x in r["summary"] if x["h"] == 5), {})
    check(s5.get("delta", 0) > 0 and s5.get("hit") == 100,
          "T+5 delta=%s / 命中 %s%%" % (s5.get("delta"), s5.get("hit")))
    check(s5.get("verdict", "").startswith("有效"), "判定：%s" % s5.get("verdict"))
    check(s5.get("changed") == 6, "TopN 集合确实被改动的批次数 = 6")
    check(all(b["changed"] for b in r["batches"]), "每批都记录了 changed")


def test_rerank_ab_negative():
    print("\n[重排更差：delta 为负、建议停用]")
    r = _run_ab(llm_better=False)
    s5 = next((x for x in r["summary"] if x["h"] == 5), {})
    check(s5.get("delta", 0) < 0, "T+5 delta=%s" % s5.get("delta"))
    check("无效" in s5.get("verdict", ""), "判定：%s" % s5.get("verdict"))


def test_rerank_ab_small_sample():
    print("\n[样本不足不下结论]")
    r = _run_ab(llm_better=True, n_batches=2)
    s5 = next((x for x in r["summary"] if x["h"] == 5), {})
    check(s5.get("verdict") == "样本不足以下结论", "2 批只报数：%s" % s5.get("verdict"))


def test_rerank_ab_no_data():
    print("\n[没有 llm 批次时优雅返回]")
    orig = store.llm_list
    try:
        store.llm_list = lambda limit=50: [
            {"as_of": "2026-01-01", "recorded_at": "x", "mode": "local",
             "model": "", "payload": {"items": _items([1, 2, 3, 4, 5, 6])}}]
        r = review.rerank_ab(limit=10)
        check(r["ok"] and r["rows"] == 0 and r["batches_seen"] == 0,
              "本地解读不算 AI 判断")
    finally:
        store.llm_list = orig


if __name__ == "__main__":
    test_llm_put_keeps_batch()
    test_rerank_ab_positive()
    test_rerank_ab_negative()
    test_rerank_ab_small_sample()
    test_rerank_ab_no_data()
    print("\n%d 项失败" % len(FAILED))
    for m in FAILED:
        print("  - " + m)
    raise SystemExit(1 if FAILED else 0)
