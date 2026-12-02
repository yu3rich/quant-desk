# -*- coding: utf-8 -*-
"""账户来源适配层测试：形状对齐、字段映射、只读边界。

这里不连任何真实券商 / 客户端，全部用假模块注入：
能验证的是「映射对不对、越界接口有没有被碰到」，不是「某家券商能不能连上」。
后者只能在用户本机、装了对应客户端后实测。
"""
import io
import json
import re
import subprocess
import sys
import tempfile
import threading
import time
import types
from pathlib import Path
from unittest import mock

import acctsource as A

OK = 0
BAD = 0


def check(cond, label):
    global OK, BAD
    if cond:
        OK += 1
    else:
        BAD += 1
        print("  FAIL", label)


def tmp_cfg():
    d = tempfile.TemporaryDirectory()
    return d, Path(d.name) / "acct_source.json"


# --------------------------------------------------------------------------
# 硬边界
# --------------------------------------------------------------------------

def test_readonly():
    print("\n[只读边界：不引用任何下单接口]")
    src = io.open("acctsource.py", encoding="utf-8").read()
    # 注释里会提到这些名字（说明「不用」），只抓真实调用形式。
    calls = re.findall(r"\b(?:trader|user|client|broker)\.(\w+)\s*\(", src)
    writes = [c for c in calls if c in ("buy", "sell", "create_order", "cancel_order",
                                        "order_stock", "cancel_entrust", "login")]
    check(not writes, "没有写接口调用（%s）" % writes)
    check("from xtquant.xttrader import XtQuantTrader" in src, "xtquant 是延迟导入")
    check("import easytrader" in src and src.index("import easytrader") > src.index("def _ths_snapshot"),
          "easytrader 只在函数内导入")


def test_sources():
    print("\n[来源清单与配置白名单]")
    d, p = tmp_cfg()
    try:
        with mock.patch.object(A, "CFG_PATH", p):
            cfg = A.load_cfg()
            check(cfg["source"] == "emt", "默认东财")
            check(set(A.SOURCES) == {"emt", "qmt", "ths"}, "三个来源")
            items = A.source_list()
            check(len(items) == 3 and all("available" in x for x in items), "清单带可用性")
            A.save_cfg({"source": "qmt", "qmt": {"path": "D:/qmt/userdata_mini",
                                                 "account": "123456"},
                        "password": "hunter2", "pass_enc": "xxx"})
            saved = json.loads(p.read_text(encoding="utf-8"))
            check(saved["source"] == "qmt" and saved["qmt"]["account"] == "123456", "配置落盘")
            check("password" not in saved and "pass_enc" not in saved, "密码字段不落盘")
            check(A.load_cfg()["qmt"]["path"] == "D:/qmt/userdata_mini", "读回配置")
    finally:
        d.cleanup()


# --------------------------------------------------------------------------
# 字段归一
# --------------------------------------------------------------------------

def test_fields():
    print("\n[字段归一：代码 / 方向 / 中文列名]")
    check(A._code("600000.SH") == "600000", "QMT 带后缀的代码")
    check(A._code("sz.000001") == "000001", "带前缀的代码")
    check(A._code("") == "", "空代码")
    check(A._side("23") == "买入" and A._side("24") == "卖出", "QMT 数字方向")
    check(A._side("证券买入") == "买入" and A._side("卖出") == "卖出", "中文方向")
    check(A._day("2026/12/02 14:30:00") == "2026-12-02", "日期")
    row = {"总资产(元)": "30,000.50", "可用资金": "10000"}
    check(A._f(A._pick(row, "总资产", "总资产(元)")) == 30000.5, "括号归一 + 千分位")
    check(A._f(A._pick(row, "可用资金")) == 10000.0, "精确命中")
    check(A._f(A._pick({"金额": 1, "成交金额": 999}, "成交金额")) == 999, "精确优先于包含")


# --------------------------------------------------------------------------
# QMT 映射
# --------------------------------------------------------------------------

