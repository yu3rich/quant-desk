# -*- coding: utf-8 -*-
"""行业口径的两件小事：快照日（不是生效日）与「错分有多要紧」的实测。

行业分类补不成 PIT（本地只保留最新一期），所以这里的纪律是：
  1. 把「这是哪天的快照」写出来，别让它悄悄混进历史回放；
  2. 把误差量成一个数字，而不是用「影响有限」四个字糊过去。
"""
import datetime as dt

import numpy as np
import pandas as pd

import industry
import neutral

FAILED = []


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


def test_map_day():
    print("\n[行业快照日]")
    rows = industry.rows()
    if not rows:
        print("  --   本地没有 industry.csv，跳过")
        return
    day = industry.map_day()
    check(len(day) == 10, "快照日是 YYYY-MM-DD：%s" % day)
    try:
        dt.date.fromisoformat(day)
        ok = True
    except Exception:
        ok = False
    check(ok, "快照日是合法日期")
    ups = [str(r.get("updated") or "")[:10] for r in rows]
    ups = [u for u in ups if len(u) == 10]
    check(day in set(ups), "取的是真实出现过的日期，不是算出来的")
    check(day == max(set(ups), key=ups.count), "取众数（整表通常同一天同步，少数行为旧值）")

    df = pd.DataFrame({"code": ["000001", "600519"]})
    out = industry.enrich(df)
    check("ind_day" in out.columns, "enrich 顺带写入 ind_day 列")
    check(set(out["ind_day"]) == {day}, "整列同一个快照日：%s" % set(out["ind_day"]))

    st = industry.status()
    check(st.get("map_day") == day, "status() 里能看到快照日（界面才有东西可显示）")
    age = st.get("age") or {}
    check("cal_days" in age and age["cal_days"] is not None, "附了距今自然日：%s" % age)


def _panel(n_ind=8, per=25, seed=3, sizes=None):
    rng = np.random.default_rng(seed)
    rows = []
    if sizes:
        for i, n in enumerate(sizes):
            for j in range(n):
                rows.append({"code": "%06d" % (i * 1000 + j),
                             "industry": "IND%d" % i,
                             "score": float(rng.normal(0, 1))})
        return pd.DataFrame(rows)
    for i in range(n_ind):
        for j in range(per):
            rows.append({"code": "%06d" % (i * 100 + j),
                         "industry": "IND%d" % i,
                         "score": float(rng.normal(0, 1))})
    return pd.DataFrame(rows)


def test_drift_shape():
    print("\n[错分敏感度：口径与边界]")
    df = _panel()
    d = neutral.drift(df, "score", rates=(0.05, 0.2))
    check(d["ok"] is True, "正常返回 ok")
    check(d["n"] == len(df), "样本数如实：%d" % d["n"])
    check([x["rate"] for x in d["rates"]] == [0.05, 0.2], "按传入的比例逐档算")
    for x in d["rates"]:
        check(x["spearman"] is not None and -1.0 <= x["spearman"] <= 1.0,
              "秩相关在 [-1,1]：%s" % x["spearman"])
        check(0.0 <= x["moved_10"] <= 1.0, "movement 是比例：%s" % x["moved_10"])
        check(x["n_flip"] > 0, "错标数量 >0（不是空跑）：%d" % x["n_flip"])
    check("名次" in d["verdict"] and "%.3f" not in d["verdict"], "结论是人话，不是模板占位：%s" % d["verdict"][:40])


def test_drift_extremes():
    print("\n[错分敏感度：两个极端，以及一个容易读错的数字]")
    df = _panel()
    lo = neutral.drift(df, "score", rates=(0.01,))
    hi = neutral.drift(df, "score", rates=(1.0,))
    check(hi["rates"][0]["moved_10"] > lo["rates"][0]["moved_10"] * 5 + 0.1,
          "名次挪动 >0.1 的占比随错标大幅上升：%s → %s"
          % (lo["rates"][0]["moved_10"], hi["rates"][0]["moved_10"]))
    # 这里刻意把「秩相关依然很高」写成**断言**：intra_rank 本质是 score 的组内分位，
    # 是个单调变换，所以整体秩序天然对标签不敏感。把 0.95 的秩相关当成
    # 「行业错分影响有限」的证据会读错 —— 真正会变的是绝对名次（moved_10）。
    check(hi["worst_spearman"] > 0.90,
          "全部错标时秩相关仍在 0.9 以上（结构决定，不是数据好）：%.4f" % hi["worst_spearman"])
    check(lo["worst_spearman"] >= hi["worst_spearman"],
          "错得越多秩相关只会更低、不会更高：%.4f ≥ %.4f"
          % (lo["worst_spearman"], hi["worst_spearman"]))
    # 分组悬殊时也一样：大行业占主导，整体秩序更稳 —— 说明这个指标不能单独用
    df2 = _panel(sizes=(400, 60, 40, 20, 10, 5, 3))
    hi2 = neutral.drift(df2, "score", rates=(1.0,))
    check(hi2["worst_spearman"] >= hi["worst_spearman"],
          "分组越悬殊，整体秩相关越稳：%.4f ≥ %.4f"
          % (hi2["worst_spearman"], hi["worst_spearman"]))
    check(hi2["rates"][0]["moved_10"] > 0, "但名次照样在动：%s" % hi2["rates"][0]["moved_10"])


def test_drift_guard():
    print("\n[错分敏感度：拒绝瞎算]")
    df = _panel()
    bad = neutral.drift(df.drop(columns=["industry"]), "score")
    check(bad["ok"] is False and "industry" in bad["error"], "缺行业列 → 明确报错：%s" % bad.get("error"))
    tiny = neutral.drift(df.head(10), "score")
    check(tiny["ok"] is False and "不足" in tiny["error"], "样本太少 → 明确报错：%s" % tiny.get("error"))
    d1 = neutral.drift(df, "score", rates=(0.1,), seed=11)
    d2 = neutral.drift(df, "score", rates=(0.1,), seed=11)
    check(d1["worst_spearman"] == d2["worst_spearman"], "同种子可复现（结论不会每次都变）")


if __name__ == "__main__":
    test_map_day()
    test_drift_shape()
    test_drift_extremes()
    test_drift_guard()
    print("\n%s" % ("全部通过" if not FAILED else "失败 %d 项：%s" % (len(FAILED), FAILED)))
    raise SystemExit(1 if FAILED else 0)
