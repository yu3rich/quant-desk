# -*- coding: utf-8 -*-
"""
QuantDesk 选股框架 · T+N 后验闭环

两件事：
  1) scorecard()：把「当前这套打分逻辑」放回历史每一期重放一遍，看 T+5/10/20 的真实结果
     —— 用本地缓存日线自己算前瞻收益，不依赖任何外部评估服务
  2) track_record()：把每次真实选股落盘的候选（store.picks）在到期后回看

口径（写进界面，避免误读）：
  - 收益 = T 日收盘打分 → T+1 收盘等权建仓 → 第 N 个交易日收盘（本地缓存后复权）
  - 结算四条规则（对齐 TradingAgents settlement 的严谨性）：
      1. 建仓在 T 之后第一个交易日收盘；该日停牌买不到 → 不计入（no_entry）
      2. 必须走满 h 个交易日才结算；不足 → pending，不算半截收益
      3. 停牌日无 bar → 按目标日之前最后一根 bar 的收盘价 mark-to-last（不偷看复牌价）
      4. 退市 → 用末根 bar 结算并标 delisted（这部分亏损必须留在样本里，否则就是幸存者偏差）
  - 超额 = TopN 等权平均收益 − 同一天「同期参与评估股票」的等权平均收益
  - 行业超额 = TopN 等权平均收益 − 同一天「同行业可评估股票」的等权平均收益
  - 幸存者偏差：股票池按 listing.as_of 过滤，历史上已退市的票只要本地有行情就参与回放
  - 胜率 = TopN 中收益 > 0 的比例；跑赢率 = 收益高于同日全样本均值的比例
  - 样本期数不足时只报数不下结论
"""
from __future__ import annotations

import datetime as dt
import json
import os
import threading
import time
from pathlib import Path

import numpy as np
import pandas as pd

import bench
import listing
import screener
import stattest
import store

from paths import BASE, DATA
HORIZONS = (5, 10, 20)
MAX_ENTRY_GAP = 10          # 建仓日停牌超过这么多个交易日，视为买不到

try:
    import industry as _industry
    IND_MAP: dict[str, str] = _industry.load_map()
except Exception:
    IND_MAP = {}


def _ind_bench(fwd: dict[str, float], picks: pd.DataFrame) -> float | None:
    """入选股票所属行业的当日等权收益均值（每个行业先算均值，再对入选行业取平均）。"""
    if not IND_MAP or "industry" not in picks.columns:
        return None
    by_ind: dict[str, list[float]] = {}
    for code, r in fwd.items():
        ind = IND_MAP.get(str(code).zfill(6))
        if ind:
            by_ind.setdefault(ind, []).append(r)
    vals = []
    for ind in picks["industry"].astype(str).unique():
        if ind and ind in by_ind:
            vals.append(float(np.mean(by_ind[ind])))
    return float(np.mean(vals)) if vals else None


def _panel(codes: list[str], as_of: str | None = None) -> dict:
    """一次性读入所有缓存股票的特征与收盘价，按日期建索引，供逐期重放。"""
    panel = {}
    for code in codes:
        d = screener.load_history(code, as_of)
        if d is None or len(d) < 100:
            continue
        f = screener.feature_frame(d)
        f = f.dropna(subset=["mom20", "vol20"])
        if f.empty:
            continue
        f = f.reset_index(drop=True)
        f["_i"] = range(len(f))                 # 该股在自身序列中的位置 → 用于算 T+h
        # 成交额留一列：walk-forward 要按「成交额分组」看超额是否只来自小票，
        # 再回读一次全量日线太贵，特征矩阵里顺手带上（按日期对齐，别用位置对齐：
        # dropna 之后行数会变，位置对齐会整体错位）。
        _amap = dict(zip(d["date"].astype(str).str.slice(0, 10),
                         pd.to_numeric(d["amount"], errors="coerce")))
        f["_amount"] = f["date"].astype(str).str.slice(0, 10).map(_amap)
        # 建仓日涨停 → 真实账户未必买得到。回放仍按收盘价成交（改口径会让
        # 之前所有结论不可比），但笔数要报出来，别让人以为每笔都真能买到。
        if "pct" in d.columns:
            _pmap = dict(zip(d["date"].astype(str).str.slice(0, 10),
                             pd.to_numeric(d["pct"], errors="coerce")))
            f["_pct"] = f["date"].astype(str).str.slice(0, 10).map(_pmap)
        panel[code] = f
    return panel


def _score_rows(df: pd.DataFrame) -> tuple[pd.Series, str]:
    """优先用已训练模型打分；未训练则用可复现的方向加权基准分。"""
    try:
        import mlmodel
        pred = mlmodel.predict_frame(df)
        if pred is not None:
            return pd.Series(pred, index=df.index), mlmodel._meta().get("engine", "lightgbm")
    except Exception:
        pass
    return screener.base_scores(df), "baseline"


_LOG_CACHE = {"key": None, "data": None}


def _latest_day() -> str:
    """行情缓存的数据日（多数股票到齐的那天）；取不到才退回读单只票尾部。"""
    try:
        d = store.data_day()
        if d:
            return d
    except Exception:
        pass
    try:
        import histcache
        return (histcache.last_bar("600000") or {}).get("date", "")[:10]
    except Exception:
        return ""


def _panel_close(codes: list[str], n: int = 700) -> dict:
    """只带 date/close 的轻量面板。

    选股记录只需要「某日收盘 → 之后第 h 日收盘」的比值，不需要 24 个因子；
    旧版复用 _panel 会把每只股票的特征矩阵都算一遍（20 ms/只，200 只 4 秒），
    而这里读 CSV 尾部就够，0.3 ms/只。
    """
    import histcache
    got = histcache.bulk_ohlcv(codes, n, workers=6)
    out = {}
    for c in codes:
        a = got.get(c)
        if not a or len(a["c"]) < 2:
            continue
        out[c] = pd.DataFrame({"date": list(a["date"]), "close": a["c"]})
    return out


_BENCH = {"key": None, "panel": {}, "n": 0, "cal": []}


def _bench_panel(limit: int = 800) -> tuple[dict, int]:
    """全市场等权基准用的宽基面板（等间隔抽样约 800 只）。

    落盘记录只有几十只候选，若拿「候选自己」当基准算超额，等于自己跟自己比，
    永远接近 0。基准必须来自候选之外的全市场横截面；启动时建一次、按最新行情日缓存。
    """
    key = (_latest_day(), int(limit))
    if _BENCH["key"] == key and _BENCH["panel"]:
        return _BENCH["panel"], int(_BENCH["n"])
    codes = screener.resolve_scope("cached", limit)
    panel = _panel_close(codes)
    cal = sorted({d for f in panel.values() for d in f["date"]})
    _BENCH.update(key=key, panel=panel, n=len(panel), cal=cal)
    return panel, len(panel)


def _calendar(bench: dict | None = None) -> list[str]:
    """交易日历：用基准面板的日期并集，而不是各股日期交集。

    交集口径在引入退市股后会塌掉——2009 年退市的票没有 2024 年的 bar，
    交集直接变成空集，回放窗口会莫名其妙退到十几年前。并集取尾部才是对的。
    """
    if _BENCH.get("cal"):
        return list(_BENCH["cal"])
    src = bench if bench is not None else _BENCH.get("panel") or {}
    return sorted({d for f in src.values() for d in f["date"]})


def _dates_np(f: pd.DataFrame) -> np.ndarray:
    a = f.attrs.get("_dn")
    if a is None:
        a = f["date"].astype(str).str.slice(0, 10).to_numpy(dtype="U10")
        f.attrs["_dn"] = a
    return a


def _cal_pos(cal: list[str], date: str) -> int:
    """日期 → 日历下标；找不到返回 -1（停牌日/非交易日不该出现在重放里）。"""
    i = int(np.searchsorted(np.asarray(cal, dtype="U10"), str(date)[:10], "left"))
    if i < len(cal) and cal[i] == str(date)[:10]:
        return i
    return -1


def _fwd(panel: dict, date: str, h: int, entry_lag: int = 1,
         cal: list[str] | None = None) -> tuple[dict[str, float], dict]:
    """某一天选出的股票，按 T+entry_lag 收盘建仓、持有 h 个交易日的收益（%）。

    与训练标签保持一致：T 日收盘后才打分，最早只能 T+1 收盘成交；
    从 T 日收盘直接算会把买不到的 T→T+1 隔夜跳空算成收益。

    返回 (code → 收益%, 统计)。统计里分开记：
      pending   窗口还没走完（数据不够），不写半截结果
      no_entry  建仓日停牌且 10 个交易日内没复牌，买不到
      suspended 目标日停牌，按最后一根 bar 估值
      delisted  目标日之前已退市，用末根 bar 结算（不能剔除，否则重演幸存者偏差）
    """
    d0 = str(date)[:10]
    stat = {"pending": 0, "no_entry": 0, "suspended": 0, "delisted": 0}
    out: dict[str, float] = {}
    cal = cal or _calendar()
    pos = _cal_pos(cal, d0)
    if pos < 0 or pos + entry_lag + h >= len(cal):
        stat["pending"] = len(panel)
        return out, stat
    entry_date = cal[pos + entry_lag]
    target_date = cal[pos + entry_lag + h]

    for code, f in panel.items():
        dates = _dates_np(f)
        i = int(np.searchsorted(dates, entry_date, "left"))
        if i >= len(dates):
            stat["no_entry"] += 1
            continue
        if dates[i] != entry_date:
            # 建仓日停牌：往后找复牌首日，隔太久就当买不到（真实组合也建不了仓）
            gap = _cal_pos(cal, str(dates[i]))
            if gap < 0 or gap - (pos + entry_lag) > MAX_ENTRY_GAP:
                stat["no_entry"] += 1
                continue
        j = int(np.searchsorted(dates, target_date, "right")) - 1
        if j < i:
            stat["pending"] += 1
            continue
        if "_pct" in f.columns:
            try:
                # 9.75 是主板涨停 10% 减掉四舍五入的容差；ST(5%) 与创业/北交(20%/30%)
                # 会漏计，所以这里只报「疑似涨停」，用来提示回放偏乐观，不参与任何计算。
                if float(f["_pct"].iloc[i]) >= 9.75:
                    stat["limit_up_entry"] = stat.get("limit_up_entry", 0) + 1
            except (TypeError, ValueError):
                pass
        c0 = float(f["close"].iloc[i])
        c1 = float(f["close"].iloc[j])
        if not (c0 > 0 and c1 > 0):
            stat["pending"] += 1
            continue
        exit_date = str(dates[j])
        if exit_date != target_date:
            od = str(listing.info(code).get("out_date") or "")[:10]
            if od and exit_date >= od:
                stat["delisted"] += 1
            else:
                stat["suspended"] += 1
        out[code] = (c1 / c0 - 1) * 100
    return out, stat


def _agg(rows: list[dict], horizons=HORIZONS) -> list[dict]:
    """把逐期明细聚合成每个 horizon 的一张表。"""
    out = []
    for h in horizons:
        rets, excs, inds, wins, beats, per_period = [], [], [], [], [], []
        for r in rows:
            v = r.get("h%d" % h)
            if not v or v.get("ret") is None:
                continue
            rets.append(v["ret"])
            excs.append(v["excess"])
            if v.get("ind_excess") is not None:
                inds.append(v["ind_excess"])
            wins.append(1 if v["ret"] > 0 else 0)
            beats.append(1 if v["excess"] > 0 else 0)
            per_period.append(v["ret"])
        n = len(rets)
        out.append({
            "h": h, "periods": n,
            "picks": int(sum(len(r.get("codes") or []) for r in rows if r.get("h%d" % h))),
            "avg_ret": round(float(np.mean(rets)), 3) if n else None,
            "avg_excess": round(float(np.mean(excs)), 3) if n else None,
            "avg_ind_excess": round(float(np.mean(inds)), 3) if inds else None,
            "ind_periods": len(inds),
            "win_rate": round(float(np.mean(wins)) * 100, 1) if n else None,
            "beat_rate": round(float(np.mean(beats)) * 100, 1) if n else None,
            "best": round(float(np.max(per_period)), 2) if n else None,
            "worst": round(float(np.min(per_period)), 2) if n else None,
            "cum": round(float(np.sum(rets)), 2) if n else None,
        })
    return out


# --------------------------------------------------------------------------
# 归因：回答「哪一类票在亏」
# --------------------------------------------------------------------------

_GROUPS = 5          # 分位组数（五分位）


def _qcut_labels(vals: pd.Series, groups: int = _GROUPS) -> pd.Series:
    """截面分位标签。用 labels=False 再自己映射，避免 duplicates='drop' 时
    分箱数少于 labels 长度直接抛异常（小样本横截面很容易踩到）。"""
    try:
        b = pd.qcut(vals, groups, labels=False, duplicates="drop")
        return pd.Series([None if pd.isna(x) else "Q%d" % (int(x) + 1) for x in b],
                         index=vals.index, dtype=object)
    except Exception:
        return pd.Series([None] * len(vals), index=vals.index, dtype=object)


def _group_stat(items: list[dict], key: str, groups: int = _GROUPS) -> list[dict]:
    """按某一维度分组统计收益与超额。

    items 里每条是 {date, ret, excess, <key>}。数值维度按每期截面分位切组
    （而不是全样本切），否则牛熊不同阶段的绝对值不可比。
    """
    if not items:
        return []
    df = pd.DataFrame(items)
    if key not in df.columns:
        return []
    cats = []
    if pd.api.types.is_numeric_dtype(df[key]):
        df["_g"] = None
        for _, sub in df.groupby("date"):
            v = pd.to_numeric(sub[key], errors="coerce")
            ok = v.notna()
            # 每期只有 TopN 只（默认 10），门槛设成 5 组×3 会永远不达标；
            # 只要够切 5 组就切，组内样本少时看 n 列自己判断可信度。
            if ok.sum() < max(groups, 8):
                continue
            df.loc[sub.index[ok], "_g"] = _qcut_labels(v[ok], groups)
        cats = [f"Q{i + 1}" for i in range(groups)]
    else:
        df["_g"] = df[key].astype(str).replace({"": "未分类", "nan": "未分类",
                                                "None": "未分类"})
        cats = [x for x in df["_g"].value_counts().index[:12]]
    rows = []
    for g in cats:
        sub = df[df["_g"] == g]
        if sub.empty:
            continue
        r = sub["ret"].astype(float)
        e = sub["excess"].astype(float)
        rows.append({"key": str(g), "n": int(len(sub)),
                     "avg_ret": round(float(r.mean()), 3),
                     "avg_excess": round(float(e.mean()), 3),
                     "win": round(float((r > 0).mean()) * 100, 1)})
    return rows


def _attribute(items: list[dict], dims: dict[str, str]) -> dict:
    """items: [{date, ret, excess, industry, vol20, turnover, mom20, close, stage, llm}]"""
    out = {}
    for k, label in dims.items():
        rows = _group_stat(items, k)
        if rows:
            out[k] = {"label": label, "rows": rows}
    return out


ATTR_DIMS = {
    "industry": "行业",
    "vol20": "20日波动（五分位）",
    "turnover": "换手率（五分位）",
    "mom20": "20日动量（五分位）",
    "close": "股价（五分位）",
    "stage": "漏斗层（被哪层淘汰）",
    "llm": "LLM 裁决",
}


FUNNEL_LAYERS = [("quality", "数据完整性"), ("st", "ST 与退市"),
                 ("extreme", "极端风险"), ("liquidity", "流动性"), ("trend", "趋势")]


def _survivors(df: pd.DataFrame, key: str, cfg: dict | None) -> set[str]:
    """只开第 key 层，返回通过该层之后仍在的代码集合。

    funnel 是纯函数，代价只是几次布尔运算，所以定位「谁被哪层淘汰」
    直接逐层跑一遍最省事，也不用改动线上链路的返回结构。
    """
    c = {**screener.FUNNEL_DEFAULT, **(cfg or {})}
    for k, _ in FUNNEL_LAYERS:
        c[k] = False
    c[key] = True
    try:
        kept, _ = screener.funnel(df, c)
        return set(kept["code"].astype(str))
    except Exception:
        return set(df["code"].astype(str))


