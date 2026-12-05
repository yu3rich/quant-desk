# -*- coding: utf-8 -*-
"""wind.py — 行业风向与市场状态

两件事，都只做「解释」，**不进 24 因子、不进选股打分**。

为什么进不了截面因子：
  ETF 份额是行业级数据 —— 同一行业的所有股票拿到的是同一个数。塞进截面因子后做
  行业中性化，这一列的方差直接归零，等于给每只票加了个常数，模型学不到任何东西。
  股指期货基差更极端，全市场只有一个值。它们的正确位置是解释层：
  解释「这一列票为什么一起涨/一起跌」，以及「模型什么时候会集体失灵」。

方向陷阱（必须跟着数字一起说，否则用户会按直觉反着用）：
  ETF 份额增加 ≠ 基本面变好。2018 年后 ETF 持有人散户化，份额增长主要是动量追逐；
  实证里多头组合恰恰是「份额减少较多的行业」（2015-05~2026-09 年化超额 5.2%、
  胜率 61.6%，同花顺行业轮动月报）。所以「被买」只能读成「拥挤度在上升」，
  不能读成「看好」。

贴水口径：
  基差率 = (期货 / 现货 − 1) × 100，负数即贴水。年化贴水 = 基差率 × 365 ÷ 剩余天数。

  **剩余天数按「当季合约」估，不是当月**。新浪的 IM0/IC0 是主力连续，而股指期货主力
  在国内长期是季月合约（流动性最好），不是最近到期的那个。第一版按当月算过，实测
  2026-12-05 得到 IM 年化贴水 66.5%、IC 53.4% —— 与研报的长期均值（IM 9.62%、IC 7.88%）
  差了七八倍。换成当季（2612 只剩 13 天，已切次季 2703，104 天）后四个品种同时落到
  2.9% / 6.7% / 8.3%，与研报口径对得上，才确认是合约选错了。
  到期前 15 个自然日内按次季算 —— 主力换月就发生在这段，不提前切会把年化凭空放大。

  另外留一道保险：年化贴水超过 40% 直接标 suspect 不下结论。合约假设一旦失效，
  宁可说「读不到」也不给一个看起来很像信号的假数字。
"""
from __future__ import annotations

import datetime as dt
import threading
import time

import etfdata
import futdata
import industry
import store

# 行业 → 对应 ETF。只映射真有行业 ETF 的行业；没映射的返回空，**不拿宽基凑数**
# （宽基份额变化说的是全市场，挂到某个行业上就是假信号）。
INDUSTRY_ETF: dict[str, tuple[str, str]] = {
    "非银金融": ("512880", "证券ETF"),
    "银行": ("512800", "银行ETF"),
    "电子": ("512480", "半导体ETF"),
    "医药生物": ("512010", "医药ETF"),
    "电力设备": ("515790", "光伏ETF"),
    "食品饮料": ("512690", "酒ETF"),
    "国防军工": ("512660", "军工ETF"),
}

# 股指期货四个品种。IF/IH 没有可靠的长跑均值出处，只报绝对值；
# IC/IM 用研报全样本均值做锚点（东证衍生品 2026-07：IC 7.88%、IM 9.62%）。
INDEX_FUT = (("IF0", "沪深300"), ("IH0", "上证50"), ("IC0", "中证500"), ("IM0", "中证1000"))
LONG_RUN = {"IC0": 7.88, "IM0": 9.62}
IM_IC_GAP = 2.76          # IM 年化贴水长期比 IC 深 2.76pp（88% 的交易日为正）

FLOW_MIN = 0.05           # 申赎净流入小于 500 万算「平」，噪声不该显示成方向
_TTL = 120
_CACHE: dict[str, tuple[float, dict]] = {}
_LOCK = threading.Lock()


# --------------------------------------------------------------------------
# 行业风向
# --------------------------------------------------------------------------

def _flow_label(flow: float | None) -> str:
    """把「净流入多少亿」压成一个词。只用描述词，不用买卖建议。"""
    if flow is None:
        return ""
    if flow >= FLOW_MIN:
        return "被买"
    if flow <= -FLOW_MIN:
        return "被卖"
    return "平"


