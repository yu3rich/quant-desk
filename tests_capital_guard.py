# -*- coding: utf-8 -*-
"""资金流因子的两条纪律回归。

① 开关不能撒谎：`in_model` 写 true 就必须真的有 cap_* 因子在模型特征里，
   否则界面会说「已进模型」而打分完全没用它 —— 用户按这句话理解结果是错的。
② 数据源已停的因子要标出来：北向自 2024-08 起交易所停止披露个股每日持股，
   留一列 null 会被读成「数据坏了」，必须明确说是没源。

体检结论（2026-12，120 日 / 5 日前瞻 / 300 只池子）：
  cap_margin_chg  cover 91%  IC -0.051  t -1.67  n 28   ← 方向与定义相反
  cap_margin_net  cover 95%  IC  0.001  t  0.04  n 29   ← 无信息
  cap_lhb_net     cover 12%  IC  0.040  t  0.65  n 29
  cap_blk_amt     cover  9%  IC -0.179  t -3.98  n 27   ← 截面仅约 27 只，小样本假象
  cap_blk_prem    cover  9%  IC  0.137  t  1.96  n 27
  cap_north_chg   cover  0%                              ← 无数据源
结论：不进模型。本测试不重跑体检（要 3 分钟），只钉住上面两条纪律。
"""
import json

import capital

FAILED = []


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


def test_in_model_guard():
    print("\n[开关不能撒谎]")
    import screener
    real = [k for k in screener.FEATURE_KEYS if str(k).startswith("cap_")]
    check(not real, "前提：当前模型里确实没有 cap_* 因子（有的话本测试无意义）")

    before = capital.cfg()
    try:
        r = capital.save({"in_model": True})
        check(r.get("ok") is False, "没有因子进模型时，打开开关被拒绝")
        check("cap_" in (r.get("error") or ""), "拒绝理由说明了缺什么")
        check(capital.cfg().get("in_model") is False,
              "配置文件里也没被写成 true（不能只拒绝返回值、盘上却改了）")
        check(capital._in_model_for_real() is False, "事实判据与配置一致")
    finally:
        capital.save(before)


def test_guard_allows_when_really_in():
    print("\n[真接进模型后允许打开]")
    import screener
    orig = screener.FEATURE_KEYS
    before = capital.cfg()
    try:
        screener.FEATURE_KEYS = list(orig) + ["cap_margin_chg"]
        check(capital._in_model_for_real() is True, "判据认 screener 里的 cap_ 因子")
        r = capital.save({"in_model": True})
        check(r.get("ok") is True, "因子真在模型里时允许打开")
        check(capital.cfg().get("in_model") is True, "配置落盘为 true")
    finally:
        screener.FEATURE_KEYS = orig
        capital.save(before)


def test_dead_source_marked():
    print("\n[无数据源要标明]")
    meta = {x["key"]: x for x in capital.factor_meta()}
    north = meta.get("cap_north_chg") or {}
    check(bool(north.get("unavailable")), "北向因子带 unavailable 说明")
    check("2024-08" in (north.get("unavailable") or ""),
          "说明里写清是从什么时候停的")
    alive = [k for k, v in meta.items() if k != "cap_north_chg" and v.get("unavailable")]
    check(not alive, "其它 5 个因子不该被误标成无源：%s" % ",".join(alive))
    check(len(meta) == 6, "6 个因子定义齐全")


def test_config_file_not_dirty():
    print("\n[配置文件现状]")
    c = capital.cfg()
    check(c.get("in_model") is False, "in_model 保持关闭（体检结论是不进模型）")
    check(c.get("window") == 20, "窗口仍是 20 日")
    check(json.dumps(c, ensure_ascii=False), "配置可序列化")


if __name__ == "__main__":
    test_in_model_guard()
    test_guard_allows_when_really_in()
    test_dead_source_marked()
    test_config_file_not_dirty()
    print()
    if FAILED:
        print("失败 %d 项：" % len(FAILED))
        for x in FAILED:
            print("  - " + x)
        raise SystemExit(1)
    print("全部通过")
