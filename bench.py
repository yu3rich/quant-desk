"""指数基准与「扣完成本还剩多少」的体检。

为什么指数不写进 bars
----------------------
bars 是个股横截面的唯一来源，universe / 快照 / 因子缓存都按它取代码。
把 sh.000300 混进去，选股、行业统计、快照都会把指数当成一只股票；
而且个股是 hfq 口径，指数不复权，混在一起也没法统一。所以单独一张
index_bars，只被评估层读取。

成本口径（与 portfolio.cost_model 对齐）
----------------------------------------
佣金双边 0.05%（万 2.5 × 2）+ 卖出印花税 0.05% = 0.1% 固定成本；
滑点双边各 s，往返 2s。换手 t（0~1）表示当日换掉多少仓位，
净收益 = 毛收益 − t × (0.001 + 2s)。

这里只做纯计算，不碰选股链路；replay_curve 负责产出日频收益与换手。
"""
from __future__ import annotations

import datetime as dt
import math

import numpy as np

import store

INDEXES = [("sh.000300", "沪深300"), ("sh.000905", "中证500"),
           ("sh.000852", "中证1000")]
TRADING_DAYS = 252
RF = 0.02
# 往返固定成本：佣金双边 0.05% + 卖出印花税 0.05%
FIXED_COST = 0.001

# 全收益指数：价格指数不含分红，而组合用的是后复权（含分红再投资）。
# 两者直接相减，超额会被系统性高估，偏差量级就是股息率 —— 而且**看不出来**，
# 因为两边都是一条平滑向上的净值线。
#
# 实测（2025-01-02 ~ 2026-11-27，1.9 年，本地 index_bars 与中证官网同日对比）：
#   沪深300 价格指数 +6.35%，全收益 H00300 +11.72%，差 5.37pp ≈ 2.82pp/年。
# 每 10 日一期、一年 25 期，摊到每期约 0.11pp —— 与 README 里「相对沪深300
# 只有 +0.113%/期、IR 0.14」是同一个量级。换句话说，这个数在换口径后大概率
# 归零甚至转负，所以在修好之前不该再对外引用。
#
# baostock 没有全收益代码，数据走中证官网（akshare 的 csindex 接口）。
TR_INDEXES = [("csi.H00300", "沪深300全收益", "sh.000300"),
              ("csi.H00905", "中证500全收益", "sh.000905"),
              ("csi.H00852", "中证1000全收益", "sh.000852")]


def sync(days: int = 1500) -> dict:
    """补齐三只宽基指数日线（只补尾部，重复日期覆盖）。

    失败不抛异常：调用方拿到 ok=False 后应退回全市场等权基准，
    而不是让整个评估页报错。
    """
    import baostock as bs

    lg = bs.login()
    if lg.error_code != "0":
        return {"ok": False, "error": "baostock 登录失败：%s" % lg.error_msg}
    end = dt.date.today().isoformat()
    out: dict[str, dict] = {}
    try:
        for code, name in INDEXES:
            last = store.index_last(code)
            start = last or (dt.date.today() - dt.timedelta(days=int(days))).isoformat()
            rs = bs.query_history_k_data_plus(
                code, "date,close", start_date=start, end_date=end,
                frequency="d", adjustflag="3")  # 指数不复权
            if rs.error_code != "0":
                out[code] = {"ok": False, "name": name, "error": rs.error_msg}
                continue
            rows: list[tuple[str, float]] = []
            while rs.next():
                r = rs.get_row_data()
                try:
                    c = float(r[1])
                except Exception:
                    continue
                if c > 0:
                    rows.append((r[0], c))
            n = store.index_write(code, rows) if rows else 0
            out[code] = {"ok": True, "name": name, "rows": n,
                         "last": rows[-1][0] if rows else last}
    finally:
        try:
            bs.logout()
        except Exception:
            pass
    return {"ok": True, "indexes": out}


def ensure(days: int = 1500, max_age: int = 7) -> dict:
    """数据缺失或太旧才同步，避免每次评估都联网。"""
    last = store.index_last(INDEXES[0][0])
    if not last:
        return sync(days)
    try:
        age = (dt.date.today() - dt.date.fromisoformat(last[:10])).days
    except Exception:
        age = 9999
    if age > max_age:
        return sync(days)
    return {"ok": True, "skipped": True, "last": last}


def series(code: str = "sh.000300", start: str = "", end: str = ""):
    return store.index_series(code, start, end)


def daily_returns(code: str = "sh.000300", start: str = "", end: str = "") -> dict:
    s = series(code, start, end)
    return {s[i][0]: (s[i][1] / s[i - 1][1] - 1.0)
            for i in range(1, len(s)) if s[i - 1][1] > 0}


