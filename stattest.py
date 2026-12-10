# -*- coding: utf-8 -*-
"""显著性检验的公共口径：Newey-West t、多重检验校正、逆正态。

为什么单独一个模块：这套口径要同时用在三处 ——
  · 因子体检的逐期 RankIC 序列（factors.checkup）
  · 模型验证集的逐期 IC 序列（mlmodel.fit_predict）
  · 样本外逐期净超额序列（review._wf_metrics）

三处原本各写各的，只有样本外那一处做了自相关调整。结果是：模型选择依赖的
验证集 IC（IC_IR 0.74、朴素 t 很高）实际上是在**重叠标签**上算的，而它的
显著性从未被调整过 —— 选模型的时候看的是一个虚高的数。

三条统一原则：
  1. **标签重叠必须对应滞后阶数**。IC 序列里相邻两期隔了 step 个交易日，
     标签却跨 horizon 天，所以重叠阶数 = ceil(horizon/step) − 1。不设滞后
     等于把重叠观测当独立观测，标准误被低估。
  2. **朴素 t 与调整后 t 都报**。只报一个都会误导：只报朴素 t 会让人以为
     「再多攒几期就显著」；只报调整后 t 则看不到差了多少。
  3. **多重检验的门槛要按试验次数抬高**。挑最好的那组参数报告，等于做了
     N 次检验；不抬高门槛就是把运气记成能力。
"""
from __future__ import annotations

import math

import numpy as np

EULER = 0.5772156649015329


def nw_t(x, lag: int | None = None):
    """Newey-West（Bartlett 核）调整后的 t 值。

    朴素 t = mean/se 把每一期当成独立观测。但相邻期的标签/持仓有重叠，
    序列存在正自相关 —— 正自相关会让真实标准误比朴素估计大，朴素 t 被高估。

    注意：**只有自相关为正时 NW-t 才更小**。样本里各阶自协方差之和为负
    （白噪声里也会出现）时，NW 的标准误反而更小、t 更大。所以这里不能写成
    「一定 ≤ 朴素 t」—— 那是个会被白噪声打破的断言。正确用法是把两条 t
    都报出来：NW 明显更小，说明「显著」主要来自自相关，不是来自样本。
    """
    a = np.asarray(list(x), dtype=float)
    n = len(a)
    if n < 3:
        return None
    mu = float(a.mean())
    e = a - mu
    if lag is None:
        # Newey-West(1994) 的经验带宽
        lag = max(1, int(round(4.0 * (n / 100.0) ** (2.0 / 9.0))))
    lag = max(0, min(int(lag), n - 1))
    var = float(np.dot(e, e) / n)
    for k in range(1, lag + 1):
        w = 1.0 - k / (lag + 1.0)
        var += 2.0 * w * float(np.dot(e[k:], e[:-k]) / n)
    if var <= 0:
        return None
    return mu / math.sqrt(var / n)


def nw_lag(horizon: int, step: int) -> int:
    """标签重叠导致的滞后阶数。

    horizon=10 / step=5 → 1（相邻两期的标签窗口重叠 5 天，跨一个采样间隔）；
    horizon=5 / step=1 → 4（日频采样，标签跨 5 天，重叠 4 天）。

    最小返回 0：日频 + horizon=1 时标签完全不重叠，不需要调整。
    """
    h = max(1, int(horizon or 1))
    s = max(1, int(step or 1))
    return max(0, int(math.ceil(h / float(s))) - 1)


def norm_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def norm_ppf(p: float) -> float:
    """逆正态 CDF（Peter Acklam 有理逼近，相对误差 < 1.2e-9）。

    只为了算多重检验的临界 t 值，所以不引 scipy —— 这个项目刻意不用
    scipy，一装就是几十兆，而这里只需要一个反函数。
    """
    if not (0.0 < p < 1.0):
        return float("nan")
    a = (-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02,
         1.383577518672690e+02, -3.066479806614716e+01, 2.506628277459239e+00)
    b = (-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02,
         6.680131188771972e+01, -1.328068155288572e+01)
    c = (-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00,
         -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00)
    d = (7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00,
         3.754408661907416e+00)
    plow, phigh = 0.02425, 1.0 - 0.02425
    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
               ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
    if p > phigh:
        q = math.sqrt(-2.0 * math.log(1.0 - p))
        return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
                ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
    q = p - 0.5
    r = q * q
    return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / \
           (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)


