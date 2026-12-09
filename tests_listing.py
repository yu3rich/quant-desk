# -*- coding: utf-8 -*-
"""退市股覆盖率的「分母」回归：回放窗口多长、窗口内缺几只。

这里的核心不是算得准，而是**分母跟着参数变**。写死「近两年」时，
窗口从 5 段开到 8 段，界面上那句话一个字都不会变，却从「已补齐」变成「有洞」——
数字没变、含义变了，最容易当成已验收。
"""
import datetime as dt
import json

import listing

FAILED = []


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


def test_lookback_shape():
    print("\n[窗口边界从参数算]")
    n = listing.lookback({"train_days": 250, "test_days": 60, "step": 60,
                          "windows": 5, "horizon": 10})
    # 250 + 5×60 + 10 + 2(embargo) + 5(warmup)
    check(n["trade_days"] == 567, "默认形状 %d 个交易日（期望 567）" % n["trade_days"])
    check(n["source"] == "最近一次样本外验收的参数" or "参数" in n["source"],
          "给了参数就写明来源：%s" % n["source"])
    check(len(str(n["from"])) == 10 and str(n["from"])[4] == "-", "起点是 YYYY-MM-DD：%s" % n["from"])
    try:
        dt.date.fromisoformat(n["from"])
        ok = True
    except Exception:
        ok = False
    check(ok, "起点是合法日期（不是「未知」这种占位）")

    more = listing.lookback({"windows": 8, "train_days": 250, "step": 60, "horizon": 10})
    check(more["trade_days"] > n["trade_days"],
          "窗口 5→8 段，需要的交易日变多：%d → %d" % (n["trade_days"], more["trade_days"]))
    check(more["from"] < n["from"], "窗口变长，起点必须更早：%s < %s" % (more["from"], n["from"]))
    long_train = listing.lookback({"train_days": 750, "windows": 8, "step": 60, "horizon": 10})
    check(long_train["from"] < more["from"], "训练期加长到 750，起点继续前移")


def test_lookback_params_first():
    print("\n[参数优先于存档]")
    real = listing.DLIST_LEDGER

    class _Ledger:
        """存档里写着「8 段 / 750 训练」，显式传参时必须无视它。"""

        def exists(self):
            return True

        def read_text(self, encoding=None):
            return json.dumps({"params": {"train_days": 750, "test_days": 60,
                                          "step": 60, "windows": 8, "horizon": 10}})

    listing.DLIST_LEDGER = _Ledger()
    try:
        mine = listing.lookback({"windows": 2, "train_days": 120, "step": 40, "horizon": 5})
        arch = listing.lookback()
    finally:
        listing.DLIST_LEDGER = real
    check(mine["trade_days"] == 120 + 2 * 40 + 5 + 2 + 5,
          "显式传参时按传的参数算：%d" % mine["trade_days"])
    check(arch["trade_days"] == 750 + 8 * 60 + 10 + 2 + 5,
          "不传参时才读存档：%d" % arch["trade_days"])
    check(mine["from"] > arch["from"], "短窗口的起点更近：%s > %s" % (mine["from"], arch["from"]))


def test_last_params_swallow():
    print("\n[存档读不到不能装死]")
    real = listing.DLIST_LEDGER
    real_json = listing.json

    class _NoFile:
        def exists(self):
            return True

        def read_text(self, encoding=None):
            raise OSError("mock")

    listing.DLIST_LEDGER = _NoFile()
    try:
        check(listing._last_wf_params() == {}, "文件读不出来 → 空字典，不抛错")
    finally:
        listing.DLIST_LEDGER = real

    class _BadJson:
        def exists(self):
            return True

        def read_text(self, encoding=None):
            return "{半截"

    listing.DLIST_LEDGER = _BadJson()
    try:
        check(listing._last_wf_params() == {}, "半截 JSON → 空字典")
    finally:
        listing.DLIST_LEDGER = real

    # 编程错误必须冒出来。第一版就是 `except Exception` 把没 import json 的
    # NameError 一起吞了，于是明明有验收记录却一直显示「默认参数」。
    listing.json = type("X", (), {"loads": staticmethod(lambda s: (_ for _ in ()).throw(NameError("json 未定义")))})
    try:
        raised = False
        try:
            listing._last_wf_params()
        except NameError:
            raised = True
        check(raised, "代码错误（NameError）不吞，直接冒出来")
    finally:
        listing.json = real_json