def funnel_check(days: int = 60, step: int = 5, horizons=(5, 10), limit: int = 300,
                 cfg: dict | None = None) -> dict:
    """被漏斗淘汰的票，事后是不是反而涨得好？

    只读缓存、不改线上链路：同一批横截面上逐层定位淘汰归属，
    再把「各层淘汰组」与「保留组」的 T+N 收益放在一起比。
    如果某层淘汰组长期跑赢保留组，说明那层的阈值在误杀。
    """
    days = max(10, min(int(days), 250))
    step = max(1, min(int(step), 20))
    pool = _replay_pool(limit)
    if not pool:
        return {"ok": False, "error": "没有本地行情缓存"}
    panel = _panel(pool)
    bench, bench_n = _bench_panel()
    cal = _calendar(bench)
    if len(cal) < max(horizons) + 10:
        return {"ok": False, "error": "缓存历史太短，无法比较"}
    usable = cal[:-(max(horizons) + 1)]
    marks = usable[-days:] if len(usable) > days else usable
    marks = marks[::step] if step > 1 else marks

    buckets: dict[str, list[dict]] = {}
    for date in marks:
        recs = []
        for code, f in panel.items():
            if not listing.alive(code, date):
                continue
            hit = f.index[f["date"] == date]
            if len(hit) == 0:
                continue
            rec = f.iloc[int(hit[0])].to_dict()
            rec["code"] = code
            recs.append(rec)
        if len(recs) < 20:
            continue
        df = pd.DataFrame(recs)
        df["code"] = df["code"].astype(str)
        stage_of: dict[str, str] = {}
        survivors = set(df["code"])
        for key, name in FUNNEL_LAYERS:
            if not df["code"].isin(survivors).any():
                break
            keep = _survivors(df[df["code"].isin(survivors)], key, cfg)
            for c in survivors - keep:
                stage_of.setdefault(c, name)
            survivors &= keep
        for c in survivors:
            stage_of[c] = "保留（可进入排序）"

        for h in horizons:
            fwd, _s1 = _fwd(panel, date, h, cal=cal)
            bfwd, _s2 = _fwd(bench, date, h, cal=cal)
            if not fwd or not bfwd:
                continue
            uni = float(np.mean(list(bfwd.values())))
            for code, ret in fwd.items():
                if code not in stage_of:
                    continue
                buckets.setdefault(stage_of[code], []).append(
                    {"date": date, "ret": ret, "excess": ret - uni, "h": h})
    rows = []
    for stage, items in buckets.items():
        for h in horizons:
            sub = [x for x in items if x["h"] == h]
            if not sub:
                continue
            r = [x["ret"] for x in sub]
            e = [x["excess"] for x in sub]
            rows.append({"stage": stage, "h": h, "n": len(sub),
                         "avg_ret": round(float(np.mean(r)), 3),
                         "avg_excess": round(float(np.mean(e)), 3),
                         "win": round(float(np.mean([1 if x > 0 else 0 for x in r])) * 100, 1)})
    order = ["保留（可进入排序）"] + [n for _, n in FUNNEL_LAYERS]
    rows.sort(key=lambda x: (x["h"], order.index(x["stage"]) if x["stage"] in order else 99))
    return {"ok": True, "rows": rows, "periods": len(marks), "pool": len(panel),
            "bench_n": int(bench_n),
            "note": "按「被哪一层淘汰」分组看事后 T+N 收益；若某层淘汰组长期跑赢保留组，"
                    "说明该层阈值可能在误杀，应放宽。淘汰归属按层序优先（先被淘汰的归先那层）。"}


def replay_curve(days: int = 120, step: int = 1, topn: int = 20, hold: int = 10,
                 pool: int = 300, slippage_bp: float = 5.0,
                 cfg: dict | None = None) -> dict:
    """用当前模型在历史截面上回放 TopN 等权组合，对照宽基指数。

    这是 **in-sample 回放**：模型训练时见过这些日期，结果只能当「乐观上限」，
    用来回答「连乐观上限都跑不赢，就别做了」，不能当样本外证据。
    真正的样本外要按年滚动重训（P0-2）。

    口径与 track_record 一致：T 日收盘打分 → T+1 收盘建仓 → 持有 hold 个交易日；
    每天把「仍在持有期内的各期持仓」等权合并，权重变动计换手并扣成本。
    """
    days = max(20, min(int(days), 250))
    step = max(1, min(int(step), 20))
    topn = max(1, min(int(topn), 50))
    hold = max(1, min(int(hold), 40))
    pool = max(50, min(int(pool), 800))
    slip = max(0.0, float(slippage_bp))

    codes = _replay_pool(pool)
    panel = _panel(codes)
    if len(panel) < 30:
        return {"ok": False, "error": "本地行情覆盖不足（有效个股 %d 只），先更新行情" % len(panel)}
    # 日历来自基准面板的日期并集；先建一次，否则 _calendar() 是空列表
    bpanel, _bn = _bench_panel()
    cal = _calendar(bpanel)
    if len(cal) < hold + 30:
        return {"ok": False, "error": "交易日历太短，无法回放"}

    usable = cal[:-(hold + 2)]
    marks = usable[-days:] if len(usable) > days else usable
    marks = marks[::step]

    # 1) 逐期选股：漏斗保留 → 当前模型/基准分排序 → TopN
    picks_by_day: dict[str, list[str]] = {}
    engine = "baseline"
    relaxed = 0
    fcfg = {**screener.FUNNEL_DEFAULT, **(cfg or {})}
    for date in marks:
        recs = []
        for code, f in panel.items():
            if not listing.alive(code, date):
                continue
            dn = _dates_np(f)
            i = int(np.searchsorted(dn, date))
            if i >= len(dn) or dn[i] != date:
                continue
            rec = f.iloc[i].to_dict()
            rec["code"] = code
            recs.append(rec)
        if len(recs) < max(30, topn * 2):
            continue
        df = pd.DataFrame(recs)
        df["code"] = df["code"].astype(str)
        try:
            kept, _ = screener.funnel(df, fcfg)
            survivors = set(kept["code"].astype(str))
        except Exception:
            survivors = set(df["code"])
        sub = df[df["code"].isin(survivors)]
        if len(sub) < topn:
            # 漏斗当天太严（如极端风险层全灭）时退回打分全集，避免组合空仓失真
            sub = df
            relaxed += 1
        scores, eng = _score_rows(sub)
        engine = eng or engine
        arr = np.asarray(scores, dtype=float)
        order = np.argsort(-np.nan_to_num(arr, nan=-1e9))
        top = sub["code"].to_numpy()[order[:topn]].tolist()
        if top:
            picks_by_day[date] = top

    if len(picks_by_day) < 10:
        return {"ok": False, "error": "可回放的截面太少（%d 期），拉长区间或减小步长"
                % len(picks_by_day)}

    # 2) 每期持仓铺到持有期内的每一天（等权合并，权重和归一）
    pos_of = {d: i for i, d in enumerate(cal)}
    weight_by_day: dict[str, dict[str, float]] = {}
    for date, cs in picks_by_day.items():
        p = pos_of.get(date)
        if p is None:
            continue
        per = 1.0 / float(hold) / float(len(cs))
        for k in range(1, hold + 1):
            if p + k >= len(cal):
                break
            w = weight_by_day.setdefault(cal[p + k], {})
            for c in cs:
                w[c] = w.get(c, 0.0) + per
    for w in weight_by_day.values():
        s = sum(w.values())
        if s > 0:
            for c in list(w):
                w[c] /= s

    # 3) 日频收益：持仓票 close 日变动加权；换手 = 权重变动绝对值 / 2
    close_map = {}
    for code, f in panel.items():
        close_map[code] = (f["date"].astype(str).str.slice(0, 10).to_numpy(dtype="U10"),
                           pd.to_numeric(f["close"], errors="coerce").to_numpy(dtype=float))
    _px_cache: dict[tuple[str, str], float | None] = {}

    def _px(code: str, day: str):
        key = (code, day)
        if key in _px_cache:
            return _px_cache[key]
        a = close_map.get(code)
        val = None
        if a is not None:
            dn, cl = a
            i = int(np.searchsorted(dn, day))
            if i < len(dn) and dn[i] == day and cl[i] > 0:
                val = float(cl[i])
        _px_cache[key] = val
        return val

    bcode, bname = bench.INDEXES[0]
    bret = bench.daily_returns(bcode)
    if not bret:
        bench.ensure()
        bret = bench.daily_returns(bcode)
    if not bret:
        return {"ok": False, "error": "指数基准缺失，且自动同步失败（检查网络或 baostock）"}

    # 全收益基准：与组合的后复权收益同口径（两边都含分红再投资）。
    # 价格指数不含分红，直接相减会把股息算成选股能力，偏差量级 2~3pp/年。
    # 没同步过就返回空 dict，下面整块跳过 —— 绝不拿价格指数顶替，那正是要修的问题。
    bret_tr = bench.tr_daily_returns(bcode)
    if not bret_tr:
        try:
            bench.tr_ensure()
            bret_tr = bench.tr_daily_returns(bcode)
        except Exception:                      # noqa: BLE001 - 拉不到就不给，不抛
            bret_tr = {}

    ds: list[str] = []
    rs: list[float] = []
    # 建仓日涨停 → 真实账户未必买得到。回放仍按收盘价成交（改口径会让历史
    # 结论全部漂移），但笔数必须报出来，否则「回测能赚」里混着买不到的仓位。
    pct_at: dict[str, dict[str, float]] = {}
    for c, f in panel.items():
        if "_pct" in f.columns:
            pct_at[c] = dict(zip(f["date"].astype(str).str.slice(0, 10), f["_pct"]))
    limit_up_entry = 0
    seen_entry: set[str] = set()

    bs: list[float] = []
    # 全收益基准按日对齐 bs，**缺日记 None 而不是跳过这一天**：
    # 两个基准的样本天数一旦不同，两条净值曲线就没法在同一张图上比，
    # 而「比一比差多少」正是这个字段存在的全部理由。
    bs_tr: list[float | None] = []
    ts: list[float] = []
    ew: list[float] = []          # 同池等权：把「风格」从「选股」里剥出来
    prev: dict[str, float] = {}
    for d in sorted(weight_by_day):
        i = pos_of.get(d)
        if i is None or i <= 0:
            continue
        b = bret.get(d)
        if b is None:
            continue
        dprev = cal[i - 1]
        w = weight_by_day[d]
        num = den = 0.0
        for c, wc in w.items():
            p1, p0 = _px(c, d), _px(c, dprev)
            if p1 is None or p0 is None:
                continue
            if c not in seen_entry:
                seen_entry.add(c)
                try:
                    if float((pct_at.get(c) or {}).get(d) or 0.0) >= 9.75:
                        limit_up_entry += 1
                except (TypeError, ValueError):
                    pass
            num += wc * (p1 / p0 - 1.0)
            den += wc
        if den <= 0:
            continue
        pool_rets = []
        for c in panel:
            p1, p0 = _px(c, d), _px(c, dprev)
            if p1 is not None and p0 is not None:
                pool_rets.append(p1 / p0 - 1.0)
        allc = set(w) | set(prev)
        turn = 0.5 * sum(abs(w.get(c, 0.0) - prev.get(c, 0.0)) for c in allc)
        ds.append(d)
        rs.append(num / den)
        bs.append(float(b))
        bs_tr.append(bret_tr.get(d))
        ts.append(turn)
        ew.append(float(np.mean(pool_rets)) if pool_rets else 0.0)
        prev = w

    if len(ds) < 20:
        return {"ok": False, "error": "有效交易日不足（%d 天），无法计算年化指标" % len(ds)}

    # 逐期事件超额（与 track_record 同口径）：核对「组合净值」是不是被 10 期重叠
    # 平滑、换手成本吃掉了 TopN 本身的超额。两套口径符号不一致时，先查构造再下结论。
    events = []
    for d, cs in picks_by_day.items():
        p = pos_of.get(d)
        if p is None or p + 1 + hold >= len(cal):
            continue
        d0, d1 = cal[p + 1], cal[p + 1 + hold]
        vals = []
        for c in cs:
            a0, a1 = _px(c, d0), _px(c, d1)
            if a0 and a1:
                vals.append(a1 / a0 - 1.0)
        pool_vals = []
        for c in panel:
            a0, a1 = _px(c, d0), _px(c, d1)
            if a0 and a1:
                pool_vals.append(a1 / a0 - 1.0)
        if vals and pool_vals:
            events.append({"date": d,
                           "ret": round(float(np.mean(vals)) * 100, 3),
                           "ew": round(float(np.mean(pool_vals)) * 100, 3),
                           "excess": round((float(np.mean(vals)) - float(np.mean(pool_vals))) * 100, 3)})

    net = [r - bench.period_cost(t, slip) for r, t in zip(rs, ts)]
    nav = np.cumprod(1.0 + np.asarray(net, dtype=float))
    bnav = np.cumprod(1.0 + np.asarray(bs, dtype=float))
    enav = np.cumprod(1.0 + np.asarray(ew, dtype=float))

    # 全收益基准只在它真正有数据的那段上算，**不在缺数据的日子填 0**。
    # 中证官网的全收益序列只回溯到 2023-08-27，比本地 index_bars 短；
    # 若把前面填成平的，年化会被系统性拉低，看起来像「换口径后基准变差了」——
    # 那是数据缺口造成的假象，不是真实差异。
    i_tr = next((i for i, x in enumerate(bs_tr) if x is not None), None)
    tr_from = ds[i_tr] if i_tr is not None else None
    tr_gap = sum(1 for x in bs_tr[i_tr:] if x is None) if i_tr is not None else 0
    bnav_tr: list[float | None] = [None] * len(ds)
    if i_tr is not None:
        cur = float(bnav[i_tr - 1]) if i_tr > 0 else 1.0
        for i in range(i_tr, len(ds)):
            r = bs_tr[i]
            if r is not None:
                cur *= (1.0 + float(r))
            bnav_tr[i] = cur

    curve = [{"date": d,
              "nav": round(float(nav[i]) * 100, 2),
              "bench": round(float(bnav[i]) * 100, 2),
              "bench_tr": (round(bnav_tr[i] * 100, 2)
                           if bnav_tr[i] is not None else None),
              "ew": round(float(enav[i]) * 100, 2),
              "excess": round(float(nav[i] / enav[i]) * 100, 2)}
             for i, d in enumerate(ds)]

    m = bench.metrics(net, bs)
    m_ew = bench.metrics(net, ew)
    gross_ann = bench.annual(rs)
    bench_ann = (m.get("bench_ann") or 0.0) / 100.0
    ew_ann = (m_ew.get("bench_ann") or 0.0) / 100.0

    # 同口径的对照：组合净收益（含分红）对全收益指数（含分红）。
    # 这一段要么给出完整的一份指标，要么整块缺席 —— 不允许「有 bench_tr 字段
    # 但 metrics_tr 是价格指数算的」这种半拉子状态，那比不显示更误导。
    m_tr = None
    be_tr = None
    if i_tr is not None and len(ds) - i_tr >= 20:
        seg_tr = [0.0 if x is None else float(x) for x in bs_tr[i_tr:]]
        m_tr = bench.metrics(net[i_tr:], seg_tr)
        tr_ann = (m_tr.get("bench_ann") or 0.0) / 100.0
        be_tr = bench.breakeven_slippage(rs[i_tr:], ts[i_tr:], tr_ann)
    tr_meta = {
        "available": bool(m_tr),
        "code": bench.tr_code_of(bcode),
        "name": next((n for c, n, _p in bench.TR_INDEXES
                      if _p == bcode), ""),
        "from": tr_from,
        "gap_days": tr_gap,
        # 两个基准的年化差：这就是「股息被算成选股能力」的量化值。
        # 界面上不写这段，读者只会看到两条几乎重合的线，以为换口径无所谓。
        "diff_pp_ann": (round((m_tr.get("bench_ann") or 0.0)
                              - (m.get("bench_ann") or 0.0), 2)
                        if m_tr else None),
    }
    return {
        "ok": True,
        "in_sample": True,
        "note": "in-sample 回放：模型训练时见过这些日期，结果只能当乐观上限，不是样本外证据。",
        "engine": engine,
        "periods": len(picks_by_day),
        "days": len(ds),
        "pool": len(panel),
        "relaxed": relaxed,
        "bench": {"code": bcode, "name": bname, "source": "index", "tr": tr_meta},
        "metrics": m,
        "metrics_tr": m_tr,
        "metrics_ew": m_ew,
        "curve": curve,
        "cost": {
            "slippage_bp": slip,
            "gross_ann": round(gross_ann * 100, 2) if gross_ann is not None else None,
            "avg_turnover": round(float(np.mean(ts)) * 100, 1),
            # 把**实际换手**塞进网格：原来只有 30/60/100% 三档假设，
            # 读者得自己插值猜策略落在哪一格，而结论对这件事非常敏感。
            "grid": bench.cost_grid(gross_ann if gross_ann is not None else 0.0, hold,
                                    actual_turnover=float(np.mean(ts)),
                                    actual_slip=slip),
            "breakeven_bp": bench.breakeven_slippage(rs, ts, ew_ann),
            "breakeven_bp_index": bench.breakeven_slippage(rs, ts, bench_ann),
            # 换到全收益口径后，超额变小、盈亏平衡滑点跟着变小：
            # 同一个策略在「价格指数」下能扛 30bp，在全收益下可能只扛 18bp。
            "breakeven_bp_index_tr": be_tr,
            "hold": hold,
        },
        # 建仓日涨停、真实账户未必买得到的笔数（只提示，不参与任何计算）
        "filtered_count": limit_up_entry,
        "events": events[-30:],
        "event_avg_excess": (round(float(np.mean([x["excess"] for x in events])), 3)
                             if events else None),
        "event_win_rate": (round(float(np.mean([1 if x["excess"] > 0 else 0 for x in events])) * 100, 1)
                           if events else None),
        "picks": [{"date": d, "n": len(cs), "codes": cs[:5]}
                  for d, cs in sorted(picks_by_day.items())[-10:]],
    }


