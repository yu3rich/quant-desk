# -*- coding: utf-8 -*-
"""simauto.py — 模拟账户的自主决策层（盘中风控 / 每日复查 / 手动下单）

分工：
  simtrade     日频：目标持仓、委托、撮合
  simintraday  盘中：撮合委托 + 做T（持仓不变赚差价）
  simauto      盘中：风控出场（止损 / 移动止盈）、每日轻量复查、手动下单

为什么风控必须单独一层：
  做T 的意图是「卖掉底仓、盘中买回，收盘持仓不变」；风控的意图是「真的减仓」。
  两者在代码上只差一个「买不买回」，在账户上差一个仓位 —— 混在一个函数里，
  以后任何一次改动都可能把「止损」变成「做T」，而页面上只表现为「持仓少了」。
"""
from __future__ import annotations

import datetime as dt
import math

import simtrade
import store

MAX_RISK_ORDERS = 8      # 一轮最多卖几只：参数配错时不至于一次清空整个账户
TRIM_OVER = 1.5          # 单票权重超过 max_w 的多少倍算「偏离过大」
MIN_WEIGHT_GAP = 0.02    # 减仓的最小绝对偏离（占总资产），否则来回摩擦


def _f(v, d: float = 0.0) -> float:
    try:
        x = float(v)
        return x if math.isfinite(x) else d
    except Exception:
        return d


def _i(v, d: int = 0) -> int:
    try:
        return int(float(v))
    except Exception:
        return d


def _now() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _order(a: dict, code: str, name: str, side: str, qty: int, px: float,
           today: str, source: str, why: str) -> int:
    return store.sim_order_put({
        "account_id": a["id"], "as_of": today, "code": code, "name": name,
        "side": side, "qty": qty, "ref_price": round(px, 3),
        "status": "approved", "source": source,
        "reason": why})


def _risk_done(aid: int, today: str) -> set[str]:
    """今天已经风控卖出过的票。

    没有这道闸门，止损条件一旦成立，每 2 分钟一轮就会再卖一次 —— 卖出本身
    不影响成本价，条件仍然成立，结果是一天之内把仓位卖光再买不回来。
    """
    rows = store.sim_order_list(_i(aid), limit=500)
    return {str(r.get("code")).zfill(6) for r in rows
            if str(r.get("source") or "") == "risk"
            and str(r.get("as_of") or "")[:10] == today
            and r.get("status") in ("pending_confirm", "approved", "filled")}


# --------------------------------------------------------------------------
# 盘中风控出场
# --------------------------------------------------------------------------