def industry_wind(force: bool = False) -> dict:
    """每个申万一级行业一条：行业动量（全行业都有）+ ETF 份额变化（仅 7 个行业）。

    两条信息的地位不一样，返回里分开给：
      ret20/rank   —— 行情口径，31 个行业全有，靠得住
      flow/label   —— 被动资金口径，只有映射得到的行业才有，且方向是「拥挤度」不是「看好」
    """
    now = time.time()
    with _LOCK:
        hit = _CACHE.get("industry")
        if not force and hit and now - hit[0] < _TTL:
            return hit[1]

    b = etfdata.board(force)
    etfs = {r["code"]: r for r in (b.get("list") or [])}
    st = industry.strength() or {}

    # 行业动量排名：单看「+3.4%」没有参照，必须给「31 个行业里排第几」
    order = sorted(st.items(), key=lambda kv: -(kv[1].get("ret20") or -999))
    rank = {ind: i for i, (ind, _x) in enumerate(order, 1)}

    items: dict[str, dict] = {}
    for ind, x in st.items():
        code, etf_name = INDUSTRY_ETF.get(ind, ("", ""))
        e = etfs.get(code) if code else None
        flow = e.get("flow") if e else None
        items[ind] = {
            "industry": ind,
            "n": x.get("n"),
            "ret20": x.get("ret20"),
            "turn5": x.get("turn5"),
            "rank": rank.get(ind),
            "rank_of": len(st),
            "etf": code or "",
            "etf_name": etf_name,
            "flow": flow,
            "share_chg": e.get("share_chg_yi") if e else None,
            "etf_pct": e.get("pct") if e else None,
            "label": _flow_label(flow),
            # 没有对应 ETF 时把原因说出来，别让前端猜「为什么是空的」
            "note": "" if code else "无对应行业 ETF，只给行业动量",
        }

    out = {
        "ok": bool(items),
        "day": b.get("date") or "",
        "at": time.strftime("%Y-%m-%d %H:%M"),
        "items": items,
        "cover": len(INDUSTRY_ETF),
        "total": len(items),
        "share_ready": bool(b.get("share_ready")),
        # 份额变化要两个交易日才能算，而份额没有公开历史源、只能自己每天攒。
        # 把「已攒几天 / 需要几天」一起返回：否则前端只能说「待累积」，
        # 用户没法判断是在正常累积还是坏了，这类状态最容易被当成 bug。
        "share_days": _share_days(),
        "share_need": 2,
        # 方向说明跟着数据走：只有一处口径，前端别再各写一份
        "caveat": "份额增加说明被动资金在买、拥挤度在升，不等于行业变好；"
                  "实证里份额减少较多的行业反而更强。",
    }
    if not items:
        out["error"] = "行业强度读不到（本地行情缓存为空）"
    with _LOCK:
        _CACHE["industry"] = (now, out)
    return out


def _share_days() -> int:
    """映射到的行业 ETF 里，份额已留档最多的是几天。

    取最大值而不是最小值：只要有一只 ETF 攒够两天，就能证明这条链路是通的；
    取最小值会一直显示 0（某只 ETF 可能上市晚）。
    """
    try:
        return max([store.etf_share_days(c) for c, _n in INDUSTRY_ETF.values()] or [0])
    except Exception:                                  # noqa: BLE001
        return 0


# --------------------------------------------------------------------------
# 市场状态：股指期货基差
# --------------------------------------------------------------------------

def _third_friday(year: int, month: int) -> dt.date:
    """当月第三个周五。股指期货的到期日。"""
    d = dt.date(year, month, 1)
    off = (4 - d.weekday()) % 7          # weekday(): 周一 0，周五 4
    return d + dt.timedelta(days=off + 14)


