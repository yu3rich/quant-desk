# -*- coding: utf-8 -*-
"""
实盘账户来源适配层（只读）

为什么要有这一层
----------------
`emtlink` 已经把东财证券的账户读得很完整（快照 / 历史成交 / 资金流水三层沉淀），
但它是「一家券商一套字段」。用户换到 QMT 或同花顺客户端时，复盘页就完全没数据。
这里把三家来源收敛成同一个快照形状，上面的人只看一种结构：

    emt   东财证券交易网关（emtl）        —— 账号密码直连私有网关，唯一能回流历史成交与资金流水
    qmt   迅投 QMT / MiniQMT（xtquant）  —— 券商开通 + 本地客户端登录，只有当日明细
    ths   同花顺券商客户端（easytrader）  —— 可填资金账号密码自动登录，只有当日明细

只读硬边界
----------
本模块只调用查询类接口：
    emtlink.raw_snapshot()
    trader.query_stock_asset / query_stock_positions / query_stock_orders / query_stock_trades
    user.balance / position / today_entrusts / today_trades
**不引用** create_order / cancel_order / order_stock / buy / sell 等任何写接口；
QMT 是延迟导入且连接「已登录的本地客户端」；同花顺券商版若填了账号密码，会调用
easytrader 的 prepare() 让它在**本机**启动客户端并自动填表登录 —— 这是 UI 自动化，
不是绕过券商认证的网络直连。交易密码用本机派生密钥加密落盘，明文只存在于本次调用的内存里。
历史成交与资金流水只有 emt 能拉；其他两家请从客户端导出交割单，走 realtrades 导入。

统一快照形状
------------
    {ok, source, source_label, at,
     overview: {total, cash, mv, day_pnl, exposure, currency, ...},
     positions: [{code, name, qty, avail, cost, price, mv, pnl, pnl_pct, ...}],
     orders:   [{id, date, time, code, name, side, qty, price, filled, state, ...}],
     trades:   [{date, time, code, name, side, qty, price, amount, fee}],
     note}
"""
from __future__ import annotations

import base64
import datetime as dt
import getpass
import hashlib
import json
import platform
import re
import subprocess
import sys
import threading
import uuid
from pathlib import Path

from paths import DATA

CFG_PATH = DATA / "acct_source.json"
_LOCK = threading.RLock()

SOURCES = {
    "emt": {
        "name": "东方财富证券",
        "short": "东财",
        "note": "唯一支持历史成交与资金流水回流的来源；账本沉淀仍走原来的东财同步。",
        "deps": [],
    },
    "qmt": {
        "name": "迅投 QMT / MiniQMT",
        "short": "QMT",
        "note": "券商开通量化权限后，在本机登录 QMT（极简模式 / 独立交易模式）再连；只给当日资金、持仓、委托与成交。",
        "deps": ["xtquant"],
    },
    "ths": {
        "name": "同花顺券商客户端（含定制版）",
        "short": "同花顺",
        "note": "填券商资金账号+交易密码后，easytrader 会在本机启动客户端自动登录再读取；不填密码则连接已手动登录的客户端。只给当日明细，版本升级或验证码可能导致登录失败。",
        "deps": ["easytrader"],
    },
}
THS_CLIENTS = {
    "universal_client": "通用同花顺客户端",
    "ths": "同花顺客户端",
    "yh_client": "银河双子星（同花顺版）",
    "ht_client": "华泰专业版Ⅱ",
    "htzq_client": "海通独立委托",
    "gj_client": "国金全能行 PC 版",
    "gf_client": "广发客户端",
    "wk_client": "五矿客户端",
}

DEFAULT_CFG = {
    "source": "emt",
    "qmt": {"path": "", "account": "", "account_type": "STOCK", "session": 10001},
    "ths": {"client": "universal_client", "exe_path": "", "account": "",
            "auto_login": False, "pass_enc": "", "comm_enc": ""},
}


# --------------------------------------------------------------------------
# 凭据：跟 emtlink 同一套本机派生密钥思路，但换个 namespace
# --------------------------------------------------------------------------

def _fernet():
    from cryptography.fernet import Fernet
    seed = "quantdesk::acct::%s::%s::%s" % (
        platform.node(), getpass.getuser(), uuid.getnode())
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(seed.encode("utf-8")).digest()))


