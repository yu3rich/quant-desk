# -*- coding: utf-8 -*-
"""futdata.py — 期货主力当日行情与资金走向（期货页用）

只做展示，不做交易、不做回测、不做连续合约换月。

口径：
  品种     主力连续（新浪的 RB0 / IF0 这类），不是具体月份合约
  涨跌     (最新价 − 昨结算) / 昨结算 —— 期货的交易所口径按昨结算，不是昨收盘。
           两者差得不多，但换月与涨跌停都按结算价算，混用会在关键时刻差一档。
  持仓变化 当日持仓量 − 昨日持仓量。期货零和，价格只说谁赢，持仓增减才说
           新资金是进场还是离场：价涨仓增＝多头主动进场，价涨仓减＝空头回补。
  沉淀资金 持仓量 × 合约乘数 × 最新价。这是这个品种里「压着多少钱」，
           不是成交量乘出来的流水 —— 流水一天能转好几遍，沉淀资金才是存量。
  资金净流入 持仓变化 × 合约乘数 × 最新价。**用当日价折成钱**，不是逐日累加，
           所以它和「沉淀资金的变化」会有小差异（老仓位也按新价重估了）。
           要的是「今天新进场/离场多少钱」，用当日价更直观。
  近5日净流入 同口径连加 5 个交易日，用来区分「今天突然流入」和「一直在流入」。
  基差     仅股指期货：(期货 − 现货) / 现货；负数即贴水。现货值接口里自带。
           商品不给基差 —— 螺纹钢各地报价不一、原油国际定价，没有统一现货价，
           硬凑一个数会被当成真信号用。

数据源实测（2026-12-04）：
  新浪 hq.sinajs.cn/list=nf_RB0 / nf_IF0 / nf_IM0  —— **商品与股指期货实时都可用**
      注意是 nf_ 前缀；hf_IF0 返回空串（方案初稿写错了，实测后已纠正）。
      两种字段布局不同，靠字段数区分（商品 44 个，股指 50 个）。
      股指的 [5] 不是成交额，是「成交量 × 价格」（点数·手），乘上合约乘数才是钱：
      实测 IF0 79692 手 × 300 × 3968.8 ≈ 948 亿，而 [5]×300 = 956 亿，对得上；
      [5] 本身只有 3.19 亿，直接当成交额会差两个数量级。
  新浪 json_v2 InnerFuturesNewService.getDailyKLine  —— 日线，字段
      d/o/h/l/c/v/p(持仓)/s(结算)。实时失败时用它兜底，也用来补「昨持仓」。
  东财 push2his 的期货 secid（113.rb0 / 114.IF0 / 8.IF0）—— 全部断连，不能用。

返回里带 basis="realtime" / "daily"，前端据此决定时间戳怎么写 ——
实时就写「截至 15:00」，退到日线要写清楚是哪一天的收盘值。
"""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

import requests

HDR = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"),
    "Referer": "https://finance.sina.com.cn/",
}
REALTIME = "https://hq.sinajs.cn/list="
DAILY = ("https://stock2.finance.sina.com.cn/futures/api/json_v2.php/"
         "InnerFuturesNewService.getDailyKLine?symbol=")

