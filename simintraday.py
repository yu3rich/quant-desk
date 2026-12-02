# -*- coding: utf-8 -*-
"""
simintraday.py — 模拟盘盘中执行层（反T / 委托盘中成交 / 收盘结算）

为什么需要这一层：
  日频链路（simtrade.plan → 次日开盘撮合）有三件事做不到：
    1) 做T 必须盘中。收盘后没有「当日高点」可卖，只能在第二天开盘赌。
    2) 开盘一字板买不进的那批单，盘中打开涨停时本可以补上，却要等到收盘才判死。
    3) 全自动账户的成交时点被推迟到 18:10，净值曲线比真实交易晚一天。

  但成交口径不能另起一套 —— 费用、整手、现金削减、涨跌停判断全部复用
  `simtrade.match(px_map=...)` 与 `simtrade.fill_now()`，否则「模拟盘的账」
  和「回测的账」会对不上，而那种偏差事后几乎查不出来。

反T 的约束（A 股 T+1 决定只能这么干）：
  先卖**昨日及以前**买进的底仓，盘中低点买回同量，收盘持仓不变。
  卖出量必须 ≤ 当日可卖量（`simtrade.avail_of`），当日买入的部分不能卖。

状态机（sim_t0 表）：
  open      已卖出、等买回
  closed    已在目标价位买回
  forced    尾盘强制买回（没等到目标价，用当时价）
  unpaired  收盘仍未买回 → 等同于减仓，必须让用户在页面上看见

默认全关（`params.t0_auto=False`）。盘中真金白银式地动仓，不该是默认态。
"""
from __future__ import annotations

import datetime as dt
import math

import simtrade
import store

# 连续竞价时段。09:25 起算是因为集合竞价撮合后就有成交价了，
# 但做T 不会在这个点动手（见 OPEN_AT）。
SESSIONS = ((9 * 60 + 25, 11 * 60 + 30), (13 * 60, 15 * 60 + 2))
OPEN_AT = 9 * 60 + 45      # 做T最早开始：太早时当日振幅还没成形，判断全是噪音
TAIL_AT = 14 * 60 + 50     # 尾盘强制买回：再晚就可能买不回来
BUYBACK_DIP = 0.008        # 比卖出价低这么多就算「买到低点」
HIGH_POS = 0.60            # 现价在当日区间的分位 ≥ 此值才算「在高位」
LOW_POS = 0.35             # 现价在当日区间的分位 ≤ 此值才算「在低位」
MAX_T0_ORDERS = 12         # 单账户单轮最多下这么多笔，防止配置错时刷单


def _f(v, d: float = 0.0) -> float:
    try:
        x = float(v)
        return x if x == x else d
    except (TypeError, ValueError):
        return d


def _i(v, d: int = 0) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return d


def in_session(now: dt.datetime | None = None) -> bool:
    """是否在 A 股连续竞价时段内（含 09:25 集合竞价快照）。"""
    now = now or dt.datetime.now()
    if now.isoweekday() > 5:
        return False
    # 交易日历不可用（返回 None）时不拦：宁可多跑一轮空转，
    # 也不要在节假日之外因为日历缺失整天不做T。
    try:
        import pipeline
        if pipeline._is_trading_day(now.strftime("%Y-%m-%d")) is False:
            return False
    except Exception:
        pass
    m = now.hour * 60 + now.minute
    return any(a <= m <= b for a, b in SESSIONS)


def phase(now: dt.datetime | None = None) -> str:
    """时段：pre / am / noon / pm / tail / post。"""
    now = now or dt.datetime.now()
    m = now.hour * 60 + now.minute
    if m < SESSIONS[0][0]:
        return "pre"
    if m <= SESSIONS[0][1]:
        return "am"
    if m < SESSIONS[1][0]:
        return "noon"
    if m < TAIL_AT:
        return "pm"
    if m <= SESSIONS[1][1]:
        return "tail"
    return "post"


# phase() 的内部码 → 给人看的中文。放这里而不是前端：这几处「非交易时段（…）」
# 是后端拼好的整句，前端再替换一遍就变成两处各改一半，迟早对不上。
PHASE_LABEL = {"pre": "开盘前", "am": "上午盘", "noon": "午间休市",
               "pm": "下午盘", "tail": "尾盘", "post": "已收盘"}