def _enc(s: str) -> str:
    if not s:
        return ""
    try:
        return _fernet().encrypt(str(s).encode("utf-8")).decode("ascii")
    except Exception:
        return ""


def _dec(s: str) -> str:
    if not s:
        return ""
    try:
        return _fernet().decrypt(str(s).encode("ascii")).decode("utf-8")
    except Exception:
        return ""


# --------------------------------------------------------------------------
# 配置（只存路径 / 账号 / 客户端类型，不存密码）
# --------------------------------------------------------------------------

def load_cfg() -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CFG))       # 深拷贝，别改到默认值
    try:
        if CFG_PATH.exists():
            saved = json.loads(CFG_PATH.read_text(encoding="utf-8-sig") or "{}")
            for k in ("qmt", "ths"):
                if isinstance(saved.get(k), dict):
                    cfg[k].update({a: b for a, b in saved[k].items() if a in cfg[k]})
            if saved.get("source") in SOURCES:
                cfg["source"] = saved["source"]
    except Exception:
        pass                                        # 配置坏了就回默认，不让复盘页打不开
    return cfg


def save_cfg(patch: dict) -> dict:
    """只接受白名单字段。明文密码不落盘，先本机加密成 *_enc 再存。"""
    with _LOCK:
        cfg = load_cfg()
        src = str(patch.get("source") or "").strip()
        if src in SOURCES:
            cfg["source"] = src
        for key in ("qmt", "ths"):
            sub = patch.get(key)
            if not isinstance(sub, dict):
                continue
            for k in cfg[key]:
                if k not in sub:
                    continue
                v = sub[k]
                cfg[key][k] = int(v) if k == "session" else (
                    bool(v) if k == "auto_login" else str(v).strip())
            # 密码只在同花顺自动登录里用到；留空表示沿用已存的密文。
            if key == "ths":
                for raw, slot in (("password", "pass_enc"), ("comm_password", "comm_enc")):
                    pw = str(sub.get(raw) or "")
                    if pw:
                        cfg[key][slot] = _enc(pw)
                        cfg[key]["auto_login"] = True
                if sub.get("auto_login") is False:
                    cfg[key]["auto_login"] = False
        CFG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        return cfg


def safe_cfg() -> dict:
    """给接口/前端用：密文不出后端，只说「有没有配过」。"""
    cfg = json.loads(json.dumps(load_cfg()))
    t = cfg.get("ths") or {}
    t["has_password"] = bool(t.get("pass_enc"))
    t["has_comm"] = bool(t.get("comm_enc"))
    t.pop("pass_enc", None)
    t.pop("comm_enc", None)
    return cfg


def _available(deps: list[str]) -> bool:
    import importlib.util
    return all(importlib.util.find_spec(d) is not None for d in deps)


def source_list() -> list[dict]:
    """给下拉框用：可用性 + 配置是否齐。前端不自己猜依赖装没装。"""
    cfg = load_cfg()
    out = []
    for key, meta in SOURCES.items():
        ready = _available(meta["deps"])
        if key == "qmt":
            configured = bool(cfg["qmt"]["path"] and cfg["qmt"]["account"])
        elif key == "ths":
            configured = bool(cfg["ths"]["client"])
        else:
            try:
                import emtlink
                configured = bool(emtlink.load_cfg().get("user") and emtlink.load_cfg().get("pass_enc"))
            except Exception:
                configured = False
        out.append({
            "key": key, "name": meta["name"], "short": meta["short"],
            "note": meta["note"], "available": ready, "configured": configured,
            "deps": meta["deps"], "selected": cfg["source"] == key,
            "auto_login": bool(cfg["ths"].get("auto_login")) if key == "ths" else False,
        })
    return out


# --------------------------------------------------------------------------
# 依赖自动安装
#
# 用户选了同花顺但本机没装 easytrader 时，页面不该只丢一句「缺依赖」就完事。
# 这里在后台用**当前 venv 的解释器**走国内镜像装包，避免装进全局 Python
# 后 Flask 进程仍然 find_spec 不到。只接受白名单 key，命令用列表且不开 shell：
# 前端传来的任何字符串都不能变成命令行的一部分。xtquant 是券商发行包，
# PyPI 上没有，明确拒绝而不是假装能装。
# --------------------------------------------------------------------------

