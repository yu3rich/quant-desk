# -*- coding: utf-8 -*-
"""P0-6（E6 / D1）：把「只读、不越界」变成会失败的测试。

为什么值得单锁一份：这个项目对外的承诺里有两条是靠「没人这么写」维持的 ——
「不接券商、不下单」和「涨停/资讯/行业风向不进选股打分」。这类承诺不会因为
某次重构崩掉，只会因为某天顺手 `import easytrader` 加个「一键下单」按钮而破，
而那时代码照样跑、测试照样绿。

所以这里做静态 AST 扫描，而不是等运行时出事：
  1. 全仓不许出现任何下单接口的调用（create_order / order_stock / user.buy …）
  2. 涨停板、资讯、行业风向模块不许被选股/因子链路 import（它们只做解释层）
  3. 扫描器本身要能抓住注入的违规代码 —— 否则「扫出来是 0」可能只是扫错了
"""
import ast
import io
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FAILED = []


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


# --------------------------------------------------------------------------
# 下单接口黑名单
# --------------------------------------------------------------------------
# 只列**明确表示下单/撤单**的名字。不列 buy / sell —— 它们作为字符串和变量名
# 到处都是（side="buy"），扫出来全是噪声，而噪声一多这条测试就会被关掉。
ORDER_CALLS = {
    "create_order", "cancel_order", "order_stock", "place_order",
    "submit_order", "trade_stock", "buy_stock", "sell_stock",
    "cancel_entrust", "entrust", "order_value", "order_target",
}
# 交易客户端对象上的写方法。只有接收者叫这些名字时才当成下单
# （`user.balance` / `user.position` 是读，必须放行，否则测试没法用）。
TRADE_OBJ = {"user", "trader", "client", "xt", "account", "acc"}
TRADE_METHODS = {"buy", "sell", "cancel_entrust", "entrust", "prepare_order"}


def scan_source(src: str, name: str = "<src>") -> list:
    """返回 [(行号, 说明)]。纯函数，便于用注入样本自检。"""
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return [(getattr(e, "lineno", 0) or 0, "语法错误，无法扫描：%s" % e.msg)]
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            # 1) 直接调用 xxx() 或 a.xxx()
            if isinstance(f, ast.Name) and f.id in ORDER_CALLS:
                bad.append((node.lineno, "调用下单接口 %s()" % f.id))
            elif isinstance(f, ast.Attribute):
                if f.attr in ORDER_CALLS:
                    bad.append((node.lineno, "调用下单接口 .%s()" % f.attr))
                # 2) 交易客户端对象上的 buy/sell
                base = f.value
                base_name = getattr(base, "id", None) or getattr(base, "attr", None)
                if f.attr in TRADE_METHODS and base_name in TRADE_OBJ:
                    bad.append((node.lineno, "在交易对象上调用写接口 %s.%s()"
                                % (base_name, f.attr)))
        # 3) from xtquant.xttrader import ... 里取写接口
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if "xttrade" in mod or "easytrader" in mod:
                for a in node.names:
                    if a.name in ORDER_CALLS:
                        bad.append((node.lineno, "从 %s 导入写接口 %s" % (mod, a.name)))
    return bad


def py_files():
    return sorted(p for p in ROOT.glob("*.py")
                  if not p.name.startswith("_") and p.name != "tests_no_orders.py")


def test_scanner_catches_injection():
    print("\n[扫描器自检：注入一行违规 import / 调用，必须被抓到]")
    src = (
        "import easytrader\n"
        "def f():\n"
        "    user = easytrader.use('ths')\n"
        "    user.buy('600000', price=10, amount=100)\n"
        "    user.cancel_entrust('123')\n"
        "def g(trader):\n"
        "    trader.create_order('600000', 100)\n"
        "    trader.query_stock_asset()\n"          # 查询是允许的
        "from xtquant.xttrader import order_stock\n"
    )
    hits = scan_source(src, "injected")
    lines = [h[0] for h in hits]
    check(4 in lines, "注入的 user.buy 必须被抓到（否则真下了单也不会报）")
    check(5 in lines, "注入的 user.cancel_entrust 必须被抓到")
    check(7 in lines, "注入的 trader.create_order 必须被抓到")
    check(8 not in lines, "查询接口不该被误报（误报会让这条测试被关掉）")
    check(9 in lines, "from xtquant 导入 order_stock 必须被抓到")
    check(scan_source("x = 1\n") == [], "干净代码不该报")