def quotes_for(codes: list[str], today: str = "") -> tuple[dict, str]:
    """只刷关注的几十只票的实时价。返回 ({code: 快照}, 说明)。

    为什么不用全市场快照：盘中每 1~2 分钟跑一轮，全市场 5000 只需要几秒，
    而账户真正关心的只有持仓 + 委托 + 待买回，通常不到 20 只。
    """
    codes = [str(c).zfill(6) for c in dict.fromkeys([c for c in codes if c])]
    if not codes:
        return {}, ""
    try:
        import spot
        r = spot.refresh(codes, merge=True)
    except Exception as e:                             # noqa: BLE001
        return {}, "实时行情刷新失败：%s" % str(e)[:100]
    if not r.get("ok"):
        return {}, "实时行情不可用：%s" % (r.get("error") or "未知原因")[:100]
    raw = spot.load()
    day = str(today or dt.date.today().strftime("%Y-%m-%d")).replace("-", "")
    out, stale = {}, 0
    for c in codes:
        x = raw.get(c) or {}
        q = {"price": _f(x.get("price")), "prev_close": _f(x.get("prev_close")),
             "open": _f(x.get("open")), "high": _f(x.get("high")),
             "low": _f(x.get("low")), "pct": _f(x.get("pct")),
             "time": str(x.get("time") or "")}
        if q["price"] <= 0:
            continue
        # 快照必须是今天的。用昨天收盘的价做今天的T，等于拿历史价成交 ——
        # 而这种错误在页面上只表现为「做T总是赚」，看不出来。
        if q["time"][:8] != day:
            stale += 1
            continue
        out[c] = q
    note = ""
    if stale and not out:
        note = "实时快照不是今天的（可能是上一交易日的收盘快照），本轮不做任何交易"
    elif stale:
        note = "%d 只快照不是今天的，已跳过" % stale
    return out, note


def _range_pct(q: dict) -> float:
    prev, hi, lo = _f(q.get("prev_close")), _f(q.get("high")), _f(q.get("low"))
    if prev <= 0 or hi <= lo:
        return 0.0
    return (hi - lo) / prev * 100


def _pos_in_range(q: dict) -> float:
    hi, lo, px = _f(q.get("high")), _f(q.get("low")), _f(q.get("price"))
    if hi <= lo:
        return 0.5
    return max(0.0, min(1.0, (px - lo) / (hi - lo)))


# --------------------------------------------------------------------------
# 落单与成交
# --------------------------------------------------------------------------

def _new_order(a: dict, code: str, name: str, side: str, qty: int, px: float,
               today: str, why: str) -> int:
    return store.sim_order_put({
        "account_id": a["id"], "as_of": today, "code": code, "name": name,
        "side": side, "qty": qty, "ref_price": round(px, 3),
        "status": "approved", "source": "t0",
        "reason": why})


def _cancel(oid: int, why: str) -> None:
    store.sim_order_update(oid, {"status": "cancelled", "decided": simtrade._now(),
                                 "note": why[:200]})