def _replay_pool(limit: int = 200, include_delisted: bool = True) -> list[str]:
    """回放用的股票池 —— 统一走 screener.pit_pool()。

    旧口径走 resolve_scope("cached")，用「当前全 A 名单」过滤缓存，把所有历史上退市的票
    直接排除，这就是幸存者偏差。现在训练集（build_dataset scope=pit）、回放（这里）、
    因子研究三条链路共用同一个池子，IC 与净值曲线才能互相印证。
    """
    return screener.pit_pool(limit, include_delisted)


def scorecard(days: int = 60, step: int = 5, topn: int = 10,
              horizons=HORIZONS, limit: int = 200) -> dict:
    """历史重放：每 step 个交易日取一期，用当前打分逻辑选 TopN，回看 T+N。"""
    days = max(10, min(int(days), 400))
    step = max(1, min(int(step), 30))
    topn = max(1, min(int(topn), 50))
    codes = _replay_pool(limit)
    if not codes:
        return {"ok": False, "error": "没有本地行情缓存，无法做后验回看"}
    panel = _panel(codes)
    if len(panel) < 5:
        return {"ok": False, "error": "可评估股票不足（<5 只），请先预热更多行情"}
    # 超额必须对「候选之外」的宽基算，否则 200 只重放样本里挑 Top10，
    # 基准会随打分口径一起漂移，超额天然接近 0。这里复用全市场等权面板。
    bench, bench_n = _bench_panel()
    cal = _calendar(bench)
    maxh = max(horizons) + 1
    if len(cal) < maxh + 10:
        return {"ok": False, "error": "可回看的交易日不足，请预热更长历史"}
    usable = cal[:-maxh]                      # 末尾留够 T+1+h
    marks = usable[-days:] if len(usable) > days else usable
    marks = marks[::step] if step > 1 else marks
    if not marks:
        return {"ok": False, "error": "可回看的交易日不足，请预热更长历史"}

    rows, engine = [], "baseline"
    dim_items: dict[int, list[dict]] = {h: [] for h in horizons}
    delisted_hit: set[str] = set()
    pending = 0
    limit_up_entry = 0          # 建仓日疑似涨停的笔数（真实账户未必买得到）
    for date in marks:
        recs = []
        for code, f in panel.items():
            if not listing.alive(code, date):
                continue
            hit = f.index[f["date"] == date]
            if len(hit) == 0:
                continue
            if str(listing.info(code).get("out_date") or "")[:10]:
                delisted_hit.add(code)
            rec = f.iloc[int(hit[0])].to_dict()
            rec["code"] = code
            rec["date"] = date
            recs.append(rec)
        if len(recs) < 5:
            continue
        xdf = pd.DataFrame(recs)
        # 行业列：重放打分要与线上「一键选股」同口径（行业内标准化需要行业归属）
        try:
            xdf["industry"] = [IND_MAP.get(str(c).zfill(6), "") for c in xdf["code"]]
        except Exception:
            xdf["industry"] = ""
        try:
            sc, eng = _score_rows(xdf)
            engine = eng
        except Exception:
            sc = screener.base_scores(xdf)
        xdf = xdf.assign(score=pd.to_numeric(sc, errors="coerce")).dropna(subset=["score"])
        xdf = xdf.sort_values("score", ascending=False).head(topn).reset_index(drop=True)

        row = {"date": date, "codes": [str(c) for c in xdf["code"]],
               "industries": int(xdf["industry"].replace("", "未分类").nunique()),
               "avg_score": round(float(xdf["score"].mean()), 3)}
        for h in horizons:
            fwd, fst = _fwd(panel, date, h, cal=cal)
            pending += int(fst.get("pending", 0))
            limit_up_entry += int(fst.get("limit_up_entry", 0))
            bfwd, _bs = _fwd(bench, date, h, cal=cal)
            if not fwd or not bfwd:
                continue
            uni = float(np.mean(list(bfwd.values())))
            got = [fwd[c] for c in xdf["code"] if c in fwd]
            if not got:
                continue
            mean_ret = float(np.mean(got))
            # 行业基准：同日同行业全部可评估股票的等权收益（用来区分「行业 β」与「个股 α」）
            ind_mean = _ind_bench(fwd, xdf)
            row["h%d" % h] = {"ret": round(mean_ret, 3),
                              "universe": round(uni, 3),
                              "excess": round(mean_ret - uni, 3),
                              "ind_excess": None if ind_mean is None else round(mean_ret - ind_mean, 3),
                              "industries": row["industries"],
                              "cover": len(got),
                              "delisted": int(fst.get("delisted", 0)),
                              "suspended": int(fst.get("suspended", 0))}
            for _, x in xdf.iterrows():
                c = str(x["code"])
                if c not in fwd:
                    continue
                dim_items[h].append({
                    "date": date, "code": c, "ret": fwd[c],
                    "excess": fwd[c] - (ind_mean if ind_mean is not None else uni),
                    "industry": str(x.get("industry") or "未分类") or "未分类",
                    "vol20": x.get("vol20"), "turnover": x.get("turnover"),
                    "mom20": x.get("mom20"), "close": x.get("close"),
                })
        rows.append(row)

    if not rows:
        return {"ok": False, "error": "回看样本为空：本地缓存历史太短"}
    stats = _agg(rows, horizons)
    # 「当前模型」重放历史时，模型训练已经看过这些日期（训练集覆盖到验证期之前），
    # 这一段属于样本内回放，指标天然偏乐观；必须明说，别让人当成可交易业绩。
    sample = "out_of_sample"
    sample_note = ""
    if engine != "baseline":
        try:
            import mlmodel
            vs = str(mlmodel._meta().get("valid_start") or "").replace("-", "")[:8]
            d0 = str(rows[0]["date"]).replace("-", "")[:8]
            if vs and d0 and d0 < vs:
                sample = "in_sample"
                sample_note = ("　注意：本次回放起点 %s 早于模型验证起点 %s，模型训练时已见过这段历史，"
                               "属于样本内回放，指标偏乐观；真实表现请看「落盘记录」的 T+N。"
                               % (rows[0]["date"], vs))
        except Exception:
            pass
    try:
        # 分母用**本次回放的真实起点**，不是「近两年」这种拍出来的数：
        # 回放窗口是 replay 自己选的，退市股有没有补齐该跟它比。
        cov = listing.coverage({"from": rows[0]["date"],
                                "source": "本次回放的实际起点",
                                "how": "按本次回放取到的第一根样本日",
                                "detail": "回放 %s 起，%d 期" % (rows[0]["date"], len(rows))})
    except Exception:
        cov = {}
    attr = _attribute(dim_items.get(max(horizons), []), ATTR_DIMS)
    return {
        "ok": True, "engine": engine, "topn": topn, "step": step,
        "periods": len(rows), "universe": len(panel), "bench_n": int(bench_n),
        "date_from": rows[0]["date"], "date_to": rows[-1]["date"],
        "horizons": stats,
        "recent": rows[-3:],
        "sample": sample,
        "attribution": attr,
        "attribution_h": max(horizons),
        "survivorship": {
            "pool": len(panel), "delisted_in_pool": len(delisted_hit),
            "delisted_cached": cov.get("cached"), "delisted_total": cov.get("total"),
            "cover": cov.get("cover"), "pending_bars": pending,
            # 建仓日涨停、真实账户未必买得到的笔数。差额单侧会直接剔除，
            # 回放侧只报数：改口径会让历史结论全部漂移，而这条本身是提示不是修正。
            "filtered_count": limit_up_entry,
            # 判断「回放可信不可信」要看**本次窗口内**的退市股覆盖，
            # 全历史覆盖率只作参考（2005 年退市的票接口早查无此股）。
            "win_from": cov.get("need_from"), "win_total": cov.get("need_total"),
            "win_cached": cov.get("need_cached"), "win_missing": cov.get("need_missing"),
            "win_cover": cov.get("need_cover"),
            "recent_2y": cov.get("need_total"), "recent_cached": cov.get("need_cached"),
            "recent_missing": cov.get("need_missing"),
        },
        "note": "口径：T 日收盘打分、T+1 收盘等权建仓，持有 N 个交易日到 T+1+N；"
                "停牌按最后一根 bar 估值、退市按末根 bar 结算（留在样本里），"
                "窗口未走完记为 pending 不计入；"
                "超额基准是同日全市场等权（抽样 %d 只），不是参与重放的 %d 只样本；"
                "样本 %d 期，只作链路验证与方向验证，不作收益承诺。%s"
                % (bench_n, len(panel), len(rows), sample_note),
    }


def track_record(horizons=HORIZONS, limit: int = 400) -> dict:
    """已落盘候选的到期回看（真实选股记录，不是重放）。"""
    if store.picks_count() == 0:
        return {"ok": True, "rows": 0, "periods": 0, "horizons": [],
                "note": "还没有落盘的候选；跑一次「一键选股」就会开始记录。"}
    try:
        p = store.picks_frame()
    except Exception as e:
        return {"ok": False, "error": str(e)[:120]}
    if p.empty:
        return {"ok": True, "rows": 0, "periods": 0, "horizons": [], "note": "记录为空。"}
    p["code"] = p["code"].astype(str).str.zfill(6)
    p["as_of"] = p["as_of"].astype(str)
    p["recorded_at"] = p["recorded_at"].astype(str)
    keys = (p[["as_of", "recorded_at"]].drop_duplicates()
            .sort_values(["as_of", "recorded_at"]).tail(int(limit)))
    panel = _panel_close(sorted(p["code"].unique().tolist()))
    bench, bench_n = _bench_panel()
    cal = _calendar(bench)
    meta = _picks_meta_map()
    rows = []
    dim_items: dict[int, list[dict]] = {h: [] for h in horizons}
    for _, k in keys.iterrows():
        date = str(k["as_of"])
        # 同一数据日可能有多次选股实验，按批次分开统计，不能合成一期。
        sub = p[(p["as_of"] == date) & (p["recorded_at"] == str(k["recorded_at"]))]
        codes = sub["code"].tolist()
        row = {"date": date, "recorded_at": str(k["recorded_at"]), "codes": codes}
        for h in horizons:
            fwd, _st = _fwd(panel, date, h, cal=cal)
            bfwd, _bs = _fwd(bench, date, h, cal=cal)
            got = [fwd[c] for c in codes if c in fwd]
            if not got or not bfwd:
                continue
            uni = float(np.mean(list(bfwd.values())))
            mean_ret = float(np.mean(got))
            row["h%d" % h] = {"ret": round(mean_ret, 3), "universe": round(uni, 3),
                              "excess": round(mean_ret - uni, 3), "cover": len(got)}
            for _, x in sub.iterrows():
                c = str(x["code"])
                if c not in fwd:
                    continue
                m = meta.get((date, str(k["recorded_at"]), c)) or {}
                dim_items[h].append({
                    "date": date, "code": c, "ret": fwd[c],
                    "excess": fwd[c] - uni,
                    "industry": str(x.get("industry") or "未分类") or "未分类",
                    "vol20": m.get("vol20"), "turnover": m.get("turnover"),
                    "mom20": m.get("mom20"), "close": m.get("close"),
                    "stage": m.get("funnel_stage"), "llm": m.get("verdict"),
                })
        rows.append(row)
    matured = [r for r in rows if any("h%d" % h in r for h in horizons)]
    dates = sorted({r["date"] for r in rows})
    return {
        "ok": True, "rows": int(len(p)), "periods": len(rows),
        "matured_periods": len(matured), "dates": dates[-5:],
        "bench_n": int(bench_n),
        "horizons": _agg(matured, horizons) if matured else [],
        "attribution": _attribute(dim_items.get(max(horizons), []), ATTR_DIMS),
        "attribution_h": max(horizons),
        "note": "这里是真实落盘的候选在到期后的表现（T+1 收盘建仓口径）；"
                "同一数据日的多次选股按批次分别统计；"
                "超额基准是同日全市场等权（抽样 %d 只），不是候选自己；"
                "期数为 0 说明记录还没走完 T+N，属正常。" % bench_n,
    }


def _picks_meta_map() -> dict:
    """(as_of, recorded_at, code) → 落盘时记下的因子/漏斗/LLM 信息。"""
    try:
        return store.picks_meta_map()
    except Exception:
        return {}