def bonferroni_t(n_trials: int, alpha: float = 0.05) -> float:
    """做了 n 次检验时，单次要过 α 双侧门槛所需的临界 t（正态近似）。

    n=1 → 1.96；n=5 → 2.58；n=20 → 3.02。
    这是**门槛**不是结论：它回答「在试过 n 组参数之后，一个 t=2.1 还算不算证据」。
    """
    n = max(1, int(n_trials or 1))
    return norm_ppf(1.0 - alpha / (2.0 * n))


def deflated_sharpe(rets, n_trials: int, var_sr: float | None = None) -> dict | None:
    """Bailey & López de Prado (2014) 的 Deflated Sharpe Ratio。

    rets     : 每期收益序列（**不是年化**，一期 = 一个持仓期）
    n_trials : 已尝试的参数组合总数（含没有报告的那些）
    var_sr   : 各次试验 SR 的横截面方差。拿不到就退回 1/(T−1)。

    为什么需要它：IR 0.98 看着不错，但那是从 5 组参数里挑出来的最大值。
    挑选本身会让「最大值」向上偏 —— 试验越多，偶然出现的高 IR 越可能出现。
    DSR 回答的是：**在试过 N 次之后，这个 SR 还有多大概率是真的为正**。

    返回的 `dsr` 是概率（0~1），不是 t 值。习惯上 < 0.95 视为「还不足以
    证明策略有真实的正夏普」。
    """
    a = np.asarray([x for x in rets if x is not None], dtype=float)
    t_len = len(a)
    if t_len < 5:
        return None
    sd = float(a.std(ddof=1))
    # 1e-12 而不是 0：全是 0.1 这种常数序列在浮点下 std 会算出 1e-17，
    # 除以它得到一个天文数字的 SR，DSR 反而「完美通过」—— 必须当无波动处理。
    if sd <= 1e-12:
        return None
    sr = float(a.mean()) / sd                      # 每期（非年化）夏普
    # 偏度与峰度：收益分布厚尾/偏斜会改变 SR 的抽样分布
    e = a - a.mean()
    m2 = float(np.mean(e ** 2)) or 1e-12
    g3 = float(np.mean(e ** 3)) / m2 ** 1.5
    g4 = float(np.mean(e ** 4)) / m2 ** 2          # 峰度（正态 = 3）
    n = max(1, int(n_trials or 1))
    if n <= 1:
        sr0 = 0.0
    else:
        var = var_sr if (var_sr is not None and var_sr > 0) else 1.0 / (t_len - 1)
        z1 = norm_ppf(1.0 - 1.0 / n)
        z2 = norm_ppf(1.0 - 1.0 / (n * math.e))
        sr0 = math.sqrt(var) * ((1.0 - EULER) * z1 + EULER * z2)
    denom = 1.0 - g3 * sr + ((g4 - 1.0) / 4.0) * sr * sr
    if denom <= 0:
        return None
    z = (sr - sr0) * math.sqrt(t_len - 1.0) / math.sqrt(denom)
    return {"sr": round(sr, 4), "sr0": round(sr0, 4), "z": round(z, 3),
            "dsr": round(norm_cdf(z), 4), "n_trials": n, "T": t_len,
            "skew": round(g3, 3), "kurt": round(g4, 3),
            "var_sr": "empirical" if (var_sr and var_sr > 0) else "1/(T-1)"}


def multi_trial_report(rets, n_trials: int, var_sr: float | None = None) -> dict:
    """把「朴素 t / 调整后 t / Bonferroni 门槛 / DSR」打包成一份可展示的口径说明。

    全部字段可空 —— 样本太少时宁可不给，也不要给一个看着正常的数。
    """
    a = [x for x in rets if x is not None]
    n = len(a)
    t_plain = None
    if n >= 3:
        sd = float(np.std(a, ddof=1))
        if sd > 0:
            t_plain = float(np.mean(a)) / sd * math.sqrt(n)
    t_adj = nw_t(a)
    need = bonferroni_t(n_trials)
    dsr = deflated_sharpe(a, n_trials, var_sr=var_sr)
    return {
        "n": n,
        "n_trials": max(1, int(n_trials or 1)),
        "t": round(t_plain, 2) if t_plain is not None else None,
        "t_adj": round(t_adj, 2) if t_adj is not None else None,
        "t_need": round(need, 2),
        # 校正后是否还站得住：用调整后 t（自相关已扣）+ Bonferroni 门槛（挑选已扣）
        "pass_adj": bool(t_adj is not None and abs(t_adj) >= 1.96),
        "pass_bonf": bool(t_adj is not None and abs(t_adj) >= need),
        "dsr": dsr,
    }