def test_qmt():
    print("\n[QMT：资产 / 持仓 / 委托 / 成交映射]")
    class Asset:
        total_asset = 30000.0
        cash = 10000.0
        market_value = 20000.0
        frozen_cash = 0.0

    class Pos:
        stock_code = "600000.SH"
        stock_name = "浦发银行"
        volume = 1000
        can_use_volume = 1000
        open_price = 10.0
        last_price = 12.0
        market_value = 12000.0
        profit = 2000.0

    class Order:
        order_id = "Q001"
        stock_code = "600000.SH"
        order_type = 23
        order_volume = 1000
        traded_volume = 1000
        price = 12.0
        order_status = "已成"
        order_time = "14:30:00"

    class Trade:
        stock_code = "600000.SH"
        order_type = 23
        volume = 1000
        price = 12.0
        trade_time = "14:30:00"

    class Trader:
        def __init__(self, path, session):
            self.path, self.session = path, session

        def start(self):
            pass

        def connect(self):
            return 0

        def query_stock_asset(self, acc):
            return Asset()

        def query_stock_positions(self, acc):
            return [Pos()]

        def query_stock_orders(self, acc):
            return [Order()]

        def query_stock_trades(self, acc):
            return [Trade()]

    mods = {
        "xtquant": types.ModuleType("xtquant"),
        "xtquant.xttrader": types.ModuleType("xtquant.xttrader"),
        "xtquant.xttype": types.ModuleType("xtquant.xttype"),
    }
    mods["xtquant.xttrader"].XtQuantTrader = Trader
    mods["xtquant.xttype"].StockAccount = lambda acc, typ: (acc, typ)
    cfg = {"qmt": {"path": "D:/qmt/userdata_mini", "account": "123456",
                   "account_type": "STOCK", "session": 10001}}
    with mock.patch.dict(sys.modules, mods):
        r = A._qmt_snapshot(cfg)
    check(r["ok"] and r["source"] == "qmt", "快照成功")
    check(r["overview"]["total"] == 30000.0 and r["overview"]["cash"] == 10000.0, "资金")
    check(len(r["positions"]) == 1 and r["positions"][0]["code"] == "600000", "持仓代码")
    check(r["positions"][0]["qty"] == 1000 and r["positions"][0]["avail"] == 1000, "持仓数量")
    check(r["orders"][0]["side"] == "买入" and r["orders"][0]["filled"] == 1000, "委托方向与成交")
    check(r["trades"][0]["amount"] == 12000.0, "成交额")
    check("导出交割单" in r["note"], "注明只有当日明细")


# --------------------------------------------------------------------------
# 同花顺客户端映射
# --------------------------------------------------------------------------

def test_ths():
    print("\n[同花顺：客户端只读连接 + 字段映射]")
    events = []

    class User:
        balance = {"总资产": 30000.0, "可用资金": 10000.0, "持仓市值": 20000.0, "当日盈亏": 120.0}
        position = [{"证券代码": "600000", "证券名称": "浦发银行", "股票余额": 1000,
                     "可用余额": 1000, "成本价": 10.0, "市价": 12.0, "市值": 12000.0,
                     "盈亏": 2000.0, "盈亏比例(%)": 20.0}]
        today_entrusts = [{"委托编号": "T1", "证券代码": "600000", "证券名称": "浦发银行",
                           "买卖方向": "买入", "委托数量": 1000, "委托价格": 12.0,
                           "成交数量": 1000, "备注": "已成", "委托时间": "14:30:00"}]
        today_trades = [{"证券代码": "600000", "证券名称": "浦发银行", "买卖方向": "买入",
                         "成交数量": 1000, "成交均价": 12.0, "成交时间": "14:30:00",
                         "手续费": 5.0}]

        def connect(self, exe_path=None, **kw):
            events.append(("connect", exe_path, tuple(sorted(kw))))

        def login(self, *a, **kw):
            raise AssertionError("只读适配器不该调用 login")

        def buy(self, *a, **kw):
            raise AssertionError("只读适配器不该调用 buy")

    fake = types.ModuleType("easytrader")
    fake.use = lambda client: User()
    cfg = {"ths": {"client": "universal_client", "exe_path": "C:/ths/xiadan.exe", "account": ""}}
    with mock.patch.dict(sys.modules, {"easytrader": fake}):
        r = A._ths_snapshot(cfg)
    check(r["ok"] and r["source"] == "ths", "快照成功")
    check(events and events[0][0] == "connect" and events[0][1] == "C:/ths/xiadan.exe", "连接已登录客户端")
    check(len(events) == 1, "只读一次连接")
    check(r["overview"]["total"] == 30000.0 and r["overview"]["day_pnl"] == 120.0, "资金与当日盈亏")
    check(r["positions"][0]["pnl_pct"] == 20.0, "持仓收益率")
    check(r["orders"][0]["state"] == "已成" and r["orders"][0]["side"] == "买入", "委托")
    check(r["trades"][0]["fee"] == 5.0, "成交费用")