def picks_log(limit: int = 40) -> dict:
    """选股记录明细：一次选股＝一个批次（as_of + recorded_at）。

    同一数据日可以跑多次（改 TopN / 换参数 / 不同打分口径），每次都作为独立批次
    保留，按记录时间排开展示。T+N 后验也按批次计算，不会把几次实验混成一个均值。
    """
    if store.picks_count() == 0:
        return {"ok": True, "batches": [], "total_rows": 0, "total_batches": 0,
                "note": "还没有选股记录；在工作台跑一次选股就会开始记录。"}
    # 结果只随「记录内容」和「最新行情日」变化：这两者没变就直接返回上次结果，
    # 打开记录页不必每次重算一遍（0.9 秒 × 每次点开）。
    key = None
    try:
        key = (*store.picks_version(), int(limit), _latest_day())
        if _LOG_CACHE["key"] == key and _LOG_CACHE["data"] is not None:
            return _LOG_CACHE["data"]
    except Exception:
        key = None
    try:
        p = store.picks_frame()
    except Exception as e:
        return {"ok": False, "error": str(e)[:120]}
    if p.empty:
        return {"ok": True, "batches": [], "total_rows": 0, "total_batches": 0,
                "note": "记录为空。"}
    p["code"] = p["code"].astype(str).str.zfill(6)
    p["as_of"] = p["as_of"].astype(str)
    p["recorded_at"] = p["recorded_at"].astype(str)
    p["_rank"] = (pd.to_numeric(p["rank"], errors="coerce")
                  if "rank" in p.columns else np.nan)
    panel = _panel_close(sorted(p["code"].unique().tolist()))
    bench, bench_n = _bench_panel()
    cal = _calendar(bench)
    meta = _picks_meta_map()
    # 真实价换算：腾讯昨收/现价 ÷ 后复权最新收盘 = 复权因子。
    # 展示价用真实价（和券商 App 对得上），涨跌幅仍按后复权同口径相除，不受影响。
    try:
        import spot
        qmap = spot.prev_closes(p["code"].unique().tolist())
    except Exception:
        spot = None
        qmap = {}

    keys = (p[["as_of", "recorded_at"]].drop_duplicates()
            .sort_values(["as_of", "recorded_at"], ascending=False))
    total_batches = int(len(keys))
    out = []
    for _, k in keys.head(int(limit)).iterrows():
        sub = p[(p["as_of"] == k["as_of"]) & (p["recorded_at"] == k["recorded_at"])]
        sub = sub.sort_values(["_rank", "code"], na_position="last")
        item = {"as_of": k["as_of"], "recorded_at": k["recorded_at"], "count": int(len(sub))}

        hz, fwd_cache = {}, {}
        for h in HORIZONS:
            fwd, fst = _fwd(panel, k["as_of"], h, cal=cal)
            fwd_cache[h] = fwd
            bfwd, _bs = _fwd(bench, k["as_of"], h, cal=cal)
            got = [fwd[c] for c in sub["code"] if c in fwd]
            if not got or not bfwd:
                continue
            uni = float(np.mean(list(bfwd.values())))
            mean_ret = float(np.mean(got))
            hz[str(h)] = {"ret": round(mean_ret, 3), "universe": round(uni, 3),
                          "excess": round(mean_ret - uni, 3), "cover": len(got),
                          # 同一批里没算出收益的：窗口没走完 / 建仓日停牌买不到
                          "unpriced": int(sum(1 for c in sub["code"] if c not in fwd))}
        item["horizons"] = hz

        rows, chgs, last_dates = [], [], []
        for _, r in sub.iterrows():
            code = str(r["code"])
            f = panel.get(code)
            last = float(f["close"].iloc[-1]) if f is not None and len(f) else None
            last_date = str(f["date"].iloc[-1])[:10] if f is not None and len(f) else ""
            if last_date:
                last_dates.append(last_date)
            # 记录价必须和最新价同口径：picks 里早期批次存的是真实价（未复权），
            # 与后复权序列直接相除会算出 +300% 这种假涨幅，所以统一按缓存重取当日收盘。
            rec = None
            if f is not None and len(f):
                hit = f.index[f["date"] == k["as_of"]]
                if len(hit):
                    rec = float(f["close"].iloc[int(hit[0])])
            raw = None
            try:
                raw = float(r.get("close"))
            except Exception:
                raw = None
            drift = bool(rec and raw and abs(raw / rec - 1) > 0.2)   # 旧口径批次
            chg = round((last / rec - 1) * 100, 2) if (last and rec and rec > 0) else None
            if chg is not None:
                chgs.append(chg)
            try:
                sc = float(r.get("score"))
                sc = None if sc != sc else round(sc, 3)
            except Exception:
                sc = None
            m = meta.get((str(k["as_of"]), str(k["recorded_at"]), code)) or {}
            rows.append({
                "code": code, "name": r.get("name") or code,
                "industry": r.get("industry") or "",
                "rank": None if pd.isna(r["_rank"]) else int(r["_rank"]),
                "score": sc,
                "rec_close": rec, "last_close": last, "chg": chg,
                "rec_real": (spot.real_price(rec, last, last_date, qmap.get(code))
                             if spot else None),
                "last_real": (spot.real_price(last, last, last_date, qmap.get(code))
                              if spot else None),
                "legacy_basis": drift,
                "funnel_stage": m.get("funnel_stage") or "",
                "verdict": m.get("verdict") or "",
                "bear": m.get("bear_case") or [],
                "llm_reason": m.get("llm_reason") or "",
                "llm_delta": m.get("llm_delta"),
                "h": {str(h): round(fwd_cache[h][code], 2) for h in HORIZONS
                      if code in fwd_cache[h]}
            })
        item["picks"] = rows
        item["avg_chg"] = round(float(np.mean(chgs)), 2) if chgs else None
        item["win"] = int(sum(1 for x in chgs if x > 0))
        item["scored"] = len(chgs)
        item["last_date"] = max(last_dates) if last_dates else ""
        item["legacy"] = bool(rows) and sum(1 for x in rows if x["legacy_basis"]) > len(rows) / 2
        out.append(item)

    result = {"ok": True, "batches": out, "total_rows": int(len(p)),
              "total_batches": total_batches, "shown": len(out),
              "bench_n": int(bench_n),
              "note": "每条记录＝一次选股（数据日 + 记录时间），同一数据日多次选股会分开展示；"
                      "价格已换算成真实价（未复权）；涨跌幅按后复权同口径计算；"
                      "T+N 超额基准是同日全市场等权（抽样 %d 只）。" % bench_n}
    if key:
        _LOG_CACHE.update(key=key, data=result)
    return result


# --------------------------------------------------------------------------
# LLM 空头辩护的离线 A/B
# --------------------------------------------------------------------------

def llm_ab(limit: int = 20, horizons=(5, 10)) -> dict:
    """用真实落盘记录检验「LLM 否决」到底拦得对不对。

    比较对象：同一批次里被判 drop 的票 vs 留下的票，各自的 T+N 收益。
    判据：如果 drop 组的收益长期不低于 keep 组，说明否决没有信息量（甚至在瞎拦），
    必须停用；只有 drop 组显著更差，才说明这个过滤器在创造价值。

    注意：这不是「LLM 说得有没有道理」，而是「拦得对不对」——两件事不能互相替代。
    """
    try:
        archives = store.archive_list(limit=max(1, min(int(limit), 200)))
    except Exception as e:                             # noqa: BLE001
        return {"ok": False, "error": str(e)[:160]}
    batches = []
    for a in archives:
        pl = a.get("payload") or {}
        picks = [p for p in (pl.get("picks") or []) if p.get("code")]
        if not picks:
            continue
        has_verdict = [p for p in picks
                       if str(p.get("verdict") or "") in ("keep", "drop")]
        if not has_verdict:
            continue
        batches.append((a, picks))
    if not batches:
        return {"ok": True, "batches": [], "summary": [], "rows": 0,
                "note": "还没有带裁决的决策档案。开启「空头辩护」跑一次选股后，"
                        "这里会自动积累可用于 A/B 的样本。"}

    all_codes = sorted({str(p["code"]).zfill(6) for _, ps in batches for p in ps})
    panel = _panel_close(all_codes)
    bench, bench_n = _bench_panel()
    cal = _calendar(bench)
    out = []
    for a, picks in batches:
        as_of = str(a.get("as_of") or "")[:10]
        keep = [str(p["code"]).zfill(6) for p in picks
                if str(p.get("verdict") or "keep") != "drop"]
        drop = [str(p["code"]).zfill(6) for p in picks
                if str(p.get("verdict") or "") == "drop"]
        row = {"as_of": as_of, "at": a.get("at"), "keep_n": len(keep), "drop_n": len(drop)}
        for h in horizons:
            fwd, _st = _fwd(panel, as_of, h, cal=cal)
            bfwd, _bs = _fwd(bench, as_of, h, cal=cal)
            k = [fwd[c] for c in keep if c in fwd]
            d = [fwd[c] for c in drop if c in fwd]
            if not k or not d:
                continue
            uni = float(np.mean(list(bfwd.values()))) if bfwd else 0.0
            row["h%d" % h] = {"keep_ret": round(float(np.mean(k)), 3),
                              "drop_ret": round(float(np.mean(d)), 3),
                              "keep_excess": round(float(np.mean(k)) - uni, 3),
                              "drop_excess": round(float(np.mean(d)) - uni, 3),
                              "delta": round(float(np.mean(k) - np.mean(d)), 3),
                              "n": [len(k), len(d)]}
        if any("h%d" % h in row for h in horizons):
            out.append(row)

    summary = []
    for h in horizons:
        rows = [r["h%d" % h] for r in out if "h%d" % h in r]
        if not rows:
            continue
        k = float(np.mean([x["keep_ret"] for x in rows]))
        d = float(np.mean([x["drop_ret"] for x in rows]))
        correct = sum(1 for x in rows if x["delta"] > 0)
        hit = correct / len(rows) * 100
        if len(rows) < 5:
            verdict = "样本不足以下结论"
        elif k - d > 0.3 and hit >= 60:
            verdict = "有效：否决组确实更差"
        elif k - d <= 0:
            verdict = "倾向无效：被否决的反而更好，建议停用"
        else:
            verdict = "方向正确但差距不足"
        summary.append({"h": h, "batches": len(rows),
                        "keep_ret": round(k, 3), "drop_ret": round(d, 3),
                        "delta": round(k - d, 3), "hit": round(hit, 1),
                        "verdict": verdict})
    return {"ok": True, "batches": out, "summary": summary, "rows": len(out),
            "bench_n": int(bench_n),
            "note": "delta = keep 组收益 − drop 组收益。为正说明「否决」拦掉的确实更差，"
                    "过滤器有价值；为负说明在瞎拦，应停用。样本少于 5 期不要下结论。"
                    "口径与 T+N 后验一致（T+1 收盘建仓）。"}


def rerank_ab(limit: int = 40, topn: int = 10, horizons=(5, 10)) -> dict:
    """「LLM 重排」有没有用：同一批次里模型原始 TopN vs 重排后 TopN 的 T+N 收益。

    重排以前只改前端渲染顺序、不落盘，也没有重排前后的 A/B，AI 判断无法证伪。
    12-01 起 pick_llm 按 (as_of, recorded_at) 存档，这里用同一批的
    rank（模型原始名次）与 rank_llm（LLM 名次）各取前 topn 对照，
    收益口径与 llm_ab / track_record 完全一致（T+1 收盘建仓）。

    注意：两组通常高度重叠，delta 只来自少数换入换出的票，噪声很大；
    样本少于 5 期一律不下结论。mode=local（本地规则解读）不是 AI 判断，直接跳过。
    """
    topn = max(1, min(int(topn), 50))
    try:
        recs = store.llm_list(limit=max(1, min(int(limit), 200)))
    except Exception as e:                             # noqa: BLE001
        return {"ok": False, "error": str(e)[:160]}

    def _ord(x: dict, key: str) -> int:
        try:
            return int(x.get(key))
        except (TypeError, ValueError):
            return 9999

    batches = []
    for rec in recs:
        if str(rec.get("mode") or "") != "llm":
            continue
        items = (rec.get("payload") or {}).get("items") or []
        if sum(1 for x in items if x.get("rank_llm") is not None) < 2:
            continue
        base = sorted(items, key=lambda x: (_ord(x, "rank"), str(x.get("code") or "")))
        llm = sorted(items, key=lambda x: (_ord(x, "rank_llm"), _ord(x, "rank"),
                                           str(x.get("code") or "")))
        b_top = [str(x["code"]).zfill(6) for x in base[:topn] if x.get("code")]
        l_top = [str(x["code"]).zfill(6) for x in llm[:topn] if x.get("code")]
        if not b_top or not l_top:
            continue
        batches.append({"as_of": rec["as_of"], "recorded_at": rec["recorded_at"],
                        "model": rec.get("model") or "", "base_top": b_top,
                        "llm_top": l_top, "changed": set(b_top) != set(l_top)})
    if not batches:
        return {"ok": True, "batches": [], "summary": [], "rows": 0, "topn": topn,
                "batches_seen": 0,
                "note": "还没有可比的批次：需要「启用 LLM 并点过 AI 解读」的选股记录，"
                        "且重排结果按批次落盘；本地规则解读不算 AI 判断，不进入 A/B。"}

    all_codes = sorted({c for b in batches for c in (b["base_top"] + b["llm_top"])})
    panel = _panel_close(all_codes)
    bench, bench_n = _bench_panel()
    cal = _calendar(bench)
    out = []
    for b in batches:
        row = {"as_of": b["as_of"], "recorded_at": b["recorded_at"],
               "model": b["model"], "changed": b["changed"],
               "base_n": len(b["base_top"]), "llm_n": len(b["llm_top"])}
        for h in horizons:
            fwd, _st = _fwd(panel, b["as_of"], h, cal=cal)
            bfwd, _bs = _fwd(bench, b["as_of"], h, cal=cal)
            a = [fwd[c] for c in b["base_top"] if c in fwd]
            l = [fwd[c] for c in b["llm_top"] if c in fwd]
            if not a or not l:
                continue
            uni = float(np.mean(list(bfwd.values()))) if bfwd else 0.0
            ma, ml = float(np.mean(a)), float(np.mean(l))
            row["h%d" % h] = {"base_ret": round(ma, 3), "llm_ret": round(ml, 3),
                              "base_excess": round(ma - uni, 3),
                              "llm_excess": round(ml - uni, 3),
                              "delta": round(ml - ma, 3), "n": [len(a), len(l)]}
        if any("h%d" % h in row for h in horizons):
            out.append(row)

    summary = []
    for h in horizons:
        rows = [r["h%d" % h] for r in out if "h%d" % h in r]
        if not rows:
            continue
        a = float(np.mean([x["base_ret"] for x in rows]))
        l = float(np.mean([x["llm_ret"] for x in rows]))
        hit = sum(1 for x in rows if x["delta"] > 0) / len(rows) * 100
        changed = sum(1 for r in out if "h%d" % h in r and r.get("changed"))
        if len(rows) < 5:
            verdict = "样本不足以下结论"
        elif l - a > 0.3 and hit >= 60:
            verdict = "有效：重排后 TopN 更好"
        elif l - a <= 0:
            verdict = "倾向无效：重排反而更差，建议停用"
        else:
            verdict = "方向正确但差距不足"
        summary.append({"h": h, "batches": len(rows), "changed": changed,
                        "base_ret": round(a, 3), "llm_ret": round(l, 3),
                        "delta": round(l - a, 3), "hit": round(hit, 1),
                        "verdict": verdict})
    return {"ok": True, "batches": out, "summary": summary, "rows": len(out),
            "topn": topn, "bench_n": int(bench_n), "batches_seen": len(batches),
            "note": "delta = 重排后 TopN 收益 − 原始 TopN 收益（%）。为正说明重排有增量，"
                    "长期为负就应停用。两组高度重叠、delta 只来自少数换票，噪声大；"
                    "changed 是 TopN 集合确实被改动的批次数，样本少于 5 期不下结论。"
                    "口径与 T+N 后验一致（T+1 收盘建仓）。"}


# ==========================================================================
# 第 0 层 · 样本外验收（Gate A）
#
# replay_curve() 是 in-sample：模型训练时见过那些日期，数字只能当乐观上限。
# 这里把它改成真正的样本外：每个窗口只用「窗口之前」的数据重训，训练标签的
# 兑现日必须早于测试期起点（embargo），窗口之间不复用任何未来信息。
#
# 三个设计取舍，都在代码里写死，避免以后又被「调参调回去」：
#   1) 训练不落盘：走 mlmodel.fit_predict()，不碰 MODEL_PATH，滚动 5 次也不会
#      把线上模型覆盖 5 次（研究动作不该污染生产状态）。
#   2) 测试期信号日按 hold 间隔取，持仓不重叠：重叠样本会让 IR 被 √(hold) 倍虚增。
#   3) 每个窗口训练一次、同时评估多组 TopN/hold：参数曲面不再需要重训 N 次，
#      也就不会出现「不同参数用了不同数据」的口径漂移。
# ==========================================================================

WF_PATH = screener.SCREEN_DIR / "walk_forward.json"
# 样本外使用次数。单独一个文件，不塞进 walk_forward.json —— 那个文件每次跑都被
# 整个覆盖，计数放进去会被清零，而这正是「看了几次」唯一要记住的东西。
WF_USE_PATH = screener.SCREEN_DIR / "walk_forward_usage.json"
WF_USE_LIMIT = 3
_USE_LOCK = threading.Lock()
WF_STATE = {"running": False, "step": "", "pct": 0, "started": "", "finished": "",
            "error": "", "params": {}, "result": None}
_WF_LOCK = threading.Lock()