# ---------------- 全收益基准（含分红再投资） ----------------
def sync_tr(days: int = 1500) -> dict:
    """补齐三只宽基的**全收益**指数。

    为什么必须单独存一条：`sync()` 走 baostock、`adjustflag="3"`（指数不复权），
    拿到的就是价格指数。价格指数不含分红，而组合收益来自后复权价（含分红），
    两者相减得到的「超额」把股息算成了选股能力。

    失败不抛异常：调用方拿到 ok=False 就退回价格指数口径，并在界面上写明
    「价格指数口径，超额偏乐观」，而不是静默按老口径出数。
    """
    try:
        import akshare as ak
    except Exception as e:                     # noqa: BLE001 - 缺依赖要能降级
        return {"ok": False, "error": "akshare 不可用：%s" % str(e)[:60]}
    end = dt.date.today().strftime("%Y%m%d")
    out: dict[str, dict] = {}
    for tr_code, name, _px in TR_INDEXES:
        last = store.index_last(tr_code)
        start = (last.replace("-", "") if last
                 else (dt.date.today() - dt.timedelta(days=int(days))).strftime("%Y%m%d"))
        try:
            d = ak.stock_zh_index_hist_csindex(
                symbol=tr_code.split(".")[-1], start_date=start, end_date=end)
        except Exception as e:                 # noqa: BLE001 - 单只失败不拖垮其余
            out[tr_code] = {"ok": False, "name": name, "error": str(e)[:80]}
            continue
        rows: list[tuple[str, float]] = []
        try:
            for _, r in d.iterrows():
                day = str(r["日期"])[:10]
                c = float(r["收盘"])
                if c > 0:
                    rows.append((day, c))
        except Exception as e:                 # noqa: BLE001 - 列名变了要明说
            out[tr_code] = {"ok": False, "name": name,
                            "error": "返回结构不符预期：%s" % str(e)[:60]}
            continue
        n = store.index_write(tr_code, rows) if rows else 0
        out[tr_code] = {"ok": True, "name": name, "rows": n,
                        "last": rows[-1][0] if rows else last}
    return {"ok": True, "indexes": out}


def tr_code_of(px_code: str) -> str:
    """价格指数代码 → 对应的全收益代码；没有映射返回空串。"""
    for tr, _name, px in TR_INDEXES:
        if px == px_code:
            return tr
    return ""


def tr_daily_returns(px_code: str = "sh.000300") -> dict:
    """全收益指数的日收益。没同步过就返回空 dict —— 调用方据此整块跳过，
    绝不允许拿价格指数顶替（那正是要修的问题本身）。"""
    tr = tr_code_of(px_code)
    return daily_returns(tr) if tr else {}


def tr_ensure(days: int = 1500, max_age: int = 7) -> dict:
    """全收益序列缺失或太旧才同步，避免每次评估都联网打中证官网。"""
    last = store.index_last(TR_INDEXES[0][0])
    if not last:
        return sync_tr(days)
    try:
        age = (dt.date.today() - dt.date.fromisoformat(last[:10])).days
    except Exception:                          # noqa: BLE001 - 脏数据当作过期
        age = 9999
    if age > max_age:
        return sync_tr(days)
    return {"ok": True, "skipped": True, "last": last}


def _ann(rets, periods: int = TRADING_DAYS):
    n = len(rets)
    if n == 0:
        return None
    eq = float(np.prod(1.0 + np.asarray(rets, dtype=float)))
    if eq <= 0:
        return None
    return eq ** (periods / float(n)) - 1.0


def annual(rets, periods: int = TRADING_DAYS):
    """几何年化，公开给 review 计算毛收益。"""
    return _ann(rets, periods)


def _mdd(rets) -> float:
    eq = np.cumprod(1.0 + np.asarray(rets, dtype=float))
    peak = np.maximum.accumulate(eq)
    return float((eq / peak - 1.0).min()) if len(eq) else 0.0


def metrics(r, b, rf: float = RF, periods: int = TRADING_DAYS) -> dict:
    """组合日收益 r 与基准日收益 b 的超额指标。

    全部按「同一天对齐」计算，长度取尾部较短者；样本不足 20 天返回空值，
    避免小样本年化放大成离谱数字。
    """
    r = np.asarray(list(r), dtype=float)
    b = np.asarray(list(b), dtype=float)
    n = int(min(len(r), len(b)))
    if n < 20:
        return {"n": n, "ann": None, "vol": None, "sharpe": None,
                "bench_ann": None, "excess_ann": None, "te": None, "ir": None,
                "excess_dd": None, "beta": None, "alpha": None, "mdd": None,
                "win_rate": None}
    r, b = r[-n:], b[-n:]
    ann_r, ann_b = _ann(r, periods), _ann(b, periods)
    vol = float(np.std(r, ddof=1) * math.sqrt(periods))
    ex = r - b
    te = float(np.std(ex, ddof=1) * math.sqrt(periods))
    var_b = float(np.var(b, ddof=1))
    beta = float(np.cov(r, b, ddof=1)[0, 1] / var_b) if var_b > 0 else None
    excess_ann = (ann_r - ann_b) if (ann_r is not None and ann_b is not None) else None
    ir = (float(np.mean(ex)) * periods / te) if te > 0 else None
    alpha = (ann_r - (rf + beta * (ann_b - rf))
             if (beta is not None and ann_r is not None and ann_b is not None) else None)
    return {
        "n": n,
        "ann": round(ann_r * 100, 2) if ann_r is not None else None,
        "vol": round(vol * 100, 2),
        "sharpe": round((ann_r - rf) / vol, 2) if (ann_r is not None and vol > 0) else None,
        "bench_ann": round(ann_b * 100, 2) if ann_b is not None else None,
        "excess_ann": round(excess_ann * 100, 2) if excess_ann is not None else None,
        "te": round(te * 100, 2),
        "ir": round(ir, 2) if ir is not None else None,
        "excess_dd": round(_mdd(ex) * 100, 2),
        "beta": round(beta, 2) if beta is not None else None,
        "alpha": round(alpha * 100, 2) if alpha is not None else None,
        "mdd": round(_mdd(r) * 100, 2),
        "win_rate": round(float(np.mean(ex > 0)) * 100, 1),
    }


