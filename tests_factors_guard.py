"""体检接口的自证守卫：截面不够宽时宁可不给表，也不给一张全是「—」的表。

背景（2026-12-10）：`limit` 只有 50 时，`_ic_table` 的 `len(sub) < 30` 把所有期都跳过了，
30 个因子的 IC 全是 None。页面不报错，它照常渲染出一整张「—」，读者会读成
「这批因子全废了」—— 实际只是池子不够宽。两种读法的处置相反：删因子 vs 调大 limit。

只测守卫本身（喂合成数据），不碰真实行情文件：这条判定必须与数据无关才能长期跑。
"""
import sys

import numpy as np
import pandas as pd

import factors


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print("  OK  %s" % msg)


def _frame(width: int, dates: int = 6) -> pd.DataFrame:
    """width 是每个交易日的截面只数。故意做成 width 只票，用来触发/不触发守卫。"""
    rows = []
    for d in range(dates):
        for i in range(width):
            rows.append({"date": "2026-07-%02d" % (d + 1), "code": "%06d" % i,
                         "x": float(i), "fwd": float(i) * 0.5})
    return pd.DataFrame(rows)


def test_void_when_narrow():
    """截面 20 只（<30）→ 每期都被跳过 → 所有 IC 为 None → 必须报错"""
    df = _frame(20)
    ics = factors._ic_table(df, ["x"], horizon=5, step=1)
    check(ics["x"]["ic"] is None, "截面 20 只时 IC 算不出来（前提成立）")
    msg = factors._no_ic(ics, df)
    check(msg is not None, "守卫拦下「全空」的结果")
    check("最大截面只有 20 只" in msg, "错误里写清最大截面多少只（可自证）：%s" % msg[:40])
    check("不是「这些因子全无效」" in msg, "错误里明确否认「因子全无效」这个读法")
    check("调大" in msg, "错误里给出处置：调大 limit 或拉长 days")


def test_pass_when_wide():
    """截面 40 只（≥30）→ 能算出 IC → 守卫必须放行"""
    df = _frame(40)
    ics = factors._ic_table(df, ["x"], horizon=5, step=1)
    check(ics["x"]["ic"] is not None, "截面 40 只时 IC 有值（前提成立）")
    check(factors._no_ic(ics, df) is None, "只要有任一因子算得出 IC 就放行，不误伤")


def test_partial_not_blocked():
    """只有一个因子有值、其余全空 → 也应放行。守卫只管「一个都没有」，
    不能因为个别因子缺数据就把整页毙掉。"""
    ics = {"a": {"ic": None}, "b": {"ic": 0.02}, "c": {"ic": None}}
    check(factors._no_ic(ics, _frame(20)) is None, "部分因子为空不等于整页无效")
    check(factors._no_ic({}, _frame(20)) is None, "空 dict 时不当成「全空」去报错")


def test_message_has_no_markup():
    """错误文案会被拼进 textContent，也会进 JSON；不能带 HTML，否则前端两种渲染会不一致。"""
    msg = factors._no_ic(factors._ic_table(_frame(20), ["x"]), _frame(20))
    check("<" not in msg and ">" not in msg, "错误文案是纯文本，不含尖括号")


def main():
    print("体检接口：截面不足时的自证守卫")
    tests = [test_void_when_narrow, test_pass_when_wide,
             test_partial_not_blocked, test_message_has_no_markup]
    for t in tests:
        print("\n[%s]" % t.__name__)
        t()
    print("\n全部通过 %d/%d" % (len(tests), len(tests)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