def _usage_seed() -> dict | None:
    """第一次建账时，用实验记录表里的历史条数当起点。

    不这么做的话计数器从 0 开始，界面会显示「这段样本外还没被用过」——
    而实际上它已经被跑了至少 4 次（`experiments` 表里 2026-12-01 到 12-02
    就有 4 条 walk_forward）。**一个从 0 开始的计数器比没有计数器更危险**：
    它会让人以为纪律还在。
    """
    try:
        import store
        r = store.conn().execute(
            "SELECT COUNT(*), MAX(created) FROM experiments WHERE kind='walk_forward'"
        ).fetchone()
        n = int(r[0] or 0)
        if n <= 0:
            return None
        return {"count": n, "last": (r[1] or ""),
                "seed_from": "experiments 表里 walk_forward 的历史条数"}
    except Exception:
        return None


def wf_usage() -> dict:
    """样本外数据被用了几次。

    为什么必须计数：反复跑样本外、看结果、改参数、再跑，样本外就变成了样本内 ——
    它不再是「没见过的数据」，而是「调参的依据」。到那一步，所有「样本外
    超额」都只是在描述一段已经被看过无数遍的历史。

    项目原来完全没记这个数，所以「这已经是第几次看样本外」谁都答不上来。
    上限 3 次是纪律值（backtest-engineer 的硬性要求）：前 3 次当作独立验证，
    超过就说明这段样本外已经被择优过程污染了。
    """
    d = {}
    try:
        d = json.loads(WF_USE_PATH.read_text(encoding="utf-8"))
    except Exception:
        d = {}
    if not d:
        seed = _usage_seed()
        if seed:
            with _USE_LOCK:
                d = seed
                try:
                    tmp = WF_USE_PATH.with_suffix(".json.tmp")
                    tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
                    os.replace(tmp, WF_USE_PATH)
                except Exception:
                    pass
    n = int(d.get("count") or 0)
    over = n > WF_USE_LIMIT
    return {"count": n, "limit": WF_USE_LIMIT, "over": over,
            "last": d.get("last") or "",
            "seed_from": d.get("seed_from") or "",
            "runs": (d.get("runs") or [])[-40:],
            "note": ("这段样本外已被使用 %d 次%s。"
                     % (n, "，超过纪律上限 %d 次" % WF_USE_LIMIT if over else "")) +
                    ("反复用它调参会让它变成样本内：后面的「样本外超额」不再是对未来的"
                     "无偏估计。" if over else "再跑就要计入下一次。")}


def _wf_usage_bump(res: dict) -> dict:
    """每次成功跑完 +1，并把关键读数留档（只留数字，不留过程）。

    留档是为了回答「第 2 次跑比第 1 次好了多少」—— 如果每次改参数后样本外都
    小幅上升，那本身就是「在被优化」的证据，比任何单次读数都更能说明问题。
    """
    with _USE_LOCK:
        try:
            d = json.loads(WF_USE_PATH.read_text(encoding="utf-8"))
        except Exception:
            d = {}
        n = int(d.get("count") or 0) + 1
        m = ((res.get("main") or {}).get("metrics") or {})
        runs = list(d.get("runs") or [])[-39:]
        runs.append({
            "n": n, "at": res.get("created") or "",
            "main_key": res.get("main_key"),
            "oos_days": res.get("oos_days"),
            "net_excess": m.get("net_excess"), "ir": m.get("ir"),
            "t_nw": m.get("t_nw"),
            "t_need": ((m.get("multi") or {}).get("t_need")),
            "gate": ((res.get("gate") or {}).get("pass")),
            "caliber": ((res.get("gate") or {}).get("caliber") or {}).get("state"),
        })
        d = {"count": n, "last": res.get("created") or "", "runs": runs}
        try:
            tmp = WF_USE_PATH.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, WF_USE_PATH)
        except Exception:
            pass
    return wf_usage()


def _wf_prog(step: str, pct: float) -> None:
    WF_STATE["step"] = step
    WF_STATE["pct"] = max(0, min(100, int(pct)))


def wf_state() -> dict:
    d = {k: v for k, v in WF_STATE.items() if k != "result"}
    d["has_result"] = bool(WF_STATE.get("result"))
    return d


def _wf_save(res: dict) -> None:
    try:
        tmp = WF_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(res, ensure_ascii=False, default=str), encoding="utf-8")
        os.replace(tmp, WF_PATH)
    except Exception:
        pass


def load_wf() -> dict:
    """读上一次样本外验收的结果；没有就返回空。"""
    if WF_STATE.get("result"):
        return dict(WF_STATE["result"], cached=False)
    if not WF_PATH.exists():
        return {}
    try:
        d = json.loads(WF_PATH.read_text(encoding="utf-8"))
        if isinstance(d, dict):
            return dict(d, cached=True)
    except Exception:
        pass
    return {}


def _bootstrap_ci(x, n_boot: int = 2000, seed: int = 7):
    """均值的 95% bootstrap 置信区间（百分位法）。返回 (lo, hi)，单位与 x 一致。

    为什么不用「mean ± 1.96×se」：每期超额分布明显右偏（少数期大赚、多数期小亏），
    正态近似算出来的下界偏乐观。重采样不假设分布形状。

    种子写死：同一份数据每次跑出的区间必须一模一样，否则「这次 CI 变窄了」
    分不清是样本变了还是随机数变了。
    """
    a = np.asarray(list(x), dtype=float)
    if len(a) < 3:
        return None, None
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(a), size=(int(n_boot), len(a)))
    means = a[idx].mean(axis=1)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def _nw_t(x, lag: int | None = None):
    """Newey-West 调整后的 t 值 —— 实现已移到 stattest.nw_t，这里只保留入口。

    搬走的原因：同一套口径要用在因子体检的 RankIC 序列、模型验证集的 IC 序列、
    样本外的净超额序列三处。三处各写一份的后果是只有样本外那一处做了调整，
    而**选模型**用的验证集 IC 一直是朴素 t（重叠标签下虚高）。
    测试仍然打 `review._nw_t`，所以名字不变，内部转调。
    """
    return stattest.nw_t(x, lag)