def test_ths_auto_login():
    print("\n[同花顺自动登录：账号密码走 prepare，且只做查询]")
    events = []

    class User:
        balance = {"总资产": 30000.0, "可用资金": 10000.0, "持仓市值": 20000.0}
        position = []
        today_entrusts = []
        today_trades = []

        def prepare(self, **kw):
            events.append(("prepare", kw))

        def connect(self, **kw):
            raise AssertionError("自动登录不该再走 connect")

        def login(self, *a, **kw):
            raise AssertionError("适配层不该直接调 login")

        def buy(self, *a, **kw):
            raise AssertionError("只读适配层碰了下单")

    fake = types.ModuleType("easytrader")
    fake.use = lambda client: User()
    d, p = tmp_cfg()
    try:
        with mock.patch.object(A, "CFG_PATH", p):
            A.save_cfg({"source": "ths", "ths": {
                "client": "yh_client", "account": "123456", "exe_path": "C:/yh/xiadan.exe",
                "password": "secret", "comm_password": "comm"}})
            saved = json.loads(p.read_text(encoding="utf-8"))
            check("password" not in saved["ths"] and bool(saved["ths"]["pass_enc"]),
                  "交易密码不落明文")
            check(saved["ths"]["auto_login"] is True, "填了密码即打开自动登录")
            cfg = A.load_cfg()
            with mock.patch.dict(sys.modules, {"easytrader": fake}):
                r = A._ths_snapshot(cfg)
            check(r["ok"], "自动登录快照成功：%s" % r.get("error", ""))
            check(bool(events) and events[0][0] == "prepare", "走 prepare 而不是 connect")
            kw = events[0][1]
            check(kw.get("user") == "123456" and kw.get("password") == "secret",
                  "密码解密后传给客户端")
            check(kw.get("comm_password") == "comm" and kw.get("exe_path") == "C:/yh/xiadan.exe",
                  "通讯密码与路径一并传入")
            check("自动登录" in r.get("note", ""), "快照标注登录方式")
            safe = A.safe_cfg()
            check("pass_enc" not in safe["ths"] and safe["ths"]["has_password"] is True,
                  "接口回包只说配过没有，不给密文")
            # 前端留空密码＝沿用已存密文；显式关掉 auto_login 则退回手动登录
            A.save_cfg({"ths": {"password": "", "auto_login": False}})
            check(A.load_cfg()["ths"]["auto_login"] is False, "可以关掉自动登录")
            check(A.load_cfg()["ths"]["pass_enc"] == saved["ths"]["pass_enc"],
                  "关掉自动登录不清空已存密码")
    finally:
        d.cleanup()


def test_ths_no_prepare():
    print("\n[不支持自动登录的客户端：给明确提示，不假装连上]")

    class User:
        def connect(self, **kw):
            raise AssertionError("不该静默降级到 connect")

    fake = types.ModuleType("easytrader")
    fake.use = lambda client: User()
    cfg = {"ths": {"client": "ths", "auto_login": True, "account": "123",
                   "pass_enc": A._enc("secret"), "exe_path": "C:/x.exe"}}
    with mock.patch.dict(sys.modules, {"easytrader": fake}):
        try:
            A._ths_snapshot(cfg)
            check(False, "应当抛错")
        except RuntimeError as e:
            check("不支持账号密码自动登录" in str(e), "提示人话：%s" % e)