def _fixture():
    """假名单：窗口内 3 只（2 只有行情 1 只缺），窗口外 2 只全缺。"""
    return [
        {"code": "111111", "name": "窗口内A", "out_date": "2025-06-01", "status": "0"},
        {"code": "222222", "name": "窗口内B", "out_date": "2025-03-01", "status": "0"},
        {"code": "333333", "name": "窗口内缺", "out_date": "2025-01-01", "status": "0"},
        {"code": "444444", "name": "窗口外", "out_date": "2015-01-01", "status": "0"},
        {"code": "555555", "name": "窗口外2", "out_date": "2009-05-01", "status": "0"},
    ]


def test_coverage_window():
    print("\n[窗口内覆盖率]")
    import store
    old_del, old_cached = listing.delisted, store.cached_codes
    listing.delisted = _fixture
    store.cached_codes = lambda: ["111111", "222222", "999999"]
    try:
        c = listing.coverage({"from": "2024-12-01", "trade_days": 300})
    finally:
        listing.delisted, store.cached_codes = old_del, old_cached

    check(c["need_from"] == "2024-12-01", "窗口起点原样回传：%s" % c["need_from"])
    check(c["need_total"] == 3, "窗口内退市股 3 只（按 out_date ≥ 起点判）：%d" % c["need_total"])
    check(c["need_cached"] == 2, "其中 2 只有行情：%d" % c["need_cached"])
    check(c["need_missing"] == 1, "缺 1 只：%d" % c["need_missing"])
    check(abs(c["need_cover"] - 2 / 3) < 1e-3, "窗口覆盖率 %.4f（2/3）" % c["need_cover"])
    check(c["total"] == 5 and c["cached"] == 2, "全历史口径仍是 2/5（只作参考）")
    check(c["missing_sample"] and c["missing_sample"][0]["code"] == "333333",
          "缺的那只是一览里第一个：%s" % (c["missing_sample"][:1],))
    check(c["recent_2y"] == c["need_total"] and c["recent_cached"] == c["need_cached"],
          "旧字段（recent_*）仍可用，指向同一组窗口数字，老前端不会读到两套口径")

    # 起点推到窗口外那两只之后，分母应变大（证明分母真的跟着起点走）
    old_del, old_cached = listing.delisted, store.cached_codes
    listing.delisted = _fixture
    store.cached_codes = lambda: ["111111", "222222"]
    try:
        c2 = listing.coverage({"from": "2000-01-01"})
    finally:
        listing.delisted, store.cached_codes = old_del, old_cached
    check(c2["need_total"] == 5, "起点提前 → 窗口内 5 只（分母跟着走）：%d" % c2["need_total"])
    check(c2["need_cover"] == round(2 / 5, 4), "覆盖率随之下降：%s" % c2["need_cover"])


def test_real_ledger():
    print("\n[真实存档可读]")
    p = listing.DLIST_LEDGER
    if not p.exists():
        print("  --   本地没有 walk_forward.json，跳过")
        return
    d = json.loads(p.read_text(encoding="utf-8"))
    param = d.get("params") or {}
    got = listing._last_wf_params()
    check(set(got) == set(param), "存档里的参数能被完整读出来（键一致：%d 个）" % len(got))
    n = listing.lookback()
    check(n["source"] != "默认参数（本地还没有样本外验收记录）",
          "有验收记录时不该谎报「默认参数」")
    check(n["from"] <= dt.date.today().isoformat(), "起点早于今天")


if __name__ == "__main__":
    test_lookback_shape()
    test_lookback_params_first()
    test_last_params_swallow()
    test_coverage_window()
    test_real_ledger()
    print("\n%s" % ("全部通过" if not FAILED else "失败 %d 项：%s" % (len(FAILED), FAILED)))
    raise SystemExit(1 if FAILED else 0)