# (新浪主力代码, 显示名, 板块, 合约乘数)
#
# 合约乘数不是「差不多就行」的参数：沉淀资金和资金净流入全靠它折算，
# 填错一位就是十倍百倍的错。逐个对照交易所合约文本填的：
#   股指 IF/IH 300 元/点、IC/IM 200 元/点；国债 10000 元/点（面值 100 万，百元净价报价）。
#   黄金 1000 克、白银 15 千克；铜/铝/锌 5 吨、镍 1 吨、锡 1 吨；
#   螺纹/热卷 10 吨、铁矿 100 吨、焦炭 100 吨、焦煤 60 吨、锰硅 5 吨；
#   原油 1000 桶、燃油/沥青/橡胶 10 吨、PTA 5 吨、甲醇 10 吨、PP 5 吨、PVC 5 吨；
#   豆粕/豆油/棕榈/玉米/菜粕/菜油/白糖 10 吨、棉花 5 吨。
SYMBOLS = [
    ("IF0", "沪深300", "index", 300),
    ("IH0", "上证50", "index", 300),
    ("IC0", "中证500", "index", 200),
    ("IM0", "中证1000", "index", 200),
    ("AU0", "黄金", "metal", 1000),
    ("AG0", "白银", "metal", 15),
    ("CU0", "沪铜", "base", 5),
    ("AL0", "沪铝", "base", 5),
    ("ZN0", "沪锌", "base", 5),
    ("NI0", "沪镍", "base", 1),
    ("SN0", "沪锡", "base", 1),
    ("RB0", "螺纹钢", "black", 10),
    ("HC0", "热卷", "black", 10),
    ("I0", "铁矿石", "black", 100),
    ("J0", "焦炭", "black", 100),
    ("JM0", "焦煤", "black", 60),
    ("SM0", "锰硅", "black", 5),
    ("SC0", "原油", "energy", 1000),
    ("FU0", "燃油", "energy", 10),
    ("BU0", "沥青", "energy", 10),
    ("RU0", "橡胶", "energy", 10),
    ("TA0", "PTA", "energy", 5),
    ("MA0", "甲醇", "energy", 10),
    ("PP0", "聚丙烯", "energy", 5),
    ("V0", "PVC", "energy", 5),
    ("M0", "豆粕", "agri", 10),
    ("Y0", "豆油", "agri", 10),
    ("P0", "棕榈油", "agri", 10),
    ("C0", "玉米", "agri", 10),
    ("CF0", "棉花", "agri", 5),
    ("SR0", "白糖", "agri", 10),
    ("OI0", "菜油", "agri", 10),
    ("RM0", "菜粕", "agri", 10),
    ("T0", "十年国债", "rate", 10000),
    ("TF0", "五年国债", "rate", 10000),
]

BOARDS = [
    {"key": "index", "name": "股指"},
    {"key": "metal", "name": "贵金属"},
    {"key": "base", "name": "有色"},
    {"key": "black", "name": "黑色"},
    {"key": "energy", "name": "能化"},
    {"key": "agri", "name": "农产品"},
    {"key": "rate", "name": "国债"},
]

DEFAULT_N = 8
_CACHE: dict = {"at": 0.0, "data": None}
_TTL = 60
_LOCK = threading.Lock()

# 商品期货的 44 字段布局里没有「昨持仓」，只有当日持仓。要算持仓变化就得回日线
# 取前一根。但昨日持仓一整天都不变，没必要每次刷新都去拉 —— 单独缓存 10 分钟。
_DAILY_CACHE: dict[str, tuple[float, list[dict]]] = {}
_DAILY_TTL = 600
_DAILY_LOCK = threading.Lock()


def _num(x):
    try:
        v = float(x)
        return v if v == v else None          # 过滤 nan
    except Exception:
        return None


def _realtime(syms: list[str]) -> dict[str, list[str]]:
    """批量取实时报价。一次请求拿全部品种，别一只一个请求。"""
    if not syms:
        return {}
    url = REALTIME + ",".join("nf_" + s for s in syms)
    try:
        r = requests.get(url, headers=HDR, timeout=12)
        r.raise_for_status()
        r.encoding = "gbk"
        text = r.text
    except Exception:
        return {}
    out: dict[str, list[str]] = {}
    for line in text.split(";"):
        line = line.strip()
        if not line.startswith("var hq_str_nf_") or "=" not in line:
            continue
        try:
            head, body = line.split("=", 1)
            sym = head.replace("var hq_str_nf_", "").strip()
            p = body.strip().strip('"').split(",")
            if len(p) >= 20:
                out[sym] = p
        except Exception:
            continue
    return out