def risk_exits(a: dict, quotes: dict, today: str, now: dt.datetime | None = None,
               dry: bool = False) -> dict:
    """逐票检查止损 / 移动止盈，触发就按现价卖出全部可卖量。

    quotes: {code: {price, high, low, ...}}，来自 simintraday.quotes_for。
    只卖「昨日及以前买入」的部分（avail_of），当日买入的票即使触发也卖不出去，
    这一点必须显式返回给页面，否则用户会以为风控没生效。
    """
    now = now or dt.datetime.now()
    p = simtrade._params_of(a)
    out = {"ok": True, "sold": [], "kept": [], "checked": 0}
    if not p.get("risk_auto"):
        return {**out, "skipped": "风控自动出场已关闭"}
    sl = _f(p.get("stop_loss"), 8.0)
    tp = _f(p.get("take_profit"), 20.0)
    tr = _f(p.get("trail"), 6.0)
    pos = simtrade.positions_of(a["id"])
    if not pos:
        return {**out, "skipped": "空仓"}
    done = _risk_done(a["id"], today)
    # 今天已经卖出一半、等买回的做T：这时候再风控卖出，那笔买回会把仓位又加回来，
    # 等于「止损之后立刻买回」。先让做T 走完（尾盘强制买回），下一轮再风控。
    open_t0 = {str(r.get("code")).zfill(6) for r in store.sim_t0_list(a["id"], date=today)
               if r.get("status") == "open"}
    for pp in pos:
        code = str(pp.get("code")).zfill(6)
        q = quotes.get(code) or {}
        px = _f(q.get("price"))
        cost = _f(pp.get("cost"))
        if px <= 0 or cost <= 0:
            continue
        out["checked"] += 1
        # 持仓期最高价：用「现价与当日最高」的较大者推进，峰值只升不降。
        # 至少以成本价为起点 —— 建仓当天现价低于成本时，不能把成本当成"已经回落"。
        hi = max(px, _f(q.get("high")))
        pk = store.sim_peak_get(a["id"], code) or {}
        peak = max(_f(pk.get("peak")), hi, cost)
        if not dry:
            store.sim_peak_put({"account_id": a["id"], "code": code,
                                "peak": round(peak, 4), "date": today})
        gain = (px / cost - 1) * 100
        draw = (px / peak - 1) * 100 if peak > 0 else 0.0
        # 移动止盈的「启动」看峰值，不看当前浮盈：涨到 +25% 再回落到 +17% 时，
        # 当前 gain 已经低于 20% 了，如果拿当前 gain 当条件，这一条永远不会触发
        # （要触发得先跌回 20% 以下，而那时又不满足 ≥20%）—— 等于没做移动止盈。
        armed = peak >= cost * (1 + tp / 100.0)
        why = ""
        if gain <= -sl:
            why = "止损：现价 %.2f 较成本 %.2f 跌 %.1f%%（阈值 -%.1f%%）" % (
                px, cost, gain, sl)
        elif armed and draw <= -tr:
            why = "移动止盈：持仓期最高 %.2f（曾 +%.1f%%），现价回落 %.1f%%（阈值 -%.1f%%），当前浮盈 %+.1f%%" % (
                peak, (peak / cost - 1) * 100, draw, tr, gain)
        if not why:
            continue
        if code in done:
            out["kept"].append({"code": code, "name": pp.get("name"), "why": "今日已风控卖出过"})
            continue
        if code in open_t0:
            out["kept"].append({"code": code, "name": pp.get("name"),
                                "why": "有未买回的做T，等它走完再风控（否则止损完立刻买回）",
                                "gain": round(gain, 2)})
            continue
        avail = simtrade.avail_of(a["id"], code, today)
        if avail <= 0:
            # 当日买入的票触发止损也卖不出去，必须写清楚，否则页面上像是没反应。
            out["kept"].append({"code": code, "name": pp.get("name"),
                                "why": "当日买入，T+1 才能卖（已触发但不动作）",
                                "gain": round(gain, 2)})
            continue
        qty = int(math.floor(avail / 100) * 100)
        if qty < 100:
            continue
        if len(out["sold"]) >= MAX_RISK_ORDERS:
            out["capped"] = True
            break
        oid = _order(a, code, str(pp.get("name") or ""), "sell", qty, px, today,
                     "risk", "风控出场：" + why)
        r = simtrade.fill_now(oid, qty, px, today, note="风控出场（%s）" % (
            "止损" if gain <= -sl else "移动止盈"))
        if not r.get("ok"):
            store.sim_order_update(oid, {"status": "cancelled",
                                         "note": (r.get("error") or "")[:200]})
            out.setdefault("failed", []).append({"code": code, "why": r.get("error")})
            continue
        left = int(pp.get("qty")) - qty
        if left <= 0:
            store.sim_peak_del(a["id"], code)
        out["sold"].append({"ok": True, "code": code, "name": pp.get("name"),
                            "qty": qty, "px": round(px, 4), "gain": round(gain, 2),
                            "draw": round(draw, 2), "why": why})
    if out["sold"] or out["kept"]:
        if not dry:
            store.sim_decision_put({"account_id": a["id"], "as_of": today, "kind": "risk",
                                    "at": now.strftime("%Y-%m-%d %H:%M:%S"),
                                    "payload": {"sold": out["sold"],
                                                "kept": out["kept"],
                                                "stop_loss": sl, "take_profit": tp,
                                                "trail": tr}})
    return out


