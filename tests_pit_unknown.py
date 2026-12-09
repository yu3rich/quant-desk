# -*- coding: utf-8 -*-
"""P0-6（D1）：PIT 过滤对「名单里查不到的代码」不能静默放行。

原来的写法是：查不到上市/退市日就一律放行，查名单本身失败就 `return ds` 整个
跳过过滤。两种情况下页面数字完全正常，只是「当时在市」这条防线悄悄没了 ——
而幸存者偏差正是 P0-1 花了一整轮修的东西，防线不能在门口留个洞。

但「一律拒绝」也不是答案：实测 5653 只缓存里有 354 只查不到上市日（baostock
不覆盖北交所 920xxx），全拒绝等于把整个北交所抹掉，训练集反而更差、偏差方向
还不可知。所以做成三档，并且**每一档都必须留下可核对的自证**：

  keep（默认） 放行，但把放行了多少只、是哪几只写进 LAST_PIT，带到界面上
  drop         剔除这些代码的行（保守：宁可少样本，不留「未知」样本）
  raise        直接抛错（测试与严格调用方用）

验收（审计 D1）：注入一个未知代码，必须报错而非放行。
"""
import pandas as pd

import screener

FAILED = []


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


def _ds(rows):
    return pd.DataFrame(rows)


def _patch(obj, name, val):
    old = getattr(obj, name)
    setattr(obj, name, val)
    return old


# 名单里有的：600000 上市 1999-11-10，无退市日
KNOWN = {"600000": ("1999-11-10", ""), "000001": ("1991-04-03", "")}


def _with_listing(fn, windows=None, raise_it=False):
    """把 listing.windows 换成可控桩。只影响本进程，测完还原。"""
    import listing

    def fake(codes):
        if raise_it:
            raise OSError("listing.csv 读不到")
        return {c: (windows or KNOWN).get(c, ("", "")) for c in codes}

    old = _patch(listing, "windows", fake)
    try:
        return fn()
    finally:
        _patch(listing, "windows", old)


def test_unknown_raise():
    print("\n[未知代码 + raise：必须抛错，而不是放行]")
    ds = _ds([{"code": "600000", "date": "2024-05-06"},
              {"code": "999999", "date": "2024-05-06"}])
    try:
        _with_listing(lambda: screener.pit_filter(ds, on_unknown="raise"))
        check(False, "未知代码没被拒绝（审计 D1 要的就是这一条）")
    except ValueError as e:
        msg = str(e)
        check("999999" in msg, "报错要指出是哪只代码，实际：%s" % msg[:80])
        check("拒绝" in msg, "报错要写明「拒绝放行」")


def test_unknown_keep_reports():
    print("\n[未知代码 + keep（默认）：放行但必须自证放行了多少]")
    ds = _ds([{"code": "600000", "date": "2024-05-06"},
              {"code": "999999", "date": "2024-05-06"},
              {"code": "999999", "date": "2024-05-07"}])
    out = _with_listing(lambda: screener.pit_filter(ds))
    check(len(out) == 3, "默认放行，行数不变（实际 %d）" % len(out))
    check(screener.LAST_PIT.get("unknown") == ["999999"],
          "LAST_PIT 要记下未知代码，实际：%s" % screener.LAST_PIT.get("unknown"))
    check(screener.LAST_PIT.get("unknown_rows") == 2,
          "要记下受影响的样本行数（实际 %s）" % screener.LAST_PIT.get("unknown_rows"))
    check(screener.LAST_PIT.get("mode") == "keep", "要记下用的是哪一档")


def test_unknown_drop():
    print("\n[未知代码 + drop：剔除，且行数差额能对上]")
    ds = _ds([{"code": "600000", "date": "2024-05-06"},
              {"code": "999999", "date": "2024-05-06"},
              {"code": "999999", "date": "2024-05-07"}])
    out = _with_listing(lambda: screener.pit_filter(ds, on_unknown="drop"))
    check(list(out["code"]) == ["600000"], "只留下名单里查得到的")
    check(screener.LAST_PIT.get("dropped_rows") == 2,
          "剔除行数要报出来（实际 %s）" % screener.LAST_PIT.get("dropped_rows"))


def test_listing_failure_not_silent():
    print("\n[名单读不到：不能变成「过滤静默失效」]")
    ds = _ds([{"code": "600000", "date": "2024-05-06"}])
    out = _with_listing(lambda: screener.pit_filter(ds), raise_it=True)
    check(len(out) == 1, "默认仍返回数据（不让整个回测因为名单挂了而崩）")
    check("上市名单读取失败" in str(screener.LAST_PIT.get("error")),
          "但必须留下错误说明，实际：%r" % screener.LAST_PIT.get("error"))
    try:
        _with_listing(lambda: screener.pit_filter(ds, on_unknown="raise"), raise_it=True)
        check(False, "严格模式下名单读不到必须抛错")
    except OSError:
        check(True, "严格模式抛错")


def test_pit_pool_reports():
    print("\n[pit_pool：被剔掉的代码与名单错误都要可见]")
    import store
    import universe
    codes = ["600000", "000001", "200001", "920000"]   # 200001 是 B 股，市别识别不出
    old = _patch(store, "cached_codes", lambda: codes)
    try:
        pool = screener.pit_pool(0)
    finally:
        _patch(store, "cached_codes", old)
    check("200001" not in pool, "市别无法识别的代码不进池（B 股不属 A 股模型）")
    check(screener.LAST_POOL.get("excluded_market") == ["200001"],
          "但必须报出来，实际：%s" % screener.LAST_POOL.get("excluded_market"))
    check(screener.LAST_POOL.get("cached") == 4, "缓存只数要报")
    check("920000" in pool, "北交所 920xxx 要留在池里（市别识别得出，只是名单缺上市日）")


def test_meta_carries_pit():
    print("\n[训练集 meta 要带 pit_unknown，界面才说得清]")
    import io
    src = io.open("screener.py", encoding="utf-8").read()
    check('"pit_unknown"' in src, "meta 里要有 pit_unknown 计数")
    check('"pit_unknown_codes"' in src, "要能查到是哪几只")
    check('"pit_error"' in src, "名单读取失败要能带出去")
    check("按「未知放行」处理" in src, "note 里要写明这些样本方向不可知")


if __name__ == "__main__":
    test_unknown_raise()
    test_unknown_keep_reports()
    test_unknown_drop()
    test_listing_failure_not_silent()
    test_pit_pool_reports()
    test_meta_carries_pit()
    print("\n" + "=" * 60)
    if FAILED:
        print("失败 %d 项：%s" % (len(FAILED), "；".join(FAILED)))
        raise SystemExit(1)
    print("全部通过")