def _daily(sym: str) -> list[dict]:
    now = time.time()
    with _DAILY_LOCK:
        hit = _DAILY_CACHE.get(sym)
        if hit and now - hit[0] < _DAILY_TTL:
            return hit[1]
    url = DAILY + urllib.parse.quote(sym)
    try:
        r = requests.get(url, headers=HDR, timeout=12)
        r.raise_for_status()
        txt = r.text.strip()
        if not txt or txt.startswith("<") or txt[:20].find("null") >= 0:
            return []
        arr = json.loads(txt)
        arr = arr if isinstance(arr, list) else []
    except Exception:
        return []
    with _DAILY_LOCK:
        _DAILY_CACHE[sym] = (now, arr)
    return arr


def _daily_many(syms: list[str]) -> None:
    """把日线一次并发拉完再进主流程。

    串行拉 35 个品种要 10 秒以上，页面会白等；并发 8 路压到 2 秒左右。
    失败不抛 —— 补不到昨持仓就是那一列空着，不能拖垮整页。
    """
    todo = []
    now = time.time()
    with _DAILY_LOCK:
        for s in syms:
            hit = _DAILY_CACHE.get(s)
            if not (hit and now - hit[0] < _DAILY_TTL):
                todo.append(s)
    if not todo:
        return
    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(_daily, todo))


def _parse(sym: str, label: str, kind: str, mult: int, p: list[str]) -> dict | None:
    """把实时字段拆成统一结构。

    两种布局（实测逐字段对照得出，不要凭印象改）：
      商品 44 个：[0]名 [1]时间 [2]开 [3]高 [4]低 [5]最新 [9]结算 [10]昨结算
                  [13]持仓 [14]成交量 [17]日期
      股指 50 个：[0]开 [1]高 [2]低 [3]最新 [4]成交量 [5]量×价 [6]持仓 [13]昨收
                  [14]昨结算 [15]昨持仓 [36]日期 [37]时间 [48]现货指数
    """
    n = len(p)
    turnover = None
    if n >= 45:                                # 股指期货
        o, hi, lo, last = _num(p[0]), _num(p[1]), _num(p[2]), _num(p[3])
        vol, oi = _num(p[4]), _num(p[6])
        prev_close, prev_settle, prev_oi = _num(p[13]), _num(p[14]), _num(p[15])
        date = str(p[36] or "")[:10]
        spot = _num(p[48]) if len(p) > 48 else None
        vp = _num(p[5])                        # 成交量 × 价格（点数·手）
        if vp and mult:
            turnover = vp * mult
    else:                                      # 商品期货
        o, hi, lo, last = _num(p[2]), _num(p[3]), _num(p[4]), _num(p[5])
        vol, oi = _num(p[14]), _num(p[13])
        prev_settle = _num(p[10])
        prev_close = None
        prev_oi = None
        date = str(p[17] or "")[:10] if len(p) > 17 else ""
        spot = None

    if not last:
        return None
    base = prev_settle or prev_close
    pct = round((last / base - 1) * 100, 2) if base else None
    row = {
        "code": sym, "name": label, "kind": kind, "mult": mult, "date": date,
        "close": round(last, 2), "pct": pct,
        "open": None if o is None else round(o, 2),
        "high": None if hi is None else round(hi, 2),
        "low": None if lo is None else round(lo, 2),
        "oi": None if oi is None else int(oi),
        "oi_chg": None if (oi is None or prev_oi is None) else int(oi - prev_oi),
        "volume": None if vol is None else int(vol),
        "spot": None if spot is None else round(spot, 2),
        "basis_pct": None,
        "src": "realtime",
    }
    # 商品没有现成成交额，用 成交量 × 乘数 × 最新价 估 —— 和文华/同花顺的口径一致。
    if turnover is None and vol and mult:
        turnover = vol * mult * last
    row["amount"] = None if turnover is None else round(turnover / 1e8, 2)
    row["oi_value"] = None if (oi is None or not mult) else round(oi * mult * last / 1e8, 2)
    if kind == "index" and spot:
        row["basis_pct"] = round((last / spot - 1) * 100, 2)
    return row


