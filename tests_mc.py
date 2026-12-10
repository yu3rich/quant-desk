"""蒙特卡洛：随机选股零分布 + 跨期合并。

这套东西要回答的问题是「这套流程整体的超额，靠运气出现的概率有多大」。
零假设不是「收益为 0」，而是「打分与收益无关」—— 那样 Top-N 就等于从同池
随机抽 N 只，而净超额恰好在减去同池等权，所以零分布的期望收益是 0。
"""
import json
import sys

import numpy as np

import review


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print("  OK  %s" % msg)


def _pool(n=300, lo=-0.05, hi=0.05):
    return np.linspace(lo, hi, n)


def _p(obs, draws, n=None):
    got = review._mc_pooled(obs, draws, n=n)
    check(got is not None, "合并结果不为 None")
    return got


def test_best_picks_are_significant():
    """挑走池子里最好的 20 只 → p 必须很小，否则这个检验没有分辨力"""
    pool = list(_pool())
    picked = pool[-20:]
    mc = review._mc_null(pool, picked, m=400)
    got = _p([mc["obs"]], [mc["draws"]], n=20)
    check(got["p"] < 0.05, "挑最好的 20 只 → p=%.4f < 0.05" % got["p"])
    check(got["beat"] > 95, "几乎全部模拟都跑输它，实际 beat=%.1f%%" % got["beat"])
    check(got["n"] == 20, "界面要显示「抽了几只」，实际 %r" % got["n"])


def test_middle_picks_are_noise():
    """挑池子中间那 20 只 → 与随机无异，p 必须落在中间，不能是 0 或 1"""
    pool = _pool()
    idx = np.arange(140, 160)
    picked = [pool[i] for i in idx]
    mc = review._mc_null(list(pool), picked, m=600)
    got = _p([mc["obs"]], [mc["draws"]])
    check(0.05 < got["p"] < 0.95, "中间 20 只 → p=%.3f 落在常规定义的噪声区" % got["p"])
    check(abs(got["q50"]) < 0.15, "运气中位 ≈ 0（单位 %%），实际 %.3f" % got["q50"])


def test_worst_picks_are_significant_negative():
    """挑最差的 20 只 → p 应接近 1（运气几乎不会这么差），不能也判「显著」"""
    pool = list(_pool())
    mc = review._mc_null(pool, pool[:20], m=400)
    got = _p([mc["obs"]], [mc["draws"]])
    check(got["p"] > 0.95, "挑最差的 20 只 → p=%.4f，方向必须与「显著为正」区分开" % got["p"])


def test_pooled_across_periods():
    """跨期合并：每期都比运气好一点点，合并后应该比单期更显著"""
    pool = list(_pool())
    one_obs, one_draw = [], []
    for _ in range(12):
        mc = review._mc_null(pool, pool[-20:], m=300)
        one_obs.append(mc["obs"])
        one_draw.append(mc["draws"])
    many = _p(one_obs, one_draw)
    few = _p(one_obs[:1], one_draw[:1])
    check(many["p"] <= few["p"], "期数多了 p 不上升（%.4f vs %.4f）" % (many["p"], few["p"]))
    check(many["periods"] == 12, "记下参与合并的期数，实际 %d" % many["periods"])


def test_degenerate_inputs():
    """池子太小 / 空 → 返回 None，不许编一个 0 或 1 出来"""
    check(review._mc_null([0.01, 0.02], [0.02], m=100) is None, "池子 2 只 → None")
    check(review._mc_null([], [], m=100) is None, "空池 → None")
    check(review._mc_pooled([], []) is None, "空输入 → None")
    check(review._mc_pooled([0.01], [np.zeros(10)]) is None,
          "模拟次数不足 50 → None（p 的分辨率不够，不如不给）")


def test_obs_is_excess_not_raw():
    """obs / 零分布必须是**相对同池等权的超额**，不是原始收益。

    实测犯过：池子整体上涨时两边都是原始收益，真机报出 obs=0.427 对 q50=0.261，
    看着像「有 0.166% 的超额」，其实是两个原始收益相减的残差。这里把池子整体
    抬高 50%，picks 取正中间那 20 只 —— 超额必须≈0，改成原始收益就会露馅。
    """
    pool = np.linspace(0.50, 0.60, 300)
    picked = [pool[i] for i in np.arange(140, 160)]
    mc = review._mc_null(list(pool), picked, m=300)
    check(abs(mc["obs"]) < 1e-9, "取中位那 20 只 → 超额≈0，实际 %.6f（若≈0.55 就是原始收益）"
          % mc["obs"])
    check(abs(float(np.median(mc["draws"]))) < 0.002,
          "零分布以 0 为中心，实际中位 %.6f" % float(np.median(mc["draws"])))


def test_json_safe():
    """落盘要过 json：np.float64 在 round-trip 后会变字符串，前端拿它做算术会静默出错"""
    pool = list(_pool())
    mc = review._mc_null(pool, pool[-20:], m=200)
    got = review._mc_pooled([mc["obs"]], [mc["draws"]])
    back = json.loads(json.dumps(got))
    for k in ("p", "q05", "q50", "q95", "obs", "beat"):
        check(isinstance(back[k], float), "%s 落盘后仍是数字，实际 %r" % (k, type(back[k]).__name__))
    check(all(back[k] == back[k] for k in ("p", "q05", "q50", "q95")), "不含 NaN")


def main():
    print("蒙特卡洛零分布（随机同池选股）")
    tests = [test_best_picks_are_significant, test_middle_picks_are_noise,
             test_worst_picks_are_significant_negative, test_pooled_across_periods,
             test_degenerate_inputs, test_obs_is_excess_not_raw,
             test_json_safe]
    for t in tests:
        print("\n[%s]" % t.__name__)
        t()
    print("\n全部通过 %d/%d" % (len(tests), len(tests)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