def _days_to_expiry(today: dt.date | None = None) -> tuple[int, str]:
    """剩余天数 + 用的哪个季月合约。

    主力连续跟的是季月（3/6/9/12），不是最近到期那个 —— 见模块头的实测记录。
    季月到期前 15 个自然日主力已经换到下一个季月，这时按次季算。
    """
    today = today or dt.date.today()
    y, qm = today.year, ((today.month - 1) // 3 + 1) * 3
    e = _third_friday(y, qm)
    tag = "当季"
    if (e - today).days <= 15:
        qm += 3
        if qm > 12:
            qm -= 12
            y += 1
        e = _third_friday(y, qm)
        tag = "次季"
    return max(1, (e - today).days), tag


SUSPECT = 40.0            # 年化贴水超过这个数就认为合约假设失效，不下结论


def _level(discount: float | None) -> str:
    """IM 年化贴水 → 分档。阈值锚在研报全样本均值 9.62% 上，不是拍脑袋：
    低于 5% 说明小盘几乎没人对冲、环境平静；高于 15% 是 2024-02 那种流动性冲击区间。"""
    if discount is None:
        return "unknown"
    if discount > SUSPECT:
        return "suspect"
    if discount < 5:
        return "calm"
    if discount < 10:
        return "normal"
    if discount < 15:
        return "tight"
    return "stress"


LEVEL_TEXT = {
    "calm": "小盘抛压不重",
    "normal": "小盘环境正常",
    "tight": "小盘抛压偏紧",
    "stress": "小盘抛压很重",
    "suspect": "基差读数异常",
    "unknown": "基差读不到",
}


def _sentence(level: str, im: dict, gap: float | None) -> str:
    """一句话结论。数字来自计算，措辞只描述环境，不给操作建议。"""
    d = im.get("discount")
    if d is None:
        return "股指期货基差读不到，这一项暂时不下结论。"
    if level == "suspect":
        return ("基差读数异常（IM 年化贴水 %.1f%% 明显偏离常态），"
                "多半是主力合约换月、口径对不上，这一项暂时不下结论。" % d)
    head = "%s：IM 年化贴水 %.1f%%" % (LEVEL_TEXT.get(level, "小盘环境"), d)
    ref = ""
    if im.get("long_run") is not None:
        ref = "（长期均值约 %.1f%%）" % im["long_run"]
    if gap is not None and level in ("tight", "stress"):
        ref += "，IM−IC 价差 %.1fpp" % gap
    tail = {
        "calm": "对冲成本低，小盘没有明显抛压。",
        "normal": "接近长期水平，不用特别调整对候选的预期。",
        "tight": "历史上这种环境小市值因子容易集中回吐，这批候选的短期胜率要打折看。",
        "stress": "这种环境小盘因子经常集体失灵，候选名单别当成短期买入清单。",
    }.get(level, "")
    return head + ref + "。" + tail


def market_state(force: bool = False) -> dict:
    """股指期货基差 → 市场状态。给候选榜顶部那条状态栏用。"""
    now = time.time()
    with _LOCK:
        hit = _CACHE.get("market")
        if not force and hit and now - hit[0] < _TTL:
            return hit[1]

    b = futdata.board(force)
    if not b.get("ok"):
        out = {"ok": False, "error": b.get("error") or "期货行情读取失败",
               "level": "unknown", "text": "股指期货基差读不到，这一项暂时不下结论。",
               "legs": [], "gap": None}
        with _LOCK:
            _CACHE["market"] = (now, out)
        return out

    by = {r.get("code"): r for r in (b.get("list") or [])}
    days, tag = _days_to_expiry()
    legs = []
    for sym, nm in INDEX_FUT:
        r = by.get(sym) or {}
        bp = r.get("basis_pct")
        annual = None if bp is None else round(float(bp) * 365.0 / days, 2)
        legs.append({
            "code": sym, "name": nm,
            "basis_pct": None if bp is None else round(float(bp), 2),
            "annual": annual,
            # discount 是正数：年化贴水 12.3% 比 annual=-12.3 好读，也少一次符号误会
            "discount": None if annual is None else round(-annual, 2),
            "long_run": LONG_RUN.get(sym),
            "date": r.get("date") or "",
        })

    im = next((x for x in legs if x["code"] == "IM0"), {})
    ic = next((x for x in legs if x["code"] == "IC0"), {})
    gap = (None if (im.get("discount") is None or ic.get("discount") is None)
           else round(im["discount"] - ic["discount"], 2))
    level = _level(im.get("discount"))
    out = {
        "ok": True,
        "day": b.get("date") or "",
        "at": b.get("at") or time.strftime("%Y-%m-%d %H:%M"),
        "src": b.get("basis") or "",      # realtime / daily：前端据此写时间戳
        "days": days, "contract": tag,
        "legs": legs,
        "gap": gap,
        "gap_ref": IM_IC_GAP,
        "level": level,
        "level_name": LEVEL_TEXT.get(level, ""),
        "text": _sentence(level, im, gap),
        "note": ("年化贴水 = 基差率 × 365 ÷ 剩余天数，按主力连续≈%s季月合约（剩 %d 天）估算，"
                 "不是结算价口径。" % ("次" if tag == "次季" else "当", days)),
    }
    # 按日留档：贴水水位只有跟自己的历史比才有意义，攒够 20 天才给分位
    try:
        store.fut_basis_put(out["day"], legs)
        hist = store.fut_basis_hist("IM0", 250)
        if len(hist) >= 20:
            cur = im.get("discount")
            if cur is not None:
                out["pct"] = round(sum(1 for v in hist if v <= cur) / len(hist) * 100, 1)
                out["pct_n"] = len(hist)
    except Exception:
        pass                          # 留档失败不影响展示，分位就是没有
    with _LOCK:
        _CACHE["market"] = (now, out)
    return out


def status() -> dict:
    """给「关于 / 体检」用的一行摘要。"""
    iw = industry_wind()
    ms = market_state()
    return {"ok": True, "industry": {"cover": iw.get("cover"), "total": iw.get("total"),
                                     "day": iw.get("day")},
            "market": {"level": ms.get("level"), "text": ms.get("text")}}