def _from_daily(sym: str, label: str, kind: str, mult: int) -> dict | None:
    """实时拿不到时退回日线。持仓变化用相邻两根日线算。"""
    bars = _daily(sym)
    if len(bars) < 2:
        return None
    last, prev = bars[-1], bars[-2]
    close, pclose = _num(last.get("c")), _num(prev.get("c"))
    if not close or not pclose:
        return None
    oi, poi = _num(last.get("p")), _num(prev.get("p"))
    vol = _num(last.get("v"))
    row = {
        "code": sym, "name": label, "kind": kind, "mult": mult,
        "date": str(last.get("d") or "")[:10],
        "close": round(close, 2),
        "pct": round((close / pclose - 1) * 100, 2),
        "open": _num(last.get("o")), "high": _num(last.get("h")),
        "low": _num(last.get("l")),
        "oi": None if oi is None else int(oi),
        "oi_chg": None if (oi is None or poi is None) else int(oi - poi),
        "volume": None if vol is None else int(vol),
        "spot": None, "basis_pct": None, "src": "daily",
    }
    row["amount"] = None if (vol is None or not mult) else round(vol * mult * close / 1e8, 2)
    row["oi_value"] = None if (oi is None or not mult) else round(oi * mult * close / 1e8, 2)
    return row


def _prev_oi(sym: str, today: str) -> int | None:
    """商品期货补「昨持仓」：取日线里今天之前最后一根的持仓量。

    用日期比较而不是简单取倒数第二根 —— 盘中当日 bar 可能已经在日线里了，
    直接取 [-2] 会拿到「昨天的昨天」。
    """
    bars = _daily(sym)
    if not bars:
        return None
    for b in reversed(bars):
        d = str(b.get("d") or "")[:10]
        if d and today and d < today:
            v = _num(b.get("p"))
            return None if v is None else int(v)
    return None


def _flow5(sym: str, today: str, mult: int, today_flow: float | None) -> float | None:
    """近 5 个交易日资金净流入合计（今天 + 前 4 个交易日）。

    前 4 天用日线算：相邻两根的持仓差 × 当日收盘价 × 乘数。
    数据不够就返回 None —— 少一天也不假装是 5 天，否则「近5日」变成「近3日」
    却仍然按 5 日标，读数的人没法发现。
    """
    bars = _daily(sym)
    if not bars or not mult:
        return None
    before = [b for b in bars if str(b.get("d") or "")[:10] < today]
    if len(before) < 5:
        return None
    total = 0.0
    win = before[-5:]
    for i in range(1, 5):
        oi, poi = _num(win[i].get("p")), _num(win[i - 1].get("p"))
        c = _num(win[i].get("c"))
        if oi is None or poi is None or not c:
            return None
        total += (oi - poi) * mult * c
    if today_flow is not None:
        total += today_flow * 1e8
    return round(total / 1e8, 2)


