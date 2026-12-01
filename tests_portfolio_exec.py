# -*- coding: utf-8 -*-
"""P0-5 / P0-6 回归：差额单必须可执行（费用符号、T+1 可卖量、现金约束）。

只用本地构造的候选与持仓，不读真实账本；plan_put 换 no-op 避免污染计划存档。
"""
import portfolio
import store

store.plan_put = lambda p: 0          # target() 会写计划存档，测试里不落库
FAILED = []


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


PICKS = [{"code": "60010%d" % i, "name": "S%d" % i, "score": 3 - i,
          "close": 10.0, "industry": "行业%d" % i} for i in range(3)]
BASE = {"mode": "equal", "topk": 3, "n_drop": 0, "turnover_cap": 1.0, "min_trade": 0}
FULL = dict(BASE, cash_floor=0.0, max_w=1.0, ind_cap=1.0)


def old_pos(avail, qty=10000):
    return [{"code": "000001", "name": "OLD", "qty": qty, "avail": avail,
             "cost": 10.0, "price": 10.0, "mv": qty * 10.0}]


def test_fee_sign():
    print("\n[P0-5 买卖费用都是现金流出]")
    r = portfolio.target(PICKS, capital=1000000, current=old_pos(3000), patch=BASE)
    fs, fb = r["fee_sell"], r["fee_buy"]
    check(fs > 0, "构造出有卖出费用的场景（fee_sell=%s）" % fs)
    check(r["cash_left"] == round(1000000 - r["invested"] - fb - fs, 0),
          "cash_left = 总资产 − 目标市值 − 买入费 − 卖出费（%s）" % r["cash_left"])
    check(abs(r["cash_left"] - (1000000 - r["invested"] - fb + fs)) > 0,
          "与旧公式（+ fee_sell）不同，符号确实被修掉")
    check("买卖费用均为现金流出" in r["note"], "页面说明写明口径")


def test_pending_when_no_avail():
    print("\n[P0-6 avail=0：整笔卖出顺延，不出现在可下发卖单里]")
    r = portfolio.target(PICKS, capital=1000000, current=old_pos(0), patch=BASE)
    sells = [x for x in r["sells"] if x["code"] == "000001"]
    check(not sells, "可卖量为 0 时没有卖单")
    check(len(r["pending"]) == 1 and r["pending"][0]["pending_qty"] == 10000,
          "10000 股全部进「待执行」（pending_qty=%s）" % r["pending_qty"])
    check(r["pending"][0]["action"] == "待执行", "待执行行不标成「卖出」")
    row = next(x for x in r["rows"]
               if x["code"] == "000001" and "pending_qty" not in x)
    check(row["action"] == "待执行" and row["delta"] == 0,
          "主行改成待执行、delta 归零（实际 %s / %s）" % (row["action"], row["delta"]))
    check(row["target_amt"] == 100000, "未卖出的老仓仍计入 invested（%s）" % row["target_amt"])


def test_partial_avail():
    print("\n[P0-6 部分可卖：卖单截到 avail，缺口单列]")
    r = portfolio.target(PICKS, capital=1000000, current=old_pos(3000), patch=BASE)
    s = [x for x in r["sells"] if x["code"] == "000001"]
    check(len(s) == 1 and s[0]["delta"] == -3000, "卖单只有 3000 股（实际 %s）" %
          (s[0]["delta"] if s else None))
    check(r["pending_qty"] == 7000, "剩余 7000 股列为待执行")
    check(any("T+1" in (x.get("note") or "") for x in r["rows"] if x["code"] == "000001"),
          "主行说明 T+1 原因")
    for x in r["sells"]:
        av = next((c["avail"] for c in old_pos(3000) if c["code"] == x["code"]), 10000)
        check(abs(x["delta"]) <= av, "%s 卖单 %s 不超过可卖量 %s" % (x["code"], x["delta"], av))


def test_cash_short_trims_buys():
    print("\n[P0-5 现金为负时按比例削减买单]")
    r = portfolio.target(PICKS, capital=99000, current=[], patch=FULL)
    check(r["cash_short"] is True, "识别出初始现金不足")
    check(r["cash_left"] >= 0, "削减后现金不再为负（%s）" % r["cash_left"])
    check(r["invested"] < 99000, "买单被削减（invested=%s）" % r["invested"])
    check("可用现金不足" in r["note"], "页面说明写明削减")
    for x in r["buys"]:
        check(x["amount"] > 0 and x["delta"] > 0, "%s 买单金额与股数为正" % x["code"])


def test_target_amt_consistent():
    print("\n[口径一致性：target_amt 与 target_qty 不打架]")
    r = portfolio.target(PICKS, capital=1000000, current=old_pos(3000), patch=BASE)
    bad = [x for x in r["rows"]
           if abs(float(x.get("target_amt") or 0) -
                  int(x.get("target_qty") or 0) * float(x.get("price") or 0)) > 1]
    check(not bad, "所有行的目标市值 = 目标股数 × 价格（异常 %d 行）" % len(bad))
    check(abs(r["invested"] - sum(float(x.get("target_amt") or 0) for x in r["rows"])) < 1,
          "invested 等于各行目标市值之和")


if __name__ == "__main__":
    test_fee_sign()
    test_pending_when_no_avail()
    test_partial_avail()
    test_cash_short_trims_buys()
    test_target_amt_consistent()
    print("\n%d 项失败" % len(FAILED))
    for m in FAILED:
        print("  - " + m)
    raise SystemExit(1 if FAILED else 0)