# --------------------------------------------------------------------------
# 每日轻量复查（持有期未到时补位）
# --------------------------------------------------------------------------

def daily_review(a: dict, as_of: str = "") -> dict:
    """每日一次：只处理「已跌出候选池」「单票超配」「深度体检判负面」。

    为什么不是每天全量重算目标：全量调仓会把持有期节奏打乱，换手和费用都上去，
    而模型信号一天之间的变化大多在噪音里。轻量复查只砍掉「模型已经不想要」的票，
    补仓留给下一次正式调仓。
    """
    aid = _i(a.get("id"))
    p = simtrade._params_of(a)
    as_of = str(as_of or store.data_day() or "")[:10]
    out = {"ok": True, "sold": [], "skipped": ""}
    if not p.get("review_daily"):
        return {**out, "skipped": "每日轻量复查已关闭"}
    pos = simtrade.positions_of(aid, as_of)
    if not pos:
        return {**out, "skipped": "空仓"}
    picked = simtrade.pick_for(a, as_of)
    if not picked.get("ok"):
        return {**out, "skipped": "候选生成失败：%s" % (picked.get("error") or "")[:80]}
    keep = {str(c.get("code")).zfill(6) for c in (picked.get("picks") or [])}
    # 分母必须是「总资产」（现金 + 持仓市值），不是持仓市值之和。
    # max_w 在组合构建里的口径就是「占总资产」；拿持仓市值当分母，现金多的账户
    # 会把一只占 10% 的票看成 100%，一路减到 3%，而且页面上只显示「权重超标」。
    total = _f(a.get("cash")) + sum(_f(x.get("mv")) for x in pos)
    max_w = _f(p.get("max_w"), 0.10)
    cap_w = max_w * TRIM_OVER
    orders = []
    for pp in pos:
        code = str(pp.get("code")).zfill(6)
        mv = _f(pp.get("mv"))
        w = (mv / total) if total > 0 else 0.0
        why = ""
        if code not in keep:
            why = "已跌出候选池（%d 只入选）" % len(keep)
        elif w > cap_w and (w - max_w) >= MIN_WEIGHT_GAP:
            why = "单票权重 %.1f%% 超过上限 %.1f%%，减至上限" % (w * 100, max_w * 100)
        if not why:
            continue
        if code not in keep:
            qty = int(math.floor(int(pp.get("qty")) / 100) * 100)
        else:
            qty = int(math.floor((mv - total * max_w) / max(_f(pp.get("price")), 1e-6) / 100) * 100)
        if qty < 100:
            continue
        orders.append({"code": code, "name": pp.get("name"), "qty": qty,
                       "price": _f(pp.get("price")), "why": why})
    if not orders:
        return {**out, "skipped": "无需调整（%d 只持仓都还在池内且未超配）" % len(pos)}
    # 卖出委托：auto 模式直接 approved，等下一次盘中/次日撮合按真实价成交。
    # 这里不按现价立刻成交 —— 复查在收盘后跑，手上没有盘中价，用收盘价成交等于
    # 假设「收盘那一刻一定成交」，而真实盘里你只能在下一分钟排队。
    for o in orders:
        oid = _order(a, o["code"], str(o.get("name") or ""), "sell", o["qty"],
                     o["price"], as_of, "review", "每日复查：" + o["why"])
        out["sold"].append({"id": oid, "code": o["code"], "name": o.get("name"),
                            "qty": o["qty"], "why": o["why"]})
    store.sim_decision_put({"account_id": aid, "as_of": as_of, "kind": "review",
                            "payload": {"sold": out["sold"],
                                        "picks": len(keep)}})
    return out