def board(force: bool = False) -> dict:
    """全品种一屏：概览 + 分组 + 明细。期货页用这个。"""
    now = time.time()
    with _LOCK:
        hit = _CACHE.get("board")
        if not force and hit and now - float(_CACHE.get("board_at") or 0) < _TTL:
            return hit

    syms = [s for s, _, _, _ in SYMBOLS]
    rt = _realtime(syms)
    _daily_many(syms)

    rows, dates, n_rt = [], [], 0
    for sym, label, kind, mult in SYMBOLS:
        p = rt.get(sym)
        r = _parse(sym, label, kind, mult, p) if p else None
        if r:
            n_rt += 1
            # 商品的实时布局没有昨持仓，回日线补一次（有 10 分钟缓存）
            if r.get("oi_chg") is None and r.get("oi") is not None:
                prev = _prev_oi(sym, r.get("date") or "")
                if prev is not None:
                    r["oi_chg"] = int(r["oi"] - prev)
        else:
            r = _from_daily(sym, label, kind, mult)
        if not r:
            continue
        r["board"] = kind
        r["flow"] = (None if (r.get("oi_chg") is None or not mult)
                     else round(r["oi_chg"] * mult * r["close"] / 1e8, 2))
        r["flow5"] = _flow5(sym, r.get("date") or "", mult, r.get("flow"))
        rows.append(r)
        if r.get("date"):
            dates.append(r["date"])

    if not rows:
        with _LOCK:
            if _CACHE.get("board"):
                return _CACHE["board"]
        return {"ok": False, "error": "期货行情读取失败（新浪实时与日线均无返回）",
                "list": [], "boards": BOARDS}

    # 各品种日期不一定相同（主力合约挂牌月不同、个别品种当日未更新），
    # 取众数当整卡日期。取 MAX 会让整卡显示一个只有个别品种达到的日期。
    day = ""
    if dates:
        from collections import Counter
        day = Counter(dates).most_common(1)[0][0]

    # 只要有任意一只走了日线，就标 daily —— 混着两种口径时宁可按更保守的那个说，
    # 否则用户会以为整张表都是盘中实时值。
    basis = "realtime" if n_rt == len(rows) else "daily"

    def _sum(k):
        vals = [r[k] for r in rows if r.get(k) is not None]
        return round(sum(vals), 2) if vals else None

    ups = [r for r in rows if (r.get("pct") or 0) > 0]
    downs = [r for r in rows if (r.get("pct") or 0) < 0]
    flows = [r for r in rows if r.get("flow") is not None]
    top_in = max(flows, key=lambda r: r["flow"]) if flows else None
    top_out = min(flows, key=lambda r: r["flow"]) if flows else None

    out = {
        "ok": True,
        "at": time.strftime("%Y-%m-%d %H:%M"),
        "date": day,
        "basis": basis,
        "boards": BOARDS,
        "summary": {
            "oi_value": _sum("oi_value"),
            "flow": _sum("flow"),
            "amount": _sum("amount"),
            "n": len(rows),
            "up": len(ups), "down": len(downs),
            "flat": len(rows) - len(ups) - len(downs),
            "oi_up": len([r for r in rows if (r.get("oi_chg") or 0) > 0]),
            "top_in": None if not top_in else {
                "code": top_in["code"], "name": top_in["name"], "flow": top_in["flow"]},
            "top_out": None if not top_out else {
                "code": top_out["code"], "name": top_out["name"], "flow": top_out["flow"]},
        },
        "list": rows,
    }
    with _LOCK:
        _CACHE["board_at"] = now
        _CACHE["board"] = out
    return out


def quote(limit: int = DEFAULT_N, force: bool = False) -> dict:
    """期货主力当日行情（行情走势页那几张卡还在用）。"""
    now = time.time()
    with _LOCK:
        hit = _CACHE.get("data")
        if not force and hit and now - float(_CACHE.get("at") or 0) < _TTL:
            return hit

    picked = SYMBOLS[:max(1, limit)]
    rt = _realtime([s for s, _, _, _ in picked])

    rows, dates, n_rt = [], [], 0
    for sym, label, kind, mult in picked:
        p = rt.get(sym)
        r = _parse(sym, label, kind, mult, p) if p else None
        if r:
            n_rt += 1
            if r.get("oi_chg") is None and r.get("oi") is not None:
                prev = _prev_oi(sym, r.get("date") or "")
                if prev is not None:
                    r["oi_chg"] = int(r["oi"] - prev)
        else:
            r = _from_daily(sym, label, kind, mult)
        if r:
            rows.append(r)
            if r.get("date"):
                dates.append(r["date"])

    if not rows:
        with _LOCK:
            if _CACHE.get("data"):
                return _CACHE["data"]
        return {"ok": False, "error": "期货行情读取失败（新浪实时与日线均无返回）"}

    day = ""
    if dates:
        from collections import Counter
        day = Counter(dates).most_common(1)[0][0]

    basis = "realtime" if n_rt == len(rows) else "daily"

    out = {
        "ok": True,
        "at": time.strftime("%Y-%m-%d %H:%M"),
        "date": day,
        "basis": basis,
        "list": rows,
    }
    with _LOCK:
        _CACHE["at"] = now
        _CACHE["data"] = out
    return out