# 两个国内源轮流试：实测同一台机器上 pip 版本不同，清华源会解析不到包而阿里源正常。
PIP_INDEXES = ("https://mirrors.aliyun.com/pypi/simple/",
               "https://pypi.tuna.tsinghua.edu.cn/simple")
INSTALLABLE = {"easytrader": "easytrader"}
_install_lock = threading.RLock()
_install_state: dict[str, dict] = {}


def install_state(dep: str) -> dict:
    """给前端轮询：idle / running / done / failed。"""
    with _install_lock:
        return dict(_install_state.get(dep) or
                    {"status": "idle", "message": "", "at": ""})


def install_deps(deps: list) -> dict:
    """启动后台安装，立刻返回。同一依赖重复触发只返回正在跑的那份状态。"""
    wanted = [str(d) for d in (deps or []) if str(d) in INSTALLABLE]
    if not wanted:
        return {"ok": False,
                "error": "只支持自动安装：" + "、".join(INSTALLABLE) +
                         "。QMT 的 xtquant 需向券商索取安装包。"}
    out = {}
    for dep in wanted:
        with _install_lock:
            old = _install_state.get(dep)
            if old and old["status"] == "running":
                out[dep] = dict(old)
                continue
            _install_state[dep] = {"status": "running", "message": "正在安装…", "at": ""}
        threading.Thread(target=_install_worker, args=(dep,), daemon=True).start()
        out[dep] = dict(_install_state[dep])
    return {"ok": True, "results": out}