def test_no_order_calls_anywhere():
    print("\n[全仓静态扫描：没有任何下单接口的调用或导入]")
    hits = []
    for p in py_files():
        src = io.open(p, "r", encoding="utf-8", errors="replace").read()
        for line, why in scan_source(src, p.name):
            hits.append("%s:%d %s" % (p.name, line, why))
    check(not hits, "发现 %d 处下单接口：%s" % (len(hits), "；".join(hits[:6])))


def test_acctsource_is_readonly():
    print("\n[实盘账户来源：只查询，不交易]")
    src = io.open(ROOT / "acctsource.py", encoding="utf-8").read()
    # 文档里承诺了「不引用写接口」，这里让承诺可核对
    check("不引用" in src and "create_order" in src,
          "docstring 要写明「不引用 create_order 等写接口」")
    check(scan_source(src, "acctsource.py") == [], "acctsource.py 里不能有写接口调用")
    # 三个来源都必须走「查询」路径
    for fn in ("query_stock_asset", "query_stock_positions"):
        check(fn in src, "QMT 侧要用只读查询 %s" % fn)


def test_zt_not_in_scoring():
    print("\n[涨停 / 资讯 / 行业风向：只做解释层，不进选股打分]")
    for mod in ("screener.py", "factors.py"):
        src = io.open(ROOT / mod, encoding="utf-8").read()
        for banned in ("ztboard", "newsfeed", "wind"):
            check(("import %s" % banned) not in src and ("%s." % banned) not in src,
                  "%s 不能引用 %s（那是解释层，进打分就是另一套口径）" % (mod, banned))
    # 因子清单里不能出现情绪/涨停/资讯类字段
    import screener
    bad = [k for k in screener.FEATURE_KEYS
           if any(t in k for t in ("sent", "news", "zt_", "limit_up", "wind"))]
    check(not bad, "因子清单里不该有情绪/资讯/涨停类字段，实际：%s" % bad)


def test_no_fundamental_feature():
    print("\n[P0-7 的前提：财务因子没入模 —— 入了就必须按公告日过滤]")
    # 审计的数据 #9 说「财务因子若已入模，按 announce_date ≤ as_of 过滤」。
    # 实测 24 个因子全是价量技术类，所以现在不需要 announce_date 那套。
    # 但「现在不需要」和「以后也不需要」是两件事：这条断言把它钉住 ——
    # 哪天有人把 pe_ttm / roe / 营收增速 加进 FEATURES，这条会红，
    # 而红的地方正是要补「公告日 ≤ 截面日」的地方。
    import screener
    fundamental = [k for k in screener.FEATURE_KEYS
                   if any(t in k.lower() for t in
                          ("pe_", "pb", "roe", "eps", "rev", "profit", "growth",
                           "debt", "cash_flow", "gross", "net_margin", "asset"))]
    check(not fundamental,
          "财务因子进了模型就必须按公告日过滤，当前入模清单里不能有：%s" % fundamental)
    # PE/PB 只在当期漏斗里当过滤器，不进 FEATURES
    check("pe_ttm" not in screener.FEATURE_KEYS and "pb" not in screener.FEATURE_KEYS,
          "pe_ttm / pb 只能当漏斗过滤器（当期口径），不能当模型特征")
    # 漏斗的估值层必须要求「估值日 == 截面日」，否则拿最新一期筛历史＝前视
    src = io.open(ROOT / "screener.py", encoding="utf-8").read()
    check("val_day" in src, "估值层要带 val_day 自证（跨期整层跳过）")


if __name__ == "__main__":
    test_scanner_catches_injection()
    test_no_order_calls_anywhere()
    test_acctsource_is_readonly()
    test_zt_not_in_scoring()
    test_no_fundamental_feature()
    print("\n" + "=" * 60)
    if FAILED:
        print("失败 %d 项：%s" % (len(FAILED), "；".join(FAILED)))
        raise SystemExit(1)
    print("全部通过")