def period_cost(turnover: float, slip_bp: float = 0.0,
                fixed: float = FIXED_COST) -> float:
    """单期要扣掉的成本（小数，不是百分点）。

    **整个项目只有这一处定义「换手 × (固定成本 + 2×单边滑点)」**。
    原来这个式子在 bench / review 里各写了四五遍，其中一处把滑点少乘了 2、
    另一处把 % 和 bp 混着用 —— 每处单独看都像对的，放在一起才能发现
    成本表算出来的年化跟曲线对不上。

    2× 是因为买一次卖一次各付一次滑点；固定成本含佣金 / 印花税 / 过户费。
    """
    return float(turnover) * (float(fixed) + 2.0 * float(slip_bp) / 10000.0)


def breakeven_slip_bp(gross_per_turnover: float,
                      fixed: float = FIXED_COST) -> float:
    """每单位换手的毛超额（小数）能承受多大的单边滑点（bp）。

    由 period_cost 反解：gross = t × (fixed + 2s) → s = (gross/t - fixed)/2。
    换手为 1（每期全换）时就是 (gross - fixed)/2，再换算成 bp。
    """
    return (float(gross_per_turnover) - float(fixed)) / 2.0 * 10000.0


def net_annual(r, turnover, slip_bp: float, periods: int = TRADING_DAYS):
    """按实际日换手扣成本后的年化收益。"""
    net = [float(ri) - period_cost(ti, slip_bp)
           for ri, ti in zip(r, turnover)]
    return _ann(net, periods)


def cost_grid(gross_ann: float, hold: int,
              slip_bps=(0, 5, 10, 20, 30),
              turnovers=(0.3, 0.6, 1.0),
              periods: int = TRADING_DAYS,
              actual_turnover: float | None = None,
              actual_slip: float | None = None) -> list[dict]:
    """固定「每 hold 日换一次、每次换 k」的成本表。

    单位：cost / net 为年化百分点。net 是相对毛收益的净额，
    调用方再减去基准年化就得到净超额。

    actual_turnover / actual_slip 是**这次回放真实跑出来的**日均换手与假设滑点。
    给了就把它们作为单独一行（并在对应格子上打 actual 标记）——
    这张表原来只有 30%/60%/100% 三档假设，读者得自己在心里插值去找策略落在哪，
    而结论对这件事很敏感：日均换手 12% 的策略看 100% 那行会以为成本吃掉六个点。

    与某个假设档位差不到 2 个百分点时，**丢掉的是假设档位**而不是真实值：
    保留「实际 31%」这一行，删掉「30%」那行，表格里每一格都是按它标签上的换手
    算出来的。反过来（保留 30% 的标签、用 31% 的数字）就是让标签撒谎。
    """
    ks = [float(k) for k in turnovers]
    act_k = None
    if actual_turnover is not None:
        a = round(max(0.0, float(actual_turnover)), 4)
        ks = [k for k in ks if abs(k - a) > 0.02]
        ks.append(a)
        act_k = a
    rows = []
    for k in sorted(ks):
        is_act = act_k is not None and abs(k - act_k) <= 1e-9
        cells = []
        for s in slip_bps:
            cost = (periods / float(max(1, hold))) * period_cost(k, s)
            cells.append({"slip_bp": int(s),
                          "cost": round(cost * 100, 2),
                          "net": round((gross_ann - cost) * 100, 2),
                          "actual": bool(is_act and actual_slip is not None
                                         and int(s) == int(actual_slip))})
        rows.append({"turnover": round(k, 4), "actual": is_act, "cells": cells})
    return rows


def breakeven_slippage(r, turnover, bench_ann: float,
                       periods: int = TRADING_DAYS,
                       lo: float = 0.0, hi: float = 200.0):
    """实际换手下，净年化超额归零的滑点（bp）。

    lo 时已经亏 → 返回 0（不亏的滑点不存在）；hi 时仍然赚 → 返回 None
    （说明 20bp 以内都吃不完，需要看容量而不是滑点）。
    """
    def excess(s: float) -> float:
        a = net_annual(r, turnover, s, periods)
        return (a if a is not None else -1.0) - float(bench_ann or 0.0)

    if excess(lo) <= 0:
        return 0.0
    if excess(hi) > 0:
        return None
    for _ in range(40):
        mid = (lo + hi) / 2.0
        if excess(mid) > 0:
            lo = mid
        else:
            hi = mid
    return round((lo + hi) / 2.0, 1)