def _install_worker(dep: str) -> None:
    import datetime as _dt
    import importlib as _importlib

    status, tail, used = "failed", "无输出", ""
    for index in PIP_INDEXES:
        cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
               "--index-url", index, INSTALLABLE[dep]]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
            lines = [x.strip() for x in ((proc.stdout or "") + "\n" + (proc.stderr or ""))
                     .splitlines() if x.strip()]
            tail = lines[-1][:300] if lines else "无输出"
            # 装完重新扫 import 缓存：长驻进程里 find_spec 可能读到旧目录列表。
            _importlib.invalidate_caches()
            if proc.returncode == 0 and _available([dep]):
                status, used = "done", index
                break
        except Exception as e:
            tail = str(e)[:300]
    if used:
        mirror = "阿里" if "aliyun" in used else "清华"
        msg = "已从" + mirror + "镜像安装 " + dep + "：" + tail
    else:
        msg = "安装 " + dep + " 失败（阿里/清华镜像都试过）：" + tail
    with _install_lock:
        _install_state[dep] = {"status": status, "message": msg,
                               "at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}


# --------------------------------------------------------------------------
# 字段归一：三家来源的中文 / 英文列名差异都收在这里
# --------------------------------------------------------------------------

def _norm(s) -> str:
    return re.sub(r"\s+", "", re.sub(r"[（(].*?[)）]", "", str(s or ""))).strip()


def _pick(row: dict, *names):
    """先精确再包含；同一次调用里精确命中优先，避免「金额」抢「成交金额」。"""
    cells = {_norm(k): v for k, v in (row or {}).items()}
    for key in names:
        if _norm(key) in cells:
            return cells[_norm(key)]
    for key in names:
        k = _norm(key)
        if len(k) < 2:
            continue
        for name, value in cells.items():
            if k in name or name in k:
                return value
    return None


def _f(v, dp=2) -> float:
    try:
        s = str(v if v is not None else "").replace(",", "").replace("%", "").strip()
        if not s or s in ("-", "--"):
            return 0.0
        return round(float(s), dp)
    except (TypeError, ValueError):
        return 0.0


def _i(v) -> int:
    return int(_f(v, 0))


def _s(v) -> str:
    return str(v if v is not None else "").strip()


def _code(v) -> str:
    """QMT 给 600000.SH，同花顺给 600000；统一成 6 位代码。"""
    m = re.search(r"(?<!\d)(\d{6})(?!\d)", str(v or ""))
    return m.group(1) if m else ""


def _side(v) -> str:
    s = str(v or "").strip().lower()
    if s in ("23", "b", "buy", "1") or "买" in s:
        return "买入"
    if s in ("24", "s", "sell", "2") or "卖" in s:
        return "卖出"
    return "—"


def _day(v) -> str:
    m = re.search(r"(\d{4})[-/年.]?(\d{1,2})[-/月.]?(\d{1,2})", str(v or ""))
    return "%04d-%02d-%02d" % tuple(int(x) for x in m.groups()) if m else ""


def _time(v) -> str:
    m = re.search(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", str(v or ""))
    return ("%02d:%s:%s" % (int(m.group(1)), m.group(2), m.group(3) or "00")) if m else ""


def _records(obj) -> list[dict]:
    if obj is None:
        return []
    if hasattr(obj, "to_dict"):                     # pandas DataFrame
        try:
            return obj.to_dict("records")
        except Exception:
            return []
    if isinstance(obj, (list, tuple)):
        return [x if isinstance(x, dict) else vars(x) for x in obj]
    return []


def _finish(source: str, overview: dict, positions: list, orders: list,
            trades: list, note: str = "") -> dict:
    base = overview.get("total") or (overview.get("mv", 0) + overview.get("cash", 0))
    overview.setdefault("exposure", round(overview.get("mv", 0) / base * 100, 2) if base > 0 else 0.0)
    overview.setdefault("currency", "人民币")
    positions.sort(key=lambda x: -x.get("mv", 0))
    return {
        "ok": True, "source": source,
        "source_label": SOURCES[source]["name"],
        "at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "overview": overview, "positions": positions,
        "orders": orders, "trades": trades, "note": note,
    }


def _fail(source: str, err: Exception) -> dict:
    msg = str(err) or err.__class__.__name__
    return {"ok": False, "source": source, "error": msg[:400]}


# --------------------------------------------------------------------------
# 东财：直接复用已验证的 emtlink，字段本来就是统一形状
# --------------------------------------------------------------------------

def _emt_snapshot() -> dict:
    import emtlink
    snap = emtlink.raw_snapshot()
    snap["source"] = "emt"
    snap["source_label"] = SOURCES["emt"]["name"]
    snap["trades"] = snap.get("fills") or []
    snap["note"] = "历史成交 / 资金流水请使用原来的东财同步，其他来源没有这两个接口。"
    return snap


# --------------------------------------------------------------------------
# QMT：xtquant 只做查询，不启动任何下单通道
# --------------------------------------------------------------------------

def _get(obj, *names, default=0):
    for n in names:
        v = getattr(obj, n, None)
        if v is not None:
            return v
    return default


def _qmt_snapshot(cfg: dict) -> dict:
    from xtquant.xttrader import XtQuantTrader
    from xtquant.xttype import StockAccount

    c = cfg["qmt"]
    if not c["path"] or not c["account"]:
        raise ValueError("还没填 QMT 客户端 userdata_mini 路径和资金账号")
    trader = XtQuantTrader(c["path"], int(c.get("session") or 10001))
    trader.start()
    if trader.connect() != 0:
        raise RuntimeError("连不上 QMT 客户端：确认客户端已登录，且是极简模式 / 独立交易模式")
    acc = StockAccount(c["account"], c.get("account_type") or "STOCK")

    asset = trader.query_stock_asset(acc)
    if asset is None:
        raise RuntimeError("资金查询失败：检查 QMT 是否登录、资金账号是否正确")
    ov = {
        "total": _f(_get(asset, "total_asset", "m_dTotalAsset")),
        "cash": _f(_get(asset, "cash", "m_dCash")),
        "avail": _f(_get(asset, "cash", "m_dCash")),
        "mv": _f(_get(asset, "market_value", "m_dMarketValue")),
        "frozen": _f(_get(asset, "frozen_cash", "m_dFrozenCash")),
        "day_pnl": 0.0,
    }

    positions = []
    for p in (trader.query_stock_positions(acc) or []):
        code = _code(_get(p, "stock_code", "m_strCode"))
        qty = _i(_get(p, "volume", "m_nVolume"))
        if not code or qty <= 0:
            continue
        price = _f(_get(p, "last_price", "m_dLastPrice"), 4)
        cost = _f(_get(p, "open_price", "m_dOpenPrice", "avg_price"), 4)
        mv = _f(_get(p, "market_value", "m_dMarketValue")) or round(qty * price, 2)
        pnl = _f(_get(p, "profit", "m_dProfit"))
        positions.append({
            "code": code, "name": _s(_get(p, "stock_name", "m_strName")) or code,
            "qty": qty, "avail": _i(_get(p, "can_use_volume", "m_nCanUseVolume")),
            "cost": cost, "price": price, "mv": mv,
            "pnl": pnl, "pnl_pct": round(pnl / (cost * qty) * 100, 2) if cost and qty else 0.0,
        })

    orders = []
    for o in (trader.query_stock_orders(acc) or []):
        code = _code(_get(o, "stock_code", "m_strCode"))
        if not code:
            continue
        qty = _i(_get(o, "order_volume", "m_nOrderVolume"))
        filled = _i(_get(o, "traded_volume", "m_nTradedVolume"))
        price = _f(_get(o, "price", "m_dPrice"), 3)
        orders.append({
            "id": _s(_get(o, "order_id", "m_strOrderSysID")),
            "date": "", "time": _s(_get(o, "order_time", "m_strOrderTime")),
            "code": code, "name": _s(_get(o, "stock_name", "m_strName")) or code,
            "side": _side(_get(o, "order_type", "m_nOrderType")),
            "qty": qty, "price": price, "filled": filled,
            "amount": round(price * filled, 2),
            "state": _s(_get(o, "order_status", "m_nOrderStatus")),
            "fill_ratio": round(filled / qty * 100, 1) if qty else 0.0,
        })

    trades = []
    for t in (trader.query_stock_trades(acc) or []):
        code = _code(_get(t, "stock_code", "m_strCode"))
        qty = _i(_get(t, "volume", "m_nTradedVolume"))
        if not code or qty <= 0:
            continue
        price = _f(_get(t, "price", "m_dTradedPrice"), 4)
        trades.append({
            "date": "", "time": _s(_get(t, "trade_time", "m_strTradedTime")),
            "code": code, "name": _s(_get(t, "stock_name", "m_strName")) or code,
            "side": _side(_get(t, "order_type", "m_nOrderType")),
            "qty": qty, "price": price, "amount": round(qty * price, 2), "fee": 0.0,
        })
    return _finish("qmt", ov, positions, orders, trades,
                   "QMT 只提供当日明细；历史成交请从客户端导出交割单，走实盘复盘导入。")


# --------------------------------------------------------------------------
# 同花顺券商客户端：可自动登录本机客户端，或连接已登录窗口；只用只读属性
# --------------------------------------------------------------------------

def _ths_overview(bal: dict) -> dict:
    return {
        "total": _f(_pick(bal, "总资产", "资产总值", "总资产(元)")),
        "cash": _f(_pick(bal, "可用资金", "可用金额", "资金余额", "资金可用")),
        "avail": _f(_pick(bal, "可用资金", "可用金额", "资金余额")),
        "mv": _f(_pick(bal, "持仓市值", "证券市值", "股票市值")),
        "frozen": _f(_pick(bal, "冻结资金", "冻结金额")),
        "day_pnl": _f(_pick(bal, "当日盈亏", "今日盈亏", "当日收益")),
        "total_pnl": _f(_pick(bal, "累计盈亏", "浮动盈亏")),
    }


def _ths_snapshot(cfg: dict) -> dict:
    import easytrader
    c = cfg["ths"]
    client = c.get("client") or "universal_client"
    if client not in THS_CLIENTS:
        raise ValueError("不支持的客户端类型：" + client)
    user = easytrader.use(client)

    # 两种登录方式：填了账号密码就走 easytrader.prepare()（它在本机启动/连接客户端、
    # 自动填表登录）；没填则连接用户已手动登录的窗口。两条路都只做查询。
    auto = bool(c.get("auto_login") and c.get("account") and c.get("pass_enc"))
    if auto:
        if not hasattr(user, "prepare"):
            raise RuntimeError("客户端「%s」不支持账号密码自动登录，请手动登录后重试" %
                               THS_CLIENTS.get(client, client))
        if not c.get("exe_path"):
            raise ValueError("自动登录需要填下单程序路径（xiadan.exe 等）")
        user.prepare(user=c["account"], password=_dec(c["pass_enc"]),
                     exe_path=c["exe_path"], comm_password=_dec(c.get("comm_enc")) or None)
        login_note = "已用本机客户端自动登录；交易密码只用于本次登录，不上传。"
    else:
        if c.get("exe_path"):
            user.connect(exe_path=c["exe_path"])
        else:
            user.connect()
        login_note = "连接本机已登录的客户端，未使用账号密码。"

    # balance 在 easytrader 里是 dict；个别券商版返回 DataFrame。
    # 只读一次：这个属性会切客户端菜单，访问两次就是两轮 UI 操作。
    b = user.balance
    ov = _ths_overview(b if isinstance(b, dict) else ((_records(b) or [{}])[0]))

    positions = []
    for r in _records(user.position):
        code = _code(_pick(r, "证券代码", "股票代码", "代码"))
        qty = _i(_pick(r, "股票余额", "持仓数量", "当前持仓", "持仓股数"))
        if not code or qty <= 0:
            continue
        price = _f(_pick(r, "市价", "最新价", "现价"), 4)
        cost = _f(_pick(r, "成本价", "买入均价", "持仓成本"), 4)
        mv = _f(_pick(r, "市值", "持仓市值")) or round(qty * price, 2)
        pnl = _f(_pick(r, "盈亏", "浮动盈亏"))
        pct = _f(_pick(r, "盈亏比例(%)", "盈亏比例", "收益率"))
        positions.append({
            "code": code, "name": _s(_pick(r, "证券名称", "股票名称", "名称")) or code,
            "qty": qty, "avail": _i(_pick(r, "可用余额", "可卖数量", "可用数量")),
            "cost": cost, "price": price, "mv": mv,
            "pnl": pnl, "pnl_pct": pct or (round(pnl / (cost * qty) * 100, 2) if cost and qty else 0.0),
        })

    orders = []
    for r in _records(user.today_entrusts):
        code = _code(_pick(r, "证券代码", "股票代码", "代码"))
        if not code:
            continue
        qty = _i(_pick(r, "委托数量", "委托股数", "数量"))
        filled = _i(_pick(r, "成交数量", "已成数量"))
        price = _f(_pick(r, "委托价格", "价格"), 3)
        state = _s(_pick(r, "备注", "委托状态", "状态"))
        orders.append({
            "id": _s(_pick(r, "委托编号", "合同编号", "订单编号")),
            "date": "", "time": _time(_pick(r, "委托时间", "时间")),
            "code": code, "name": _s(_pick(r, "证券名称", "股票名称", "名称")) or code,
            "side": _side(_pick(r, "买卖方向", "买卖标志", "委托方向")),
            "qty": qty, "price": price, "filled": filled,
            "amount": round(price * filled, 2), "state": state,
            "fill_ratio": round(filled / qty * 100, 1) if qty else 0.0,
        })

    trades = []
    for r in _records(user.today_trades):
        code = _code(_pick(r, "证券代码", "股票代码", "代码"))
        qty = _i(_pick(r, "成交数量", "成交股数", "数量"))
        if not code or qty <= 0:
            continue
        price = _f(_pick(r, "成交均价", "成交价格", "成交价"), 4)
        trades.append({
            "date": "", "time": _time(_pick(r, "成交时间", "时间")),
            "code": code, "name": _s(_pick(r, "证券名称", "股票名称", "名称")) or code,
            "side": _side(_pick(r, "买卖方向", "买卖标志")),
            "qty": qty, "price": price, "amount": round(qty * price, 2),
            "fee": _f(_pick(r, "手续费", "佣金")),
        })
    return _finish("ths", ov, positions, orders, trades,
                   login_note + " 同花顺只给当日数据；历史成交请从客户端导出交割单，走实盘复盘导入。")


# --------------------------------------------------------------------------
# 对外入口
# --------------------------------------------------------------------------

def snapshot(source: str | None = None) -> dict:
    cfg = load_cfg()
    key = source or cfg["source"]
    if key not in SOURCES:
        return {"ok": False, "error": "未知的账户来源：" + str(key)}
    try:
        if key == "emt":
            return _emt_snapshot()
        if key == "qmt":
            return _qmt_snapshot(cfg)
        return _ths_snapshot(cfg)
    except Exception as e:                          # noqa: BLE001
        return _fail(key, e)