def test_failure():
    print("\n[失败不抛异常：给上层一句人话]")
    bad = A.snapshot("不存在的来源")
    check(not bad["ok"] and "未知" in bad["error"], "未知来源")
    d, p = tmp_cfg()
    try:
        with mock.patch.object(A, "CFG_PATH", p):
            with mock.patch.dict(sys.modules, {"xtquant": None}):
                r = A.snapshot("qmt")
            check(not r["ok"], "依赖缺失时 ok=False")
            check(bool(r.get("error")), "带错误说明")
    finally:
        d.cleanup()


def test_deps_install():
    print("\n[依赖自动安装：白名单 / 当前 venv / 国内镜像 / 防重复]")
    A._install_state.clear()
    calls, gate = [], threading.Event()

    def fake_run(cmd, **kw):
        calls.append(cmd)
        gate.wait(5)
        return subprocess.CompletedProcess(cmd, 0, "Successfully installed easytrader", "")

    with mock.patch.object(A.subprocess, "run", side_effect=fake_run), \
            mock.patch.object(A, "_available", return_value=True):
        r = A.install_deps(["xtquant"])
        check(not r["ok"] and "券商" in r["error"], "xtquant 是券商包，明确拒绝自动装")
        check(not calls, "白名单外的依赖不触发 pip")
        r = A.install_deps(["easytrader"])
        check(r["ok"] and r["results"]["easytrader"]["status"] == "running", "后台安装立即返回")
        r2 = A.install_deps(["easytrader"])
        check(r2["results"]["easytrader"]["status"] == "running", "重复触发返回正在跑的状态")
        check(len(calls) == 1, "同一依赖只装一次")
        gate.set()
        for _ in range(100):
            if A.install_state("easytrader")["status"] != "running":
                break
            time.sleep(0.02)
        st = A.install_state("easytrader")
        check(st["status"] == "done" and "镜像" in st["message"], "装完状态 done 且写明镜像源")
        check(bool(st["at"]), "记录完成时间")
        cmd = calls[0]
        check(cmd[0] == sys.executable, "用当前 venv 解释器，不装进全局 Python")
        check(cmd[1:3] == ["-m", "pip"], "走 python -m pip")
        check(cmd[cmd.index("--index-url") + 1] in A.PIP_INDEXES, "国内镜像源")
        check(cmd[-1] == "easytrader" and "--yes" not in cmd, "只装白名单包")

    # 主源解析不到包（实测 pip 版本差异会触发）时自动换备用源
    A._install_state.clear()
    fallback = []

    def flaky_run(cmd, **kw):
        fallback.append(cmd)
        if "aliyun" in cmd[cmd.index("--index-url") + 1]:
            return subprocess.CompletedProcess(cmd, 1, "", "no matching distribution")
        return subprocess.CompletedProcess(cmd, 0, "Successfully installed easytrader", "")

    with mock.patch.object(A.subprocess, "run", side_effect=flaky_run), \
            mock.patch.object(A, "_available", return_value=True):
        A.install_deps(["easytrader"])
        for _ in range(100):
            if A.install_state("easytrader")["status"] != "running":
                break
            time.sleep(0.02)
        check(len(fallback) == 2, "主源失败自动切备用源")
        check(A.install_state("easytrader")["status"] == "done", "备用源装成功也算 done")

    A._install_state.clear()
    with mock.patch.object(A.subprocess, "run", return_value=subprocess.CompletedProcess(
            [], 1, "", "ERROR: no matching distribution")):
        A.install_deps(["easytrader"])
        for _ in range(100):
            if A.install_state("easytrader")["status"] != "running":
                break
            time.sleep(0.02)
        st = A.install_state("easytrader")
        check(st["status"] == "failed" and "失败" in st["message"], "pip 失败如实回状态")
    A._install_state.clear()


if __name__ == "__main__":
    test_readonly()
    test_sources()
    test_fields()
    test_qmt()
    test_ths()
    test_ths_auto_login()
    test_ths_no_prepare()
    test_failure()
    test_deps_install()
    print("\n%s：%d 项通过，%d 项失败" % ("账户来源适配层" , OK, BAD))
    raise SystemExit(1 if BAD else 0)