def _mc_null(pool, picked, m: int = 400, rng=None) -> dict | None:
    """随机选股零分布：打分与收益无关时，Top-N 就等于从同池随机抽 N 只。

    为什么这就是对的零假设：净超额 = 组合收益 − 同池等权收益，而同池等权正是
    「随机抽一只」的期望收益。所以「打分没用」精确对应「从池里均匀抽 topn 只」，
    不需要重跑整套训练 —— 重跑 N 次 walk_forward 是几小时，这里是毫秒。

    返回的是**未乘 100 的原始收益**，调用方按自己的 % 口径换算。
    `draws` 每个元素是一次「随机组合的平均收益」，留到窗口之间去做合并。
    """
    a = np.asarray(list(pool or []), dtype=float)
    b = np.asarray(list(picked or []), dtype=float)
    if len(a) < 4 or len(b) < 1:
        return None
    n = int(min(len(b), max(1, len(a) // 2)))     # 抽样数不能超过池子的一半
    if n >= len(a):
        return None
    rng = rng if rng is not None else np.random.default_rng(20261210)
    m = max(50, int(m))
    # argpartition 而不是 rng.choice(replace=False)：后者对 (m, n) 形状逐行置换，
    # 60 期 × 400 次会明显拖慢本来就要跑 20 秒的验收。这里等价于每行独立抽 n 个不重复下标。
    idx = np.argpartition(rng.random((m, len(a))), n, axis=1)[:, :n]
    # 一律减去同池等权收益再返回。不减的话两边都是**原始收益**，含市场漂移，
    # 读者会把「运气中位 +0.26%」当成超额 —— 实测就出现过 obs=0.427 对 q50=0.261，
    # 看着像有 0.166% 的超额，实际那是两个原始收益相减留下的口径残差。
    # 减完之后 obs 就是毛超额、零分布以 0 为中心，文案才配得上数字。
    base = float(a.mean())
    return {"obs": float(b.mean()) - base, "draws": a[idx].mean(axis=1) - base,
            "n": n, "pool": int(len(a)), "M": m}


def _mc_pooled(obs: list[float], draws: list, n: int | None = None) -> dict | None:
    """把各期的零分布合并成一个总的 p 值。

    不能把各期超额直接堆起来算 t：期与期之间共享同一段行情，相关性不为 0。
    这里做的是**按模拟编号合并**（第 j 次模拟在每个期都抽一次），于是 T_j 是
    「整套策略在纯运气下能拿到的平均超额」，观测值是真实策略的平均超额。
    这样问的才是那个问题：「这套流程整体的超额，靠运气出现的概率有多大」。
    """
    if not obs or not draws:
        return None
    arr = [np.asarray(d, dtype=float) for d in draws if len(d)]
    if not arr:
        return None
    mm = min(len(x) for x in arr)
    if mm < 50:
        return None
    stack = np.vstack([x[:mm] for x in arr])      # (期数, 模拟数)
    t_null = stack.mean(axis=0)
    observed = float(np.mean(obs))
    p = (1.0 + float((t_null >= observed).sum())) / (mm + 1.0)
    return {"M": int(mm), "periods": int(len(arr)), "n": int(n) if n else None,
            "obs": round(observed * 100.0, 3),
            "p": round(p, 4),
            "q05": round(float(np.percentile(t_null, 5)) * 100.0, 3),
            "q50": round(float(np.percentile(t_null, 50)) * 100.0, 3),
            "q95": round(float(np.percentile(t_null, 95)) * 100.0, 3),
            "beat": round(float((t_null < observed).mean()) * 100.0, 1),
            "note": ("同池随机抽 topn 只 × %d 次（相对同池等权的超额）。p 是「纯运气"
                     "也能拿到这么高平均超额」的比例；q05~q95 是运气能给到的区间。"
                     "这是**毛超额**，不含成本。" % mm)}


def _wf_metrics(periods: list[dict], hold: int, n_trials: int = 1) -> dict:
    """非重叠持仓期的样本外指标（全部为 % 口径）。

    IR 用「每期净超额」的均值/标准差 × √(每年期数)，periods 取 250 交易日，
    与 bench.metrics 的日频口径不同 —— 这里的一期就是 hold 个交易日。

    n_trials 是**已尝试过的参数组合总数**（含没有报告的那些）。它只影响
    `multi` 这一段：多重检验的目标是回答「从 N 组里挑最好的那组，这个 IR
    还算不算证据」。不改任何绩效读数，只补一个校正后的门槛。
    """
    n = len(periods)
    if n < 3:
        return {"n": n, "net_excess": None, "gross_excess": None, "ir": None,
                "t": None, "win_rate": None, "net_ann": None, "ew_ann": None,
                "top_ann": None, "bench_ann": None, "breakeven_bp": None,
                "net_excess_index": None, "ir_index": None, "n_index": 0,
                "bench_tr_ann": None, "net_excess_index_tr": None,
                "ir_index_tr": None, "n_index_tr": 0,
                "breakeven_bp_index": None, "breakeven_bp_index_tr": None,
                "ci_lo": None, "ci_hi": None, "t_nw": None, "multi": None}
    ex = np.array([p["net_excess"] for p in periods], dtype=float)
    gex = np.array([p["gross_excess"] for p in periods], dtype=float)
    net = np.array([p["net"] for p in periods], dtype=float) / 100.0
    ew = np.array([p["ew"] for p in periods], dtype=float) / 100.0
    top = np.array([p["top"] for p in periods], dtype=float) / 100.0
    bn = np.array([p.get("bench") or 0.0 for p in periods], dtype=float) / 100.0
    ppy = 250.0 / max(1, hold)
    mean, sd = float(ex.mean()), float(ex.std(ddof=1)) if n > 1 else 0.0
    ir = mean / sd * np.sqrt(ppy) if sd > 0 else None
    t = mean / sd * np.sqrt(n) if sd > 0 else None

    def ann(x):
        try:
            eq = float(np.prod(1.0 + x))
            return round((eq ** (ppy / n) - 1.0) * 100, 2) if eq > 0 else None
        except Exception:
            return None

    # 盈亏平衡滑点（单边 bp）：毛超额先扣掉固定成本，剩下的由 2×滑点吃掉。
    # 每期都重新选股，所以按换手 1 算 —— 这个假设写在 breakeven_slip_bp 的 docstring 里。
    be = bench.breakeven_slip_bp(float(gex.mean()) / 100.0)
    # 相对指数的净超额：剥离风格后跑赢同池，不等于「值得替代指数」——
    # 2026 年是普跌年，同池等权 −17%，组合 −4%，但指数只跌 14%，机会成本仍在。
    # 这里算两遍：价格指数与全收益指数。两个数的差就是股息被算成选股能力的量，
    # 只给价格指数口径等于让读者把股息当成 alpha。
    def _rel(key: str):
        pairs = [(p["net"] / 100.0, (p.get(key) or 0.0) / 100.0)
                 for p in periods if p.get(key) is not None]
        if len(pairs) < 3:
            return None, None, len(pairs)
        bx = np.array([a - b for a, b in pairs], dtype=float)
        ne = float(bx.mean()) * 100.0
        sb = float(bx.std(ddof=1))
        return ne, ((ne / 100.0) / sb * np.sqrt(ppy) if sb > 0 else None), len(pairs)

    # 显著性的两条补充证据：区间与自相关调整后的 t。
    # 只看点估计「+0.203%/期」是不够的 —— 3 个窗口、每窗几期，区间可能整个跨过 0。
    ci_lo, ci_hi = _bootstrap_ci(ex)
    t_nw = _nw_t(ex)
    ne_idx, ir_idx, n_idx = _rel("bench")
    ne_tr, ir_tr, n_tr = _rel("bench_tr")
    # 相对指数的盈亏平衡滑点：净超额归零时的单边滑点（bp）。
    # 换到全收益口径后这个数会明显变小 —— 同一策略能扛的成本比原来以为的低。
    def _be_index(key: str):
        vals = [p.get(key) for p in periods if p.get(key) is not None]
        if len(vals) < 3:
            return None
        top_avg = float(np.mean([p["top"] for p in periods
                                 if p.get(key) is not None]))
        return round(bench.breakeven_slip_bp(
            (top_avg - float(np.mean(vals))) / 100.0), 1)

    return {"n": n,
            "net_excess": round(mean, 3),
            "gross_excess": round(float(gex.mean()), 3),
            "ir": round(float(ir), 2) if ir is not None else None,
            "t": round(float(t), 2) if t is not None else None,
            "ci_lo": round(ci_lo, 3) if ci_lo is not None else None,
            "ci_hi": round(ci_hi, 3) if ci_hi is not None else None,
            "t_nw": round(float(t_nw), 3) if t_nw is not None else None,
            "multi": stattest.multi_trial_report(ex.tolist(), n_trials),
            "win_rate": round(float(np.mean(ex > 0)) * 100, 1),
            "net_ann": ann(net), "ew_ann": ann(ew), "top_ann": ann(top),
            "bench_ann": ann(bn),
            "net_excess_index": round(ne_idx, 3) if ne_idx is not None else None,
            "ir_index": round(float(ir_idx), 2) if ir_idx is not None else None,
            "n_index": n_idx,
            # 同口径对照：全收益基准（含分红再投资）
            "bench_tr_ann": (ann(np.array([p["bench_tr"] for p in periods
                                           if p.get("bench_tr") is not None],
                                          dtype=float) / 100.0)
                             if n_tr >= 3 else None),
            "net_excess_index_tr": round(ne_tr, 3) if ne_tr is not None else None,
            "ir_index_tr": round(float(ir_tr), 2) if ir_tr is not None else None,
            "n_index_tr": n_tr,
            "breakeven_bp_index": _be_index("bench"),
            "breakeven_bp_index_tr": _be_index("bench_tr"),
            "breakeven_bp": round(be, 1),
            "avg_top": round(float(np.mean([p["top"] for p in periods])), 3),
            "avg_ew": round(float(np.mean([p["ew"] for p in periods])), 3)}


def _wf_segments(periods: list[dict], hold: int) -> dict:
    """分年 / 分市场环境 / 分成交额 / 分行业看净超额，防止「总平均掩盖某一段崩掉」。"""
    out: dict[str, list[dict]] = {}
    for key, name in (("year", "年份"), ("regime", "市场环境"),
                      ("size", "成交额分组"), ("industry", "行业")):
        groups: dict[str, list[dict]] = {}
        for p in periods:
            g = str(p.get(key) or "未知")
            groups.setdefault(g, []).append(p)
        rows = []
        for g, ps in groups.items():
            m = _wf_metrics(ps, hold)
            rows.append({"group": g, "n": m["n"], "net_excess": m["net_excess"],
                         "ir": m["ir"], "win_rate": m["win_rate"]})
        rows.sort(key=lambda r: (r["group"] != "未知", r["group"]))
        out[key] = {"name": name, "rows": rows}
    return out


def _gate_a(res: dict, slip_bp: float) -> dict:
    """Gate A 的机器判定：所有条件同时成立才算过。

    这是「能不能往下建」的唯一开关，所以条件写死在这里，不提供前端开关 ——
    任何「手动放行」都会让这条纪律失去意义。
    """
    v = res.get("main") or {}
    m = v.get("metrics") or {}
    checks: list[dict] = []

    def chk(name, ok, value, need):
        checks.append({"name": name, "ok": bool(ok), "value": value, "need": need})

    oos = int(res.get("oos_days") or 0)
    chk("样本外长度", oos >= 250, "%d 个交易日" % oos, "≥ 250")
    ne = m.get("net_excess")
    chk("扣成本净超额", (ne or -99) > 0, "%+.3f%%/期" % ne if ne is not None else "—", "> 0")
    ir = m.get("ir")
    chk("信息比率 IR", (ir or -99) >= 0.5, ir if ir is not None else "—", "≥ 0.5")
    wins = v.get("windows") or []
    pos = sum(1 for w in wins if (w.get("metrics") or {}).get("net_excess") is not None
              and w["metrics"]["net_excess"] > 0)
    ratio = (pos / len(wins)) if wins else 0.0
    chk("窗口不翻转", len(wins) >= 2 and ratio >= 0.6,
        "%d/%d 个窗口为正" % (pos, len(wins)), "≥ 60%")
    be = m.get("breakeven_bp")
    chk("盈亏平衡滑点", (be or 0) >= 2.0 * slip_bp,
        ("%.1f bp" % be) if be is not None else "—",
        "≥ 2× 假设滑点（%.0f bp）" % (2.0 * slip_bp))
    surf = res.get("surface") or []
    # 这一项**不能**因为 surface 为空就跳过：跳过的后果是 Gate A 用 5 项条件宣布
    # 「通过」，而缺的正好是「参数邻域不翻转」—— 那是唯一一项防止「只有这一组参数
    # 好看」的检查。条件数少一项没人会去看，结论却看着完全正常。
    # surface 为空只有一种可能：所有邻域变体都没算出来。这时不能算通过。
    if surf:
        sp = sum(1 for x in surf if (x.get("metrics") or {}).get("net_excess") is not None
                 and x["metrics"]["net_excess"] > 0)
        chk("参数邻域不翻转", sp / len(surf) >= 0.75,
            "%d/%d 组参数为正" % (sp, len(surf)), "≥ 75%")
    else:
        sp = 0
        chk("参数邻域不翻转", False, "未计算（邻域变体全失败）", "≥ 75%")
    passed = all(c["ok"] for c in checks)

    # ---- 多重检验校正：从 N 组参数里挑出最好的那组，t 门槛必须抬高 ----
    #
    # 这一步**不进 checks**。理由：checks 的 6 项问的是「数据口径有没有硬伤」，
    # 而校正问的是「这个结论有多大概率是挑选出来的」。两件事的处置不同 ——
    # 口径有硬伤要回去修数据；证据不足是「再攒样本」，不是「数据坏了」。
    # 混进 checks 会让 Gate A 直接判死，而页面就再也看不出「口径是对的、
    # 只是证据还薄」这个区别了。
    multi = m.get("multi") or {}
    n_tr = int(multi.get("n_trials") or res.get("n_trials") or 1)
    t_adj = multi.get("t_adj")
    t_need = multi.get("t_need")
    ir_adj = None
    # 用调整后的 t 当基准；没有（旧存档）就退回朴素 t。这里不能引用后面的 tval
    # —— 它定义在下面的告警段，顺序在本次插入点之后。
    tbase = t_adj if t_adj is not None else m.get("t")
    if ir is not None and tbase not in (None, 0) and t_need is not None:
        # 校正后的 IR 下界：把多重检验门槛从 t 里扣掉，剩下的才算超越运气的部分。
        # t 恰好等于门槛时 IR 归零，超过门槛才开始为正 —— 所以这里是线性扣减，
        # 一个刻意保守的派生量，不是标准统计量（标准量是下面的 DSR）。
        ir_adj = (float(ir) * (float(tbase) - float(t_need)) / float(tbase)
                  if float(tbase) > 0 else -abs(float(ir)))
    dsr = (multi.get("dsr") or {})
    dsr_p = dsr.get("dsr")
    # 蒙特卡洛是「过拟合四件套」的最后一件：随机从同池抽 topn 只 × M 次，
    # 看纯运气能拿到多高的平均超额。DSR 校正的是「挑了 N 组参数」，随机选股
    # 校正的是「这 N 只票本身」，两个不同的运气来源，都要过才算证据。
    mc = m.get("mc") or {}
    mc_p = mc.get("p")
    # 三态：通过 / 待验证。0.95 是 DSR 的常用门槛（「有 95% 把握夏普为正」）。
    caliber_ok = (dsr_p is not None and float(dsr_p) >= 0.95
                  and (ir_adj is None or ir_adj >= 0.5)
                  and (mc_p is None or float(mc_p) < 0.05))
    if multi:
        caliber = {
            "n_trials": n_tr, "t": multi.get("t"), "t_adj": t_adj,
            "t_need": t_need, "ir": ir, "ir_adj": (round(ir_adj, 2)
                                                   if ir_adj is not None else None),
            "dsr": dsr_p, "dsr_detail": dsr or None,
            "mc": mc or None, "mc_p": mc_p,
            "n": multi.get("n"), "pass": bool(caliber_ok),
            "state": "通过" if caliber_ok else "待验证",
            "note": ("本次跑了 %d 组参数（%s）。从 %d 组里挑最好的那组报告，等于做了 %d 次"
                     "检验，单次门槛要从 t=%.2f 抬到 t=%.2f。"
                     % (n_tr,
                        "、".join("Top%d/持有%d" % (x["topn"], x["hold"])
                                 for x in (res.get("trial_log") or [])[:5]) or "—",
                        n_tr, n_tr, stattest.bonferroni_t(1), t_need or 0.0)),
        }
        if mc_p is not None:
            # 方向不能写反：beat 是「模拟比我们差」的比例（p = 1 − beat），
            # 曾写成「纯运气能超过的比例是 66.5%」，与 p=0.337 自相矛盾。
            caliber["note"] += (
                " 蒙特卡洛：同池随机抽 %s 只 × %s 次，纯运气能超过本次平均超额的比例是 "
                "%s%%（即 p=%s），反过来有 %s%% 的模拟比它差；纯运气给到的区间 "
                "%s%% ~ %s%%/期（毛超额，不含成本）。"
                % (mc.get("n"), mc.get("M"), round(100.0 * float(mc_p), 1), mc_p,
                   mc.get("beat"), mc.get("q05"), mc.get("q95")))
    else:
        # 旧存档没有 multi：不能编一个「已校正」出来，如实说没做。
        caliber = {"n_trials": None, "t": m.get("t"), "t_adj": None, "t_need": None,
                   "ir": ir, "ir_adj": None, "dsr": None, "dsr_detail": None,
                   "n": m.get("n"), "pass": None, "state": "未校正",
                   "note": "未校正：这份存档产生于加入多重检验校正之前，没有登记试验次数；"
                           "要拿到校正后的结论需要重跑一次样本外验收。"}

    # 逐窗口明细：只给「3/5 个窗口为正」这种汇总，读者没法核对是哪两个翻的，
    # 也没法判断「为正」是 +0.5%/期还是 +0.01%/期。
    windows_detail = [{
        "i": i + 1,
        "from": str(w.get("test_from") or "")[:10],
        "to": str(w.get("test_to") or "")[:10],
        "n": (w.get("metrics") or {}).get("n"),
        "net_excess": (w.get("metrics") or {}).get("net_excess"),
        "ir": (w.get("metrics") or {}).get("ir"),
    } for i, w in enumerate(wins)]

    # 「边界通过」：六项都过，但关键项贴着线。
    # 压线通过和稳稳通过不是一回事 —— 条件一个字不放宽，但结果必须标出来，
    # 否则「Gate A 通过」会被读成「模型很好」，而它可能只是刚好越过 0.5。
    edges: list[str] = []
    if ne is not None and ne < 0.15:
        edges.append("净超额 %+.3f%%/期 < 0.15" % ne)
    if ir is not None and ir < 0.6:
        edges.append("IR %.2f < 0.6" % ir)
    if wins and ratio < 0.8:
        edges.append("正窗口 %d/%d < 80%%" % (pos, len(wins)))
    if be is not None and slip_bp and be < 2.5 * slip_bp:
        edges.append("盈亏平衡 %.1fbp < 2.5×滑点" % be)
    if surf and (sp / len(surf)) < 0.9:
        edges.append("参数邻域 %d/%d < 90%%" % (sp, len(surf)))
    if oos < 300:
        edges.append("样本外 %d 日 < 300" % oos)
    borderline = bool(passed and edges)

    warns: list[str] = []
    nei = m.get("net_excess_index")
    if nei is not None and nei <= 0:
        warns.append("相对沪深300的净超额为 %+.3f%%/期（IR %s）：Gate A 证明的是"
                     "「同池选股能力」，不等于「值得用这个组合替代指数」。" %
                     (nei, m.get("ir_index")))
    # 口径自证：价格指数不含分红、组合含分红，两者相减把股息算成选股能力。
    # 实测股息摊到每期约 0.11pp（≈2.8pp/年），与「+0.113%/期、IR 0.14」同量级 ——
    # 也就是说这个数不写明口径，结论会整体偏乐观一档。
    nei_tr = m.get("net_excess_index_tr")
    if nei is not None and nei_tr is not None:
        drop = nei - nei_tr
        if nei > 0 >= nei_tr:
            warns.append("口径翻转：相对沪深300的净超额用价格指数是 %+.3f%%/期，"
                         "换成全收益指数（含分红再投资）后是 %+.3f%%/期。"
                         "组合用后复权价（含分红），只有全收益口径才是同口径比较。"
                         % (nei, nei_tr))
        elif abs(drop) >= 0.05:
            warns.append("口径差异：相对沪深300的净超额价格指数 %+.3f%%/期、"
                         "全收益指数 %+.3f%%/期，差 %.3fpp/期。全收益才是同口径。"
                         % (nei, nei_tr, drop))
    elif nei is not None:
        warns.append("全收益基准未同步（中证官网 H00300 拉不到），相对指数的净超额"
                     "仍是价格指数口径，偏乐观约 0.11pp/期（≈2.8pp/年股息）。")
    tval = m.get("t")
    t_nw = m.get("t_nw")
    if tval is not None and abs(tval) < 2:
        msg = ("t 值 %.2f（< 2）：%d 个非重叠持仓期的样本还不足以下统计显著结论，"
               "应继续积累窗口。" % (tval, m.get("n") or 0))
        # 两条 t 都报：只报朴素 t 时读者会以为「再多攒几个窗口就能显著」，
        # 而自相关调整后往往更远，得让人看见还差多少。
        if t_nw is not None:
            msg += "自相关调整后 t=%.2f（朴素 t=%.2f）。" % (t_nw, tval)
        warns.append(msg)
    # 朴素 t 把每期当独立观测，而持仓期重叠、窗口相邻，超额序列有正自相关。
    # 两条 t 都报：差得多说明「显著」主要来自自相关，不是来自样本。
    if t_nw is not None and tval is not None and abs(t_nw) < 2 <= abs(tval):
        warns.append("自相关调整后 t=%.2f（朴素 t=%.2f）：超额序列存在正自相关，"
                     "朴素 t 高估了显著性，按调整后的看还不显著。" % (t_nw, tval))
    ci_lo, ci_hi = m.get("ci_lo"), m.get("ci_hi")
    if ci_lo is not None and ci_hi is not None and ci_lo <= 0 <= ci_hi:
        warns.append("净超额的 95%% bootstrap 区间是 [%+.3f, %+.3f]%%/期，跨过 0："
                     "点估计为正，但样本还分不清它和 0。" % (ci_lo, ci_hi))
    # 多重检验校正不通过时，结论段必须自己说出来。
    # 这一条**不能只放进 warns** —— 告警会被折叠、会被当成「附注」，而它改变的是
    # 结论的强度：从「这个策略有超额」变成「还不能排除它是挑出来的」。
    if multi and not caliber_ok:
        warns.append("多重检验：%d 组参数里挑最好的那组报告，单次门槛应从 t=%.2f 抬到 t=%.2f；"
                     "实测调整后 t=%s、DSR=%s（< 0.95）。校正后不显著，"
                     "%+.3f%%/期 不能当作已确认的能力引用。"
                     % (n_tr, stattest.bonferroni_t(1), t_need or 0.0,
                        ("%.2f" % t_adj) if t_adj is not None else "—",
                        ("%.3f" % float(dsr_p)) if dsr_p is not None else "—",
                        ne if ne is not None else 0.0))

    if passed:
        if caliber["state"] == "待验证":
            # 口径没硬伤，但证据不足 —— 与「未过」是两件事，所以词不一样。
            verdict = ("Gate A 待验证：数据口径六项都过，但未通过多重检验校正"
                       "（%d 组参数挑最好的那组，门槛 t=%.2f，调整后 t=%s、DSR=%s）。"
                       "结论按「待验证」对待：可以继续攒样本，不把净超额当已确认的能力，"
                       "也不据此放大仓位。"
                       % (n_tr, t_need or 0.0,
                          ("%.2f" % t_adj) if t_adj is not None else "—",
                          ("%.3f" % float(dsr_p)) if dsr_p is not None else "—"))
        else:
            head = "Gate A 边界通过" if borderline else "Gate A 通过"
            body = ("：样本外扣成本净超额为正且稳定，可以进第 1 层事件回测")
            if borderline:
                body += "。注意这是压线通过（%s），不是「模型很好」" % "；".join(edges)
            if warns:
                head += "（附 %d 条告警）" % len(warns)
            verdict = head + body
    else:
        verdict = ("Gate A 未过：停在第 0 层，继续修数据口径或换假设，"
                   "不建回测引擎、不接券商")
    return {"pass": passed, "borderline": borderline, "border_edges": edges,
            "checks": checks, "warns": warns, "windows_detail": windows_detail,
            "caliber": caliber, "verdict": verdict}


def walk_forward(train_days: int = 250, test_days: int = 60, step: int = 0,
                 windows: int = 10, topn: int = 20, hold: int = 10,
                 pool: int = 300, slippage_bp: float = 5.0, horizon: int = 10,
                 neutral_mode: str = "none", funnel: bool = True,
                 variants: list[dict] | None = None,
                 cfg: dict | None = None) -> dict:
    """样本外滚动重训（walk-forward）。

    每个窗口：
      训练期 = [te_start − embargo − train_days, te_start − embargo)
      测试期 = [te_start, te_end]
      embargo = horizon + 2 个交易日：训练集最后一期的标签必须在测试期开始前兑现，
                否则就是拿测试期的未来收益训练（P1-5 的 purge 被压到 1 期就是这个问题）。
    测试期内信号日按 hold 间隔取，持仓不重叠。
    """
    # 计时变量不能叫 t0：下面逐期取全收益基准价时用了 `t0, t1 = bpx_tr.get(...)`，
    # 同名会把起点覆盖成某一天的价格，最后 `time.time() - t0` 算出来的是一个
    # 十亿量级的「耗时」（实测 1796880008.8 秒），页面照常显示，看不出错。
    t_start = time.time()
    train_days = max(120, min(int(train_days), 750))
    test_days = max(20, min(int(test_days), 250))
    step = int(step or test_days)
    step = max(10, min(step, 500))
    # 上限 10 而不是 8：样本外期数直接决定 t 值的标准误。30 期时 IR 0.98 的
    # t 只有 1.07 —— 不是模型不行，是期数不够。日历从 2018 年就有，
    # 250 + 10×60 = 850 天完全装得下；再加就要 1500 天，代价开始大于收益。
    windows = max(1, min(int(windows), 10))
    topn = max(5, min(int(topn), 50))
    hold = max(2, min(int(hold), 40))
    pool = max(80, min(int(pool), 800))
    horizon = max(1, min(int(horizon), 40))
    slip = max(0.0, float(slippage_bp))
    variants = variants or [
        {"topn": topn, "hold": hold},
        {"topn": 10, "hold": hold}, {"topn": 30, "hold": hold},
        {"topn": topn, "hold": max(3, hold // 2)}, {"topn": topn, "hold": hold * 2},
    ]
    vlist: list[dict] = []
    seen = set()
    for v in variants:
        k = (int(v.get("topn") or topn), int(v.get("hold") or hold))
        if k in seen:
            continue
        seen.add(k)
        vlist.append({"topn": max(5, min(k[0], 50)), "hold": max(2, min(k[1], 40))})

    _wf_prog("读取行情与因子", 3)
    codes = _replay_pool(pool)
    panel = _panel(codes)
    if len(panel) < 40:
        return {"ok": False, "error": "本地行情覆盖不足（有效个股 %d 只），先更新行情" % len(panel)}

    # 交易日历必须用**指数全历史**，不能用 _bench_panel 的 700 根：
    # 那个面板只为「当前截面」服务，700 天做 250 日训练 + 5×60 测试就快撑满了，
    # 想扩到 8 个窗口直接没数据。index_bars 从 2018 年就有，才是真正的日历来源。
    bcode, bname = bench.INDEXES[0]
    bser = bench.series(bcode)
    if not bser:
        bench.ensure()
        bser = bench.series(bcode)
    if not bser:
        return {"ok": False, "error": "指数基准缺失（index_bars 为空），先同步沪深300"}
    cal = [d for d, _ in bser]
    bpx = {d: c for d, c in bser if c and c > 0}
    # 全收益基准：组合用后复权价（含分红再投资），价格指数不含分红，
    # 直接相减会把股息算成选股能力。拿不到就整块缺席 —— 绝不拿价格指数顶替。
    tr_code = bench.tr_code_of(bcode)
    bpx_tr: dict[str, float] = {}
    if tr_code:
        tser = bench.series(tr_code)
        if not tser:
            try:
                bench.tr_ensure()
                tser = bench.series(tr_code)
            except Exception:                  # noqa: BLE001 - 拉不到就不给
                tser = []
        bpx_tr = {d: c for d, c in tser if c and c > 0}
    if len(cal) < train_days + test_days + horizon + 30:
        return {"ok": False, "error": "交易日历太短（%d 天），无法做 %d 训练 + %d 测试的滚动"
                                      % (len(cal), train_days, test_days)}

    _wf_prog("构造 PIT 面板", 10)
    uni = screener._universe_names()
    rows = []
    for code, f in panel.items():
        cols = ["date", "close", "turnover", "ret1"] + list(screener.CORE_KEYS)
        cols = list(dict.fromkeys(cols))        # ret1 本身就在 CORE_KEYS 里，别重复选
        g = f[cols].copy()
        g["code"] = code
        g["y_fwd"] = (f["close"].shift(-(horizon + 1)) / f["close"].shift(-1) - 1.0) * 100.0
        g["_amount"] = f["_amount"]
        rows.append(g)
    df = pd.concat(rows, ignore_index=True)
    df["pct"] = df["ret1"]
    df["name"] = df["code"].map({c: screener._code_name(c, uni) for c in panel})
    ind_of = {c: IND_MAP.get(str(c).zfill(6), "") for c in panel}
    df["industry"] = df["code"].map(ind_of)
    # 行业类因子必须现算：模型训练时用的是「同日同行业均值」，缺了这两列会被
    # _matrix 填 0，等于给模型两个常数特征，样本外表现会莫名其妙变差。
    _ind = df["industry"].replace("", np.nan)
    _gm = pd.to_numeric(df["mom20"], errors="coerce").groupby(
        [df["date"], _ind]).transform("mean")
    df["ind_mom20"] = _gm.where(_ind.notna(), np.nan).fillna(0.0)
    df["ind_rel20"] = (pd.to_numeric(df["mom20"], errors="coerce") - _gm).fillna(0.0)
    # 上市/退市区间过滤：与 build_dataset(scope=pit) 同一个判据
    try:
        w = listing.windows(list(panel.keys()))
        ipo = df["code"].map({c: (v or ("", ""))[0] for c, v in w.items()})
        out = df["code"].map({c: (v or ("", ""))[1] for c, v in w.items()})
        day = df["date"].astype(str).str.slice(0, 10)
        keep = (ipo.isna() | (ipo == "") | (day >= ipo)) & \
               (out.isna() | (out == "") | (day < out))
        df = df[keep.fillna(True)].reset_index(drop=True)
    except Exception:
        pass
    if len(df) < 5000:
        return {"ok": False, "error": "PIT 面板样本不足（%d 行），先预热行情/名单" % len(df)}

    # 横截面分位标签：与 mlmodel 训练口径一致（CSRankNorm）
    df["y_target"] = df.groupby("date")["y_fwd"].transform(
        lambda s: s.rank(pct=True, method="average") - 0.5)

    # 指数基准序列 + 市场环境（收盘价在 60 日线上/下）
    bdates = [d for d, _ in bser]
    bvals = np.array([c for _, c in bser], dtype=float)
    breg: dict[str, str] = {}
    for i, d in enumerate(bdates):
        if i < 60:
            continue
        ma60 = float(np.mean(bvals[i - 59:i + 1]))
        breg[d] = "指数在60日线上" if bvals[i] >= ma60 else "指数在60日线下"

    pos_of = {d: i for i, d in enumerate(cal)}
    close_map = {c: (f["date"].astype(str).str.slice(0, 10).to_numpy(dtype="U10"),
                     pd.to_numeric(f["close"], errors="coerce").to_numpy(dtype=float))
                 for c, f in panel.items()}
    _px_cache: dict[tuple[str, str], float | None] = {}

    def _px(code: str, day: str):
        key = (code, day)
        if key in _px_cache:
            return _px_cache[key]
        a = close_map.get(code)
        val = None
        if a is not None:
            dn, cl = a
            i = int(np.searchsorted(dn, day))
            if i < len(dn) and dn[i] == day and cl[i] > 0:
                val = float(cl[i])
        _px_cache[key] = val
        return val

    def _px_last(code: str, day: str):
        """day 当天或之前最后一根 bar 的收盘价（停牌 / 退市按末根估值）。

        只用于**卖出侧**：建仓日停牌等于买不到，不能给一个「假设成交」的价格；
        但持有期内停牌或退市必须按最后一根 bar 结算 —— 把这只票从均值里剔除，
        等于「亏的票不算」，是最典型的幸存者偏差（review._fwd 也是同一口径）。
        """
        a = close_map.get(code)
        if a is None:
            return None
        dn, cl = a
        i = int(np.searchsorted(dn, day, side="right")) - 1
        if i >= 0 and cl[i] > 0:
            return float(cl[i])
        return None

    # ---- 窗口布局 ----
    embargo = horizon + 2
    end_pos = len(cal) - 1 - (horizon + 1)
    layout: list[dict] = []
    for k in range(windows - 1, -1, -1):
        te_end = end_pos - k * step
        te_start = te_end - test_days + 1
        tr_end = te_start - embargo - 1
        tr_start = tr_end - train_days + 1
        if tr_start < 0 or te_start <= tr_end:
            continue
        layout.append({"tr_start": tr_start, "tr_end": tr_end,
                       "te_start": te_start, "te_end": te_end})
    if not layout:
        return {"ok": False, "error": "历史长度不够排窗口（需要 %d 训练 + %d 测试 + %d 隔离）"
                                      % (train_days, test_days, embargo)}

    fcfg = {**screener.FUNNEL_DEFAULT, **(cfg or {}),
            # ST 层按「今天的名称」判历史，属于前视；样本外验收里必须关掉，
            # 否则等于提前知道哪只票后来被 ST。PIT 名称没有公开数据源（P1-2）。
            "st": False}
    keys = [k for k in screener.FEATURE_KEYS]
    # 蒙特卡洛只对**主口径**做。5 组参数 × 60 期 × 400 次抽样会把 20 秒的验收
    # 拖成分钟级，而「随机选股能不能做到」这个问题对变体没有独立价值。
    main_key = "%d_%d" % (topn, hold)
    mc_rng = np.random.default_rng(20261210)
    mc_obs: list[float] = []
    mc_draws: list = []
    per_var: dict[str, dict] = {("%d_%d" % (v["topn"], v["hold"])):
                                {"topn": v["topn"], "hold": v["hold"],
                                 "periods": [], "windows": []} for v in vlist}
    win_out: list[dict] = []
    # 为什么没出结果：把「哪一步把样本丢光了」记下来，否则页面只会给一句
    # 「没有可用的窗口」，排查要重跑一遍。
    drop = {"no_day": 0, "short": 0, "late": 0, "noret": 0}

    for wi, lay in enumerate(layout):
        _wf_prog("窗口 %d/%d · 训练" % (wi + 1, len(layout)),
                 12 + 78 * wi / max(1, len(layout)))
        d_tr0, d_tr1 = cal[lay["tr_start"]], cal[lay["tr_end"]]
        d_te0, d_te1 = cal[lay["te_start"]], cal[lay["te_end"]]
        va_days = max(20, min(40, train_days // 5))
        fit_end_pos = max(lay["tr_start"] + 60, lay["tr_end"] - va_days - embargo)
        fit_end, va_start = cal[fit_end_pos], cal[fit_end_pos + 1]
        tr = df[(df["date"] >= d_tr0) & (df["date"] <= fit_end)]
        va = df[(df["date"] >= va_start) & (df["date"] <= d_tr1)]
        te = df[(df["date"] >= d_te0) & (df["date"] <= d_te1)]
        if len(tr) < 3000 or len(te) < 500:
            continue
        if neutral_mode in ("industry", "industry+size"):
            import neutral as _n
            def _neut(x):
                parts = []
                for _d, sub in x.groupby("date", sort=False):
                    z = _n.neutral_z(sub, [k for k in screener.CORE_KEYS],
                                     mode=neutral_mode, skip=screener.IND_KEYS)
                    s2 = sub.copy()
                    s2[screener.CORE_KEYS] = z.reindex(columns=screener.CORE_KEYS).to_numpy()
                    parts.append(s2)
                return pd.concat(parts, ignore_index=True)
            tr, va, te = _neut(tr), _neut(va), _neut(te)
        try:
            import mlmodel
            fit = mlmodel.fit_predict(tr, te, keys, target_col="y_target", valid=va)
        except Exception as e:
            return {"ok": False, "error": "窗口 %d 训练失败：%s" % (wi + 1, str(e)[:200])}
        if not fit.get("ok"):
            continue
        te = te.copy()
        te["pred"] = fit["pred"]
        by_day = {d: g for d, g in te.groupby("date")}

        _wf_prog("窗口 %d/%d · 评估" % (wi + 1, len(layout)),
                 12 + 78 * (wi + 1) / max(1, len(layout)))
        wrow = {"idx": wi + 1, "train_from": d_tr0, "train_to": fit_end,
                "test_from": d_te0, "test_to": d_te1, "embargo_days": embargo,
                "rows_train": int(len(tr)), "rows_test": int(len(te)),
                "engine": fit.get("engine"), "best_iteration": fit.get("best_iteration"),
                "metrics": {}, "by_variant": {}}
        for vk, vd in per_var.items():
            tn, hd = vd["topn"], vd["hold"]
            ps: list[dict] = []
            sig_pos = list(range(lay["te_start"], lay["te_end"] + 1, hd))
            for p in sig_pos:
                d = cal[p]
                g = by_day.get(d)
                if g is None:
                    drop["no_day"] += 1
                    continue
                if len(g) < max(20, tn * 2):
                    drop["short"] += 1
                    continue
                if p + 1 + hd >= len(cal):
                    drop["late"] += 1
                    continue
                d0, d1 = cal[p + 1], cal[p + 1 + hd]
                kept = g
                if funnel:
                    try:
                        kept, _ = screener.funnel(g, fcfg)
                    except Exception:
                        kept = g
                if len(kept) < tn:
                    kept = g
                pick = kept.nlargest(tn, "pred")
                vals = []
                for c in pick["code"].astype(str):
                    a0 = _px(c, d0)
                    a1 = _px_last(c, d1)
                    if a0 and a1:
                        vals.append(a1 / a0 - 1.0)
                pool_vals = []
                for c in g["code"].astype(str):
                    a0 = _px(c, d0)
                    a1 = _px_last(c, d1)
                    if a0 and a1:
                        pool_vals.append(a1 / a0 - 1.0)
                if not vals or not pool_vals:
                    drop["noret"] += 1
                    continue
                top = float(np.mean(vals)) * 100.0
                ew = float(np.mean(pool_vals)) * 100.0
                if vk == main_key:
                    # 零分布：同一期、同一个池子里随机抽 topn 只。用原始收益（未乘 100），
                    # 合并时统一换算，避免两处口径各写一遍。
                    _mc = _mc_null(pool_vals, vals, m=400, rng=mc_rng)
                    if _mc:
                        mc_obs.append(_mc["obs"])
                        mc_draws.append(_mc["draws"])
                b0, b1 = bpx.get(d0), bpx.get(d1)
                bret = ((b1 / b0 - 1.0) * 100.0) if (b0 and b1) else None
                t0, t1 = bpx_tr.get(d0), bpx_tr.get(d1)
                bret_tr = ((t1 / t0 - 1.0) * 100.0) if (t0 and t1) else None
                cost = bench.period_cost(1.0, slip) * 100.0
                # 成交额分组：用当日横截面三分位，看超额是不是只来自小票
                amt = pd.to_numeric(g["_amount"], errors="coerce")
                q1, q2 = amt.quantile(0.33), amt.quantile(0.67)
                pa = pd.to_numeric(pick["_amount"], errors="coerce").median()
                if pd.isna(pa) or pd.isna(q1):
                    sz = "未知"
                elif pa <= q1:
                    sz = "小（后1/3）"
                elif pa <= q2:
                    sz = "中"
                else:
                    sz = "大（前1/3）"
                ind = str(pick["industry"].mode().iloc[0]) if len(pick["industry"].mode()) else ""
                ps.append({"date": d, "top": round(top, 3), "ew": round(ew, 3),
                           "bench": round(bret, 3) if bret is not None else None,
                           "bench_tr": round(bret_tr, 3) if bret_tr is not None else None,
                           "gross_excess": round(top - ew, 3),
                           "net": round(top - cost, 3),
                           "net_excess": round(top - cost - ew, 3),
                           "n": int(len(pick)), "year": d[:4],
                           "regime": breg.get(d, "未知"),
                           "size": sz, "industry": ind or "未知"})
            if not ps:
                continue
            vd["periods"].extend(ps)
            m = _wf_metrics(ps, hd)
            vd["windows"].append({"idx": wi + 1, "test_from": d_te0, "test_to": d_te1,
                                  "metrics": m})
            wrow["by_variant"][vk] = m
            if vk == "%d_%d" % (topn, hold):
                wrow["metrics"] = m
        if wrow["by_variant"]:
            win_out.append(wrow)

    mc_summary = _mc_pooled(mc_obs, mc_draws, n=topn)

    if not win_out:
        return {"ok": False, "error": "没有可用的窗口（数据不足或标签未到期）",
                "drop": drop, "layout": len(layout)}

    # ---- 汇总 ----
    main_key = "%d_%d" % (topn, hold)
    # 登记的试验次数 = 本次跑过的参数组合数。这是**挑选前的**口径，不能事后按
    # 「哪个跑出来了」去数 —— 没跑出来的变体也是尝试过的一次。
    n_trials = max(1, len(vlist))
    trial_log = [{"topn": v["topn"], "hold": v["hold"]} for v in vlist]
    variants_out: dict[str, dict] = {}
    for vk, vd in per_var.items():
        if not vd["periods"]:
            continue
        variants_out[vk] = {"label": "Top%d / 持有 %d 日" % (vd["topn"], vd["hold"]),
                            "topn": vd["topn"], "hold": vd["hold"],
                            "metrics": _wf_metrics(vd["periods"], vd["hold"], n_trials),
                            "segments": _wf_segments(vd["periods"], vd["hold"]),
                            "windows": vd["windows"], "periods": vd["periods"]}
    if main_key not in variants_out:
        if not variants_out:
            return {"ok": False, "drop": drop,
                    "error": "窗口都跑完了但没有任何可用持仓期（%s）" %
                             "、".join("%s=%d" % (k, v) for k, v in drop.items())}
        main_key = next(iter(variants_out))
    if mc_summary:
        variants_out[main_key]["metrics"]["mc"] = mc_summary
    oos_days = sum(lay["te_end"] - lay["te_start"] + 1 for lay in layout)
    main = variants_out[main_key]
    curve, nav, ew_nav, b_nav = [], 1.0, 1.0, 1.0
    # 全收益净值与价格指数净值**锚在同一天分叉**：起点取第一个有全收益数据的期，
    # 之前留 None。这样图上两条基准线从分叉点开始越拉越开，读者一眼能看到
    # 「股息攒了多少」；若把前面填成平的，看起来像基准自己走弱，是假的。
    tr_nav = None
    for p in main["periods"]:
        nav *= (1.0 + p["net"] / 100.0)
        ew_nav *= (1.0 + p["ew"] / 100.0)
        b_nav *= (1.0 + (p.get("bench") or 0.0) / 100.0)
        if tr_nav is None and p.get("bench_tr") is not None:
            tr_nav = b_nav / (1.0 + (p.get("bench") or 0.0) / 100.0)
        if tr_nav is not None:
            tr_nav *= (1.0 + (p.get("bench_tr") or 0.0) / 100.0)
        curve.append({"date": p["date"], "nav": round(nav * 100, 2),
                      "ew": round(ew_nav * 100, 2), "bench": round(b_nav * 100, 2),
                      "bench_tr": round(tr_nav * 100, 2) if tr_nav is not None else None})
    surface = [{"key": k, "label": v["label"], "topn": v["topn"], "hold": v["hold"],
                "metrics": v["metrics"]} for k, v in variants_out.items()]

    res = {
        "ok": True,
        "kind": "walk_forward",
        "created": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "params": {"train_days": train_days, "test_days": test_days, "step": step,
                   "windows": len(layout), "topn": topn, "hold": hold,
                   "pool": pool, "slippage_bp": slip, "horizon": horizon,
                   "neutral": neutral_mode, "funnel": bool(funnel),
                   "variants": vlist},
        "pool": len(panel), "rows": int(len(df)),
        "mc": mc_summary or {},
        "oos_days": int(oos_days),
        "embargo_days": embargo,
        "bench": {"code": bcode, "name": bname,
                  "tr": {"available": bool(bpx_tr),
                         "code": tr_code,
                         "name": next((nm for c, nm, _p in bench.TR_INDEXES
                                       if _p == bcode), ""),
                         "from": min(bpx_tr) if bpx_tr else None,
                         "to": max(bpx_tr) if bpx_tr else None,
                         "periods": main["metrics"].get("n_index_tr", 0)}},
        "windows": win_out,
        "main_key": main_key,
        # 参数搜索登记：本次试过哪些组合、一共几次。事件记录（recorder）里也写一份，
        # 事后才能回答「这个结论是在试过多少次之后得到的」。
        "trial_log": trial_log,
        "n_trials": n_trials,
        "main": {"key": main_key, "label": main["label"], "metrics": main["metrics"],
                 "segments": main["segments"], "windows": main["windows"]},
        "variants": variants_out,
        "surface": surface,
        "curve": curve,
        "elapsed": round(time.time() - t_start, 1),
        "note": ("样本外滚动重训：每个窗口只用窗口之前的数据训练，训练标签兑现日早于测试期"
                 "起点 %d 个交易日；测试期信号日按持有期间隔取，持仓不重叠。"
                 "成本口径：固定 %.2f%% + 单边滑点 %.0f bp × 2。"
                 "ST 层已关闭（历史名称无 PIT 数据源，按今天名称过滤属于前视）。"
                 % (embargo, bench.FIXED_COST * 100, slip)),
    }
    res["gate"] = _gate_a(res, slip)
    # 计数器在 gate 之后 +1：想记下的是「这一次的结论是怎么来的」，所以要把
    # caliber 状态一起留档。失败的不计 —— 没跑出结果就没有「看过样本外」这件事。
    try:
        res["usage"] = _wf_usage_bump(res)
    except Exception:
        res["usage"] = None
    res["surface"] = surface
    return res


def _money(v) -> str:
    """金额说人话：6 万、2.40 亿。

    不能一律用「%.2f 亿」—— 盈亏平衡滑点掉到 2.9bp 时容量上限只有 6 万，
    那样会写成「0.00 亿」，读者会以为是 0，而它其实是「小到没法装钱」。
    这两个意思完全不同。
    """
    if v is None:
        return "—"
    try:
        v = float(v)
    except Exception:
        return "—"
    if v >= 1e8:
        return "%.2f 亿" % (v / 1e8)
    if v >= 1e4:
        return "%.0f 万" % (v / 1e4)
    return "%.0f 元" % v


def capacity(topn: int = 0, target: float = 0, days: int = 20) -> dict:
    """容量测算：这套策略能装多少钱，装到多少开始吃自己的冲击成本。

    方案 P1-6 要回答三件事，缺一个都会被误读：
      ① 单票日均成交额 —— 决定单只最多买多少。用 **25 分位**而不是均值：
         组合里有小票，均值会被几只大票拉高，而约束永远来自最小的那几只。
      ② 参与率 10% 的容量上限 —— 「不产生显著冲击」的常用线。
      ③ 目标规模下的冲击成本 —— 要能和**盈亏平衡滑点**放在一起看：
         只有当冲击吃掉盈亏平衡滑点的相当一部分时，规模才真的是约束。

    冲击模型（平方根定律）：impact = k · σ_daily · √(Q / V)
      k=0.5 是 A 股经验值（文献区间 0.3~1.0）；
      σ 用持仓票日收益标准差的中位数 —— 拿指数波动会低估小票的冲击。
      买卖各一次，所以双边 ×2。

    **这是估算不是实测。** 真实冲击还要看盘口深度、下单节奏与市场状态；
    这里给的是量级判断 —— 容量是 10 亿还是 1000 万，差几个数量级时估算够用。
    """
    con = store.conn()
    day = store.data_day()
    if not day:
        return {"ok": False, "error": "还没有日线数据"}
    days = max(5, min(int(days or 20), 60))
    target = max(0.0, float(target or 0))
    # 成分：最近一次落盘的候选。没有候选就用空 —— 不要凭空造一组票出来。
    codes: list[str] = []
    batch = {}
    try:
        for b in (picks_log(limit=1).get("batches") or [])[:1]:
            batch = b
            codes = [str(x["code"]) for x in (b.get("picks") or [])]
    except Exception:
        codes = []
    if topn:
        codes = codes[:max(1, int(topn))]
    n = len(codes)
    if n < 5:
        return {"ok": False, "error": "最近一次选股的候选不足 5 只（当前 %d 只），"
                                      "先去选股工作台跑一次再算容量" % n}
    ph = ",".join("?" * n)
    rows = con.execute(
        "SELECT code, date, pct, amount FROM bars WHERE code IN (%s) AND date<=? "
        "ORDER BY code, date DESC" % ph, codes + [day]).fetchall()
    by: dict[str, list] = {}
    for c, d, p, a in rows:
        if len(by.setdefault(c, [])) >= days:
            continue
        if a and a > 0:
            by[c].append((float(a), float(p) if p is not None else 0.0))
    amts, sigmas = [], []
    for c in codes:
        v = by.get(c) or []
        if len(v) < 5:
            continue
        amts.append(float(np.mean([x[0] for x in v])))
        sigmas.append(float(np.std([x[1] for x in v], ddof=1)) / 100.0)
    if len(amts) < 5:
        return {"ok": False, "error": "候选票的近期成交额数据不足（%d/%d 只有足够行情）"
                                      % (len(amts), n)}
    amt_med = float(np.median(amts))
    amt_p25 = float(np.percentile(amts, 25))
    sig = float(np.median(sigmas))
    K = 0.5
    # 容量上限：按 25 分位的成交额、10% 参与率算。
    # n 只票各买一份，所以总额是 n 倍 —— 各票成交额不同，这是「每只都停在
    # 10%」的规模，实际会更早被最差的那只卡住，所以这个上限是乐观的。
    cap_per = amt_p25 * 0.10
    cap_total = cap_per * n

    def impact_bp(scale: float, part: float):
        if part <= 0:
            return 0.0
        # 单边冲击（bp）×2：建仓一次、离场一次
        # 转成 float：np.float64 在 jsonify 里虽然能过（它是 float 子类），
        # 但落盘和再读回来时会变成字符串，前端拿到 "5.3" 做算术就静默出错。
        return float(round(K * sig * float(np.sqrt(part)) * 10000.0 * 2, 2))

    if target <= 0:
        target = 200000.0
    part_t = (target / n) / amt_p25 if amt_p25 else 0.0
    imp_t = impact_bp(target, part_t)
    # 盈亏平衡滑点：冲击吃掉它多少，才是「规模是否成约束」的真判据。
    # 先读出来 —— 下面要用它反解容量。
    be = None
    try:
        be = ((load_wf().get("main") or {}).get("metrics") or {}).get("breakeven_bp")
    except Exception:
        be = None
    # 两个容量口径，必须都给，因为它们回答的是不同的问题：
    #   cap_total  = 参与率 10% 时的规模（「不对市场造成显著冲击」的行业惯用线）
    #   be_scale   = 冲击成本刚好等于盈亏平衡滑点时的规模（「这套策略自己还能装多少钱」）
    # 后者通常比前者小一个量级 —— 真正卡住你的是后者。只报前者会把容量高估。
    be_scale = None
    if be and float(be) > 0 and sig > 0 and amt_p25 > 0:
        # impact_bp(S) = K·σ·√((S/n)/p25)·10000·2，令其等于 be 反解 S
        z = float(be) / (K * sig * 10000.0 * 2.0)
        be_scale = n * amt_p25 * z * z
    # 分档用更严格的那个口径：规模占「自付成本容量」多少
    base = be_scale if be_scale else cap_total
    ratio = (target / base) if base else None
    # 分档按方案的门槛：< 30% 一般；30%~50% 较大；> 50% 重大
    if ratio is None:
        level = "未知"
    elif ratio < 0.3:
        level = "一般"
    elif ratio <= 0.5:
        level = "较大"
    else:
        level = "重大"
    # 冲击曲线：从 10 万到 100 亿，读者能看出「到什么规模开始不划算」
    curve = []
    for scale in (1e4, 5e4, 1e5, 5e5, 1e6, 5e6, 1e7, 5e7, 1e8, 5e8):
        p = (scale / n) / amt_p25 if amt_p25 else 0.0
        curve.append({"scale": scale, "particip": round(p, 4),
                      "impact_bp": impact_bp(scale, p),
                      "over": bool(be and float(be) > 0
                                   and impact_bp(scale, p) > float(be))})
    eat = (round(imp_t / float(be) * 100, 1) if (be and float(be) > 0) else None)
    return {
        "ok": True, "as_of": day, "n": n, "days": days,
        "batch_as_of": (batch.get("as_of") or batch.get("last_date") or ""),
        "target": round(target, 0),
        "amt_med": round(amt_med, 0), "amt_p25": round(amt_p25, 0),
        "sigma": round(sig, 4), "k": K,
        "particip": round(part_t, 4),
        "impact_bp": imp_t, "impact_bp_oneway": round(imp_t / 2.0, 2),
        "cap_per_stock": round(cap_per, 0), "cap_total": round(cap_total, 0),
        "be_scale": round(be_scale, 0) if be_scale is not None else None,
        "ratio": round(ratio, 4) if ratio is not None else None,
        "level": level, "breakeven_bp": be, "be_eaten_pct": eat,
        "curve": curve,
        "note": ("按最近一次候选（%d 只）的近 %d 日成交额估算。单票用 25 分位成交额"
                 "（组合的约束来自最小的那几只，用均值会被大票拉高）；"
                 "冲击用平方根模型 k=%.1f、双边计。" % (n, days, K)) +
                ("两个容量口径：参与率 10%% 时约 %s；冲击吃掉全部盈亏平衡滑点"
                 "（%.1f bp）时约 %s —— 后者才是真正的上限。"
                 % (_money(cap_total), float(be), _money(be_scale))
                 if (be and be_scale) else
                 "参与率 10%% 时约 %s（还没有盈亏平衡滑点可反解真正上限）。"
                 % _money(cap_total)) +
                (("目标规模 %s 占真正上限的 %.1f%%，冲击吃掉盈亏平衡滑点的 %.0f%%。"
                  % ("%.0f 万" % (target / 1e4),
                     (ratio or 0) * 100, eat or 0))
                 if ratio is not None and eat is not None else
                 "目标规模 %s。" % ("%.0f 万" % (target / 1e4))),
        # 结论单独一个字段，不混在口径说明里：口径说明会越长越杂，
        # 而「这个规模到底行不行」是要一眼看到的。前端把两句分开显示，
        # 测试也才能分别断言「结论与 level 一致」和「口径讲清了」。
        "verdict": ("规模已经是约束：冲击吃掉了大部分盈亏平衡滑点，"
                    "绩效读数不能外推到更大的资金。"
                    + ("（真正上限 %s 比目标规模还小 —— 当前成本结构下这套策略"
                       "几乎装不下钱，先解决成本再谈容量。）" % _money(be_scale)
                       if (be_scale and target > be_scale) else "")
                    if level == "重大"
                    else "规模不构成主要约束。" if level == "一般"
                    else "规模开始影响绩效，扩规模前要重算。" if level == "较大"
                    else "缺盈亏平衡滑点，判不了规模是否成约束。"),
    }


def _wf_job(kw: dict) -> None:
    try:
        res = walk_forward(**kw)
        if res.get("ok"):
            import recorder
            try:
                eid = recorder.record(
                    "walk_forward", params=res.get("params") or {},
                    metrics={"oos_days": res.get("oos_days"),
                             **{k: (res.get("main", {}).get("metrics") or {}).get(k)
                                for k in ("net_excess", "ir", "win_rate", "breakeven_bp")},
                             "gate": res.get("gate", {}).get("pass")},
                    artifacts={"file": str(WF_PATH)},
                    note=("Gate A %s；%s" % ("通过" if res.get("gate", {}).get("pass") else "未过",
                                             res.get("main", {}).get("label") or "")))
                res["exp_id"] = eid
            except Exception:
                pass
            _wf_save(res)
        WF_STATE["result"] = res
        WF_STATE["error"] = "" if res.get("ok") else str(res.get("error") or "")
    except Exception as e:
        WF_STATE["result"] = None
        WF_STATE["error"] = str(e)[:300]
    finally:
        WF_STATE["running"] = False
        WF_STATE["step"] = "完成" if not WF_STATE["error"] else "失败"
        WF_STATE["pct"] = 100
        WF_STATE["finished"] = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def walk_forward_async(**kw) -> dict:
    """后台跑样本外验收（训练 4~6 个窗口，前台只轮询进度，不锁页面）。"""
    with _WF_LOCK:
        if WF_STATE["running"]:
            return {"ok": False, "error": "已有样本外验收在跑，请等它结束",
                    "running": True, "state": wf_state()}
        WF_STATE.update(running=True, step="排队", pct=0,
                        started=dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        finished="", error="", params=kw, result=None)
    threading.Thread(target=_wf_job, args=(dict(kw),), daemon=True).start()
    return {"ok": True, "running": True, "state": wf_state()}