def daily_review_all(aids: list[int] | None = None, as_of: str = "") -> dict:
    """对所有（或指定的）运行中账户跑每日轻量复查。

    只在「正式调仓被持有期挡住」的账户上跑：正式调仓那天已经全量重算过目标，
    再跑一次复查只会把刚生成的买单又撤掉。
    """
    out = []
    for a in store.sim_account_list():
        if str(a.get("status") or "active") != "active":
            continue
        if aids is not None and a["id"] not in aids:
            continue
        try:
            r = daily_review(a, as_of)
        except Exception as e:                          # noqa: BLE001
            r = {"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:160])}
        out.append({"id": a["id"], "name": a.get("name"), "ok": r.get("ok"),
                    "sold": len(r.get("sold") or []),
                    "skipped": r.get("skipped") or "", "error": r.get("error") or ""})
    return {"ok": True, "accounts": out,
            "sold": sum(x.get("sold") or 0 for x in out)}


# --------------------------------------------------------------------------
# 手动下单 / 暂停
# --------------------------------------------------------------------------

def manual_order(aid: int, code: str, side: str, qty: int,
                 date: str = "", now: dt.datetime | None = None) -> dict:
    """人工下单：有实时价就按现价立刻成交，没有就挂成委托等撮合。

    「支持我自主操作」不能只给一个按钮了事：人工单必须能和自动单在同一套
    费用、T+1、涨跌停校验下成交，否则手动那笔就是账外交易。
    """
    a = store.sim_account_get(_i(aid))
    if not a:
        return {"ok": False, "error": "账户不存在"}
    # 先按原样校验再补零：'60005' 补成 '060005' 也是 6 位数字，会被当成合法代码
    # 挂出去，然后在撮合里以「停牌」静默过期 —— 用户以为下单成功，其实什么也没发生。
    raw = str(code or "").strip()
    if not (len(raw) == 6 and raw.isdigit()):
        return {"ok": False, "error": "股票代码必须是 6 位数字"}
    code = raw
    side = "sell" if str(side).lower() == "sell" else "buy"
    qty = _i(qty)
    if qty <= 0:
        return {"ok": False, "error": "数量必须大于 0"}
    if qty % 100:
        return {"ok": False, "error": "数量必须是 100 股整数倍（当前 %d）" % qty}
    today = (now or dt.datetime.now()).strftime("%Y-%m-%d")
    # 先取价再校验：买入的「现金够不够」必须用真实价算，用别的票的价当参考
    # 会在价格差异大时放行一笔买不起的单，最后在 fill_now 里才失败。
    px, note = 0.0, ""
    try:
        import simintraday
        q, note = simintraday.quotes_for([code], today)
        px = _f((q.get(code) or {}).get("price"))
    except Exception as e:                              # noqa: BLE001
        note = "实时行情不可用：%s" % str(e)[:80]
    if side == "sell":
        avail = simtrade.avail_of(a["id"], code, today)
        if avail <= 0:
            return {"ok": False, "error": "没有可卖持仓（当日买入的部分 T+1 才能卖）"}
        if qty > avail:
            return {"ok": False, "error": "可卖只有 %d 股（当日买入的部分不可卖）" % avail}
    else:
        ref = px or simtrade.last_close(code)
        if ref > 0:
            need = qty * ref * 1.01
            if _f(a.get("cash")) < need:
                return {"ok": False, "error": "现金不足：这笔约需 %.0f 元，可用 %.0f 元"
                        % (need, _f(a.get("cash")))}
    name = (simtrade._names([code]) or {}).get(code) or code
    oid = _order(a, code, name, side, qty, px or 0.01, today, "manual",
                 "人工下单：%s %d 股" % ("买入" if side == "buy" else "卖出", qty))
    if px <= 0:
        return {"ok": True, "order": store.sim_order_get(oid), "filled": False,
                "note": (note or "没有实时价") + "；已挂委托，等下一次撮合"}
    r = simtrade.fill_now(oid, qty, px, today, note="人工下单（按现价成交）")
    if not r.get("ok"):
        store.sim_order_update(oid, {"status": "cancelled",
                                     "note": (r.get("error") or "")[:200]})
        return {"ok": False, "error": r.get("error") or "成交失败"}
    store.sim_decision_put({"account_id": a["id"], "as_of": today, "kind": "manual",
                            "payload": {"order_id": oid, "code": code, "side": side,
                                        "qty": qty, "price": round(px, 4)}})
    return {"ok": True, "order": store.sim_order_get(oid), "filled": True,
            "fill": r, "note": "已按现价 %.3f 成交" % px}


def pause(aid: int, paused: bool = True) -> dict:
    """暂停 / 恢复自动运行。暂停只停「自动动作」，手动下单仍然可用。"""
    r = simtrade.update({"id": _i(aid), "status": "paused" if paused else "active"})
    if not r.get("ok"):
        return r
    store.sim_decision_put({"account_id": _i(aid),
                            "as_of": dt.date.today().strftime("%Y-%m-%d"),
                            "kind": "pause",
                            "payload": {"paused": bool(paused)}})
    return {"ok": True, "status": "paused" if paused else "active",
            "note": "已暂停：不再自动下单，手动操作仍可用" if paused else "已恢复自动运行"}


# --------------------------------------------------------------------------
# 自主运行状态（页面顶部那条）
# --------------------------------------------------------------------------

def status(aid: int) -> dict:
    """回答三个问题：在不在自动跑、今天做了什么、为什么没动作。"""
    a = store.sim_account_get(_i(aid))
    if not a:
        return {"ok": False, "error": "账户不存在"}
    p = simtrade._params_of(a)
    today = dt.date.today().strftime("%Y-%m-%d")
    orders = [o for o in store.sim_order_list(a["id"], limit=500)
              if str(o.get("as_of") or "")[:10] == today
              or str(o.get("filled_at") or "")[:10] == today]
    risk = [o for o in orders if str(o.get("source") or "") == "risk"]
    t0 = store.sim_t0_list(a["id"], date=today)
    try:
        due, due_why = simtrade._due(a, store.data_day() or today)
    except Exception:
        due, due_why = True, ""
    try:
        import simintraday
        phase = simintraday.phase()
        in_session = simintraday.in_session()
        phase_label = simintraday.PHASE_LABEL.get(phase, "休市")
    except Exception:
        phase, in_session, phase_label = "", False, "休市"
    if str(a.get("status")) != "active":
        why = "账户已暂停（手动操作仍可用）"
    elif not in_session:
        # phase 是 pre/am/noon/pm/tail/post 这类内部码，直接拼进句子会变成
        # 「非交易时段（noon）」，用户读不懂 —— 这行是状态条正文，必须给人看。
        why = "非交易时段（%s），盘中风控与做T 在 9:25~15:00 自动运行" % phase_label
    elif not p.get("risk_auto") and not p.get("t0_auto"):
        why = "风控与做T 都已关闭，只在每日调仓时动仓"
    elif due_why and not due:
        # due_why 本身已经是「持有期未到：…」的完整句子，再加一层「持有期内：」
        # 会变成「持有期内：持有期未到：距上次调仓 1 天 < 14 天」，读起来像两个人
        # 各说了一半。这里直接用它，只补一句「这段时间靠什么在动」。
        why = "%s；盘中仍会按止损/止盈出场" % due_why
    else:
        why = "运行中：每分钟检查风控与做T"
    return {"ok": True, "id": a["id"], "name": a.get("name"),
            "enabled": str(a.get("status")) == "active",
            "auto_mode": "auto", "in_session": in_session,
            "phase": phase, "why": why,
            "due": due, "due_why": due_why,
            "params": {k: p.get(k) for k in ("risk_auto", "stop_loss", "take_profit",
                                             "trail", "review_daily", "t0_auto",
                                             "source")},
            "llm": p.get("llm") or {},
            "today": {"orders": len(orders), "risk": len(risk),
                      "t0": len(t0),
                      "risk_items": [{"code": o["code"], "name": o.get("name"),
                                      "qty": o["qty"], "px": o.get("fill_price"),
                                      "reason": o.get("reason")}
                                     for o in risk[-8:]]}}