def _do_sell(a: dict, pos: dict, qty: int, px: float, today: str,
             now: dt.datetime, why: str) -> dict:
    """卖出底仓并登记一笔待买回。"""
    code = str(pos.get("code")).zfill(6)
    oid = _new_order(a, code, str(pos.get("name") or ""), "sell", qty, px,
                     today, "盘中做T卖出：" + why)
    r = simtrade.fill_now(oid, qty, px, today, note="做T卖出（反T）")
    if not r.get("ok"):
        _cancel(oid, r.get("error") or "成交失败")
        return r
    tid = store.sim_t0_put({
        "account_id": a["id"], "date": today, "code": code,
        "name": str(pos.get("name") or ""), "qty": qty,
        "sell_px": round(px, 4), "sell_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "sell_fill": _i(r.get("id")), "status": "open", "reason": why})
    return {"ok": True, "t0": tid, "code": code, "name": pos.get("name"),
            "qty": qty, "px": round(px, 4), "why": why}


def _do_buyback(a: dict, row: dict, qty: int, px: float, today: str,
                now: dt.datetime, forced: bool, why: str) -> dict:
    """买回同量，并把配对结清。"""
    code = str(row.get("code")).zfill(6)
    oid = _new_order(a, code, str(row.get("name") or ""), "buy", qty, px,
                     today, "盘中做T买回：" + why)
    r = simtrade.fill_now(oid, qty, px, today, note="做T买回（反T）")
    if not r.get("ok"):
        _cancel(oid, r.get("error") or "成交失败")
        return r
    sp = _f(row.get("sell_px"))
    sell_fee = simtrade.fee_of(sp * qty, "sell")["fee"]
    pnl = (sp - px) * qty - sell_fee - _f(r.get("fee"))
    store.sim_t0_update(row["id"], {
        "buy_px": round(px, 4), "buy_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "buy_fill": _i(r.get("id")), "pnl": round(pnl, 2),
        "status": "forced" if forced else "closed",
        "note": ("尾盘强制买回：" if forced else "") + why})
    return {"ok": True, "t0": row["id"], "code": code, "name": row.get("name"),
            "qty": qty, "px": round(px, 4), "pnl": round(pnl, 2),
            "forced": bool(forced)}


def _llm_gate(a: dict, pos: dict, q: dict, today: str, code: str) -> dict:
    """卖出前问一次 AI。AI 挂了不拦（它是加分项，不是闸门）。"""
    try:
        import simreview
        r = simreview.t0_hint(a, [pos], {code: q}, today, codes=[code])
    except Exception as e:                             # noqa: BLE001
        return {"allow": True, "note": "AI 调用失败，按规则执行：%s" % str(e)[:80]}
    if not r.get("ok"):
        return {"allow": True, "note": "AI 未返回，按规则执行：%s"
                                      % str(r.get("error") or "")[:80]}
    if r.get("skipped"):
        return {"allow": True, "note": r.get("note") or "AI 跳过"}
    it = (r.get("items") or {}).get(code) or {}
    if it.get("action") == "t0":
        return {"allow": True, "note": "AI 同意：" + str(it.get("reason") or "")}
    return {"allow": False, "note": "AI 否决：" + str(it.get("reason") or "未给理由")}


# --------------------------------------------------------------------------
# 一轮
# --------------------------------------------------------------------------

def tick(aid: int, now: dt.datetime | None = None) -> dict:
    """跑一轮盘中执行：先撮合委托，再做T卖出，再做T买回。

    顺序不能反：委托成交会改变持仓和现金，做T 的可卖量与可用现金都依赖它。
    """
    now = now or dt.datetime.now()
    if not in_session(now):
        return {"ok": True, "skipped": True, "note": "非交易时段（%s）" % PHASE_LABEL.get(phase(now), "休市")}
    a = store.sim_account_get(_i(aid))
    if not a:
        return {"ok": False, "error": "账户不存在"}
    if str(a.get("status") or "active") != "active":
        return {"ok": True, "skipped": True, "note": "账户已停用"}
    today = now.strftime("%Y-%m-%d")
    p = {**simtrade.PARAM_DEFAULT, **(a.get("params") or {})}
    pos = simtrade.positions_of(a["id"])
    t0rows = store.sim_t0_list(a["id"], date=today)
    opens = [r for r in t0rows if r["status"] == "open"]
    pend = store.sim_order_list(a["id"], status="approved", limit=500)
    codes = list({x["code"] for x in pos} | {r["code"] for r in opens} |
                 {o["code"] for o in pend})
    q, qnote = quotes_for(codes, today)
    out = {"ok": True, "date": today, "phase": phase(now),
           "at": now.strftime("%H:%M:%S"), "quotes": len(q),
           "matched": 0, "sold": [], "bought": [], "note": qnote}
    if not q:
        out["note"] = qnote or "没有可用实时价，本轮跳过"
        return out

    # 1) 委托盘中成交。日频那边 18:10 还会再撮一次，但那时这些单已是 filled，
    #    不会重复成交；服务中途启动也不会漏 —— 谁先到谁成交。
    m = simtrade.match(a["id"], today, px_map=q, note="盘中撮合")
    out["matched"] = _i(m.get("filled"))
    if m.get("skipped"):
        out["match_skipped"] = m["skipped"][:8]
    if m.get("error"):
        out["match_error"] = m["error"]
    if out["matched"]:
        pos = simtrade.positions_of(a["id"])

    # 1.5) 风控出场（止损 / 移动止盈）。必须排在「做T卖出」之前：
    #      风控的意图是真的减仓，做T 是卖了再买回；同一天对同一只票先做T 再止损，
    #      或者反过来，都会出现「刚卖掉又买回来」的自相矛盾成交，事后无从解释。
    risk_codes: set[str] = set()
    try:
        import simauto
        rr = simauto.risk_exits(a, q, today, now)
        out["risk"] = {"sold": rr.get("sold") or [], "kept": rr.get("kept") or [],
                       "note": rr.get("skipped") or ""}
        risk_codes = {x["code"] for x in (rr.get("sold") or [])}
        if risk_codes:
            pos = simtrade.positions_of(a["id"])
    except Exception as e:                             # noqa: BLE001
        out["risk_error"] = "%s: %s" % (type(e).__name__, str(e)[:120])

    # 2) 做T卖出
    if not p.get("t0_auto"):
        out["note"] = _join(out["note"], "未开启盘中自动做T")
        return out
    rounds = max(0, _i(p.get("t0_rounds"), 1))
    ratio = max(0.1, min(0.5, _f(p.get("t0_ratio"), 0.34)))
    min_range = _f(p.get("t0_min_range"), 1.5)
    need_gain = _f(p.get("t0_gain"), 0.8)
    if phase(now) == "tail":
        out["note"] = _join(out["note"], "已到尾盘，不再新开做T")
    elif rounds <= 0:
        out["note"] = _join(out["note"], "每票每日轮数设为 0")
    else:
        for pp in pos:
            if len(out["sold"]) >= MAX_T0_ORDERS:
                break
            code = str(pp.get("code")).zfill(6)
            if code in risk_codes:
                # 今天刚被风控卖掉（真减仓），不能再拿它做T 买回来。
                continue
            rq = q.get(code) or {}
            px, prev = _f(rq.get("price")), _f(rq.get("prev_close"))
            if px <= 0 or prev <= 0:
                continue
            done = [r for r in t0rows if r["code"] == code]
            if len(done) >= rounds:
                continue
            if any(r["status"] == "open" for r in done):
                continue
            rng = _range_pct(rq)
            if rng < min_range:
                continue
            gain = (px / prev - 1) * 100
            if gain < need_gain:
                continue
            posn = _pos_in_range(rq)
            if posn < HIGH_POS:
                continue
            avail = simtrade.avail_of(a["id"], code, today)
            qty = int(math.floor(avail * ratio / 100) * 100)
            if qty < 100:
                continue
            if (p.get("llm") or {}).get("t0"):
                g = _llm_gate(a, pp, rq, today, code)
                out.setdefault("llm", {})[code] = g
                if not g.get("allow"):
                    continue
            why = "当日振幅 %.1f%%、现价在区间 %.0f%% 位、较昨收 %+.1f%%" % (
                rng, posn * 100, gain)
            r = _do_sell(a, pp, qty, px, today, now, why)
            if r.get("ok"):
                out["sold"].append(r)
            else:
                out.setdefault("sell_fail", []).append(
                    {"code": code, "why": r.get("error")})

    # 3) 做T买回。尾盘无条件买回 —— 卖了不买回就是减仓，
    #    而用户点「做T」的意图是持仓不变、赚个差价。
    opens = [r for r in store.sim_t0_list(a["id"], date=today) if r["status"] == "open"]
    tail = phase(now) == "tail"
    for r in opens:
        code = str(r.get("code")).zfill(6)
        rq = q.get(code) or {}
        px = _f(rq.get("price"))
        if px <= 0:
            continue
        sp = _f(r.get("sell_px"))
        target = sp * (1 - BUYBACK_DIP)
        low_zone = _pos_in_range(rq) <= LOW_POS
        if not (px <= target or low_zone or tail):
            continue
        qty = _i(r.get("qty"))
        why = ("%d:%02d 后无条件买回" % (TAIL_AT // 60, TAIL_AT % 60) if tail
               else "现价 %.2f %s" % (px, "低于卖出价 %.0f%%" % (BUYBACK_DIP * 100)
                                      if px <= target else "回到当日区间低位"))
        res = _do_buyback(a, r, qty, px, today, now, tail, why)
        if res.get("ok"):
            out["bought"].append(res)
        else:
            out.setdefault("buy_fail", []).append(
                {"code": code, "why": res.get("error")})
    if out["sold"] or out["bought"]:
        store.sim_decision_put({
            "account_id": a["id"], "as_of": today, "kind": "t0",
            "payload": {"phase": out["phase"], "at": out["at"],
                        "sold": out["sold"], "bought": out["bought"],
                        "llm": out.get("llm") or {},
                        "failed": (out.get("sell_fail") or []) +
                                  (out.get("buy_fail") or [])}})
    return out


def _join(a: str, b: str) -> str:
    return (a + "；" + b) if a else b


def settle_open(aid: int, date: str = "", now: dt.datetime | None = None) -> dict:
    """收盘结算：还没买回的配对标成 unpaired。

    不能悄悄留在 open：第二天再买回就成了隔日交易，不是做T；
    而页面上如果只显示「1 笔未完成」，用户不会意识到仓位已经少了 1/3。
    """
    now = now or dt.datetime.now()
    date = str(date or now.strftime("%Y-%m-%d"))[:10]
    # 扫所有日期 ≤ 今天的 open 行，不只今天：服务在盘中关掉、第二天才开，
    # 昨天的 open 行如果只按「今天」查就永远留在 open 里，页面上一直显示
    # 「等买回」而实际上永远不会买回了。
    rows = [r for r in store.sim_t0_list(_i(aid), limit=200)
            if r["status"] == "open" and str(r.get("date") or "")[:10] <= date]
    for r in rows:
        store.sim_t0_update(r["id"], {
            "status": "unpaired",
            "note": "收盘仍未买回，等同减仓 %d 股" % _i(r.get("qty"))})
    if rows:
        store.sim_decision_put({
            "account_id": _i(aid), "as_of": date, "kind": "t0",
            "payload": {"unpaired": [{"code": r["code"], "name": r.get("name"),
                                      "qty": r.get("qty"),
                                      "sell_px": r.get("sell_px")} for r in rows]}})
    return {"ok": True, "date": date, "unpaired": len(rows)}


def run_all(now: dt.datetime | None = None) -> dict:
    """所有活跃账户跑一轮。一个账户失败不影响其它账户。"""
    now = now or dt.datetime.now()
    if not in_session(now):
        return {"ok": True, "skipped": True, "note": "非交易时段（%s）" % PHASE_LABEL.get(phase(now), "休市")}
    rows, errs = [], 0
    for a in store.sim_account_list():
        if str(a.get("status") or "active") != "active":
            continue
        try:
            r = tick(a["id"], now)
        except Exception as e:                         # noqa: BLE001
            errs += 1
            r = {"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:160])}
        rows.append({"id": a["id"], "name": a.get("name"),
                     "sold": len(r.get("sold") or []),
                     "bought": len(r.get("bought") or []),
                     "risk": len((r.get("risk") or {}).get("sold") or []),
                     "matched": r.get("matched") or 0,
                     "note": r.get("note") or "", "error": r.get("error") or ""})
    return {"ok": True, "at": now.strftime("%Y-%m-%d %H:%M:%S"),
            "phase": phase(now), "accounts": rows, "errors": errs}


def settle_all(date: str = "", now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now()
    date = str(date or now.strftime("%Y-%m-%d"))[:10]
    n = 0
    for a in store.sim_account_list():
        try:
            n += settle_open(a["id"], date, now).get("unpaired") or 0
        except Exception:
            continue
    return {"ok": True, "date": date, "unpaired": n}


def summary(aid: int, date: str = "") -> dict:
    """给页面用：当日做T汇总 + 最近几条。"""
    date = str(date or dt.datetime.now().strftime("%Y-%m-%d"))[:10]
    s = store.sim_t0_summary(_i(aid), date)
    s["ok"] = True
    s["date"] = date
    s["in_session"] = in_session()
    s["phase"] = phase()
    return s
