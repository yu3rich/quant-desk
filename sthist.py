"""ST / 名称的每日快照：从今天开始攒，未来才有 PIT 名称可用。

为什么必须自己攒
----------------
行情源只给**当前**名称，没有「某只票在某天叫什么」的历史。所以现在做 ST 过滤
只能用今天的名字回溯历史 —— 等于提前知道哪只票后来被 ST，是前视。项目因此
把 ST 层整个关掉了（`screener.FUNNEL_DEFAULT["st"]=False` 在样本外）；
关掉的代价是「当时是 ST 的票」混在训练与回测里，5% 限幅会污染波动类因子。

这个模块只做一件事：**每天收盘后把全市场名称原样存一份**。存的是原始名称而不是
布尔标记 —— 判断规则以后会变（ST / *ST / 退市整理 / 风险警示），名称是原始证据，
标记是结论。只存结论的话，规则一改就再也回不去了。

与资讯、分时同一个道理：没有历史源的数据只能从今天开始攒，关掉就永远缺这段样本。
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import re
import threading

from paths import BASE

ST_DIR = BASE / "data" / "st"
META = ST_DIR / "_meta.json"
LOCK = threading.Lock()

FIELDS = ("day", "code", "name", "listed")
# 一次快照少于这个数量就拒绝落盘。全 A 是 5000+ 只，名单接口偶发返回空的时候
# 如果照样写一个「今天没有 ST」的文件，以后回看会把那天读成「一只 ST 都没有」——
# 这种错比缺文件危险得多，所以宁可报错不写。
MIN_ROWS = 1000


def _today() -> str:
    return dt.date.today().isoformat()


def _bad_name(name: str) -> bool:
    """按项目现有口径判 ST：名称含 ST / *ST / 退（退市整理）。

    与 screener.funnel 的 ST 层**同一个判据**，但这里的用途相反：那边是剔除，
    这边是留档。判据写在一处会被两边引用，写两处就容易只改一边 —— 所以这里
    只把它当「读数」，名称本身也存进 CSV，日后规则变了可以重算。
    """
    n = str(name or "").upper()
    return "ST" in n or "退" in n


def _source() -> list[dict]:
    """当前全 A 名单 + 名称。用 listing（本地 CSV，不联网），保持每日离线可跑。"""
    import listing
    rows = []
    for code, info in (listing._rows() or {}).items():      # noqa: SLF001
        nm = str(info.get("name") or "")
        if not nm or nm == code:
            continue
        rows.append({"code": str(code), "name": nm,
                     "listed": "" if info.get("out_date") else "1"})
    return rows


def archive(day: str = "", force: bool = False) -> dict:
    """把当天全市场名称写进 data/st/<day>.csv。

    同一天重跑覆盖（快照是全量、不是增量，合并反而会把已退市的票留在当天的名单里）。
    返回 `st` 数量供日志核对 —— 它不是 0 就是 0，但要能从日志看出「今天真的抓到了」。
    """
    day = str(day or "")[:10] or _today()
    rows = _source()
    if len(rows) < MIN_ROWS:
        return {"ok": False, "day": day, "rows": len(rows),
                "error": "名单只有 %d 行（低于 %d），不落盘 —— 空的快照会被读成"
                         "「那天一只 ST 都没有」" % (len(rows), MIN_ROWS)}
    # 只报**在市**的 ST 只数。把已退市的「退市整理」票也算进去会翻两倍多
    # （实测 5568 行里判 ST 的有 467，其中只有 192 只还在市），这个数拿去对账
    # 会得出「ST 比实际多一倍」的错误印象，而它看起来完全正常。
    alive = [r for r in rows if r["listed"] == "1"]
    st_n = sum(1 for r in alive if _bad_name(r["name"]))
    st_all = sum(1 for r in rows if _bad_name(r["name"]))
    with LOCK:
        ST_DIR.mkdir(parents=True, exist_ok=True)
        path = ST_DIR / ("%s.csv" % day)
        if path.exists() and not force:
            meta = _meta()
            got = (meta.get(day) or {})
            if int(got.get("rows") or 0) >= len(rows):
                return {"ok": True, "day": day, "rows": len(rows), "st": st_n,
                        "skipped": True,
                        "message": "当天快照已存在（%d 行），没有更全的名单就不覆盖"
                                   % int(got.get("rows") or 0)}
        tmp = path.with_suffix(".csv.tmp")
        with tmp.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(FIELDS))
            w.writeheader()
            for r in sorted(rows, key=lambda x: x["code"]):
                w.writerow({"day": day, "code": r["code"], "name": r["name"],
                            "listed": r["listed"]})
        tmp.replace(path)
        m = _meta()
        m[day] = {"rows": len(rows), "listed": len(alive), "st": st_n,
                  "st_all": st_all,
                  "generated": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
        _write_meta(m)
    return {"ok": True, "day": day, "rows": len(rows), "listed": len(alive),
            "st": st_n, "st_all": st_all, "path": str(path)}


def _meta() -> dict:
    if not META.exists():
        return {}
    try:
        return json.loads(META.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def _write_meta(m: dict) -> None:
    META.parent.mkdir(parents=True, exist_ok=True)
    tmp = META.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(META)


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _dash(s: str) -> str:
    """20261209 → 2026-12-09。日历、快照、界面必须统一成一种写法。"""
    t = str(s or "").strip().replace("-", "")
    return "%s-%s-%s" % (t[:4], t[4:6], t[6:8]) if len(t) == 8 else str(s or "")


def days(limit: int = 0) -> list[str]:
    """快照日期（倒序），**只认严格 YYYY-MM-DD 的文件名**。

    不能直接收 `*.csv`：实测在 data/st 里放一个备份 `_bak_20261210.csv`，
    它就变成「最新快照日」（字典序最大），于是 `latest` 是个非日期字符串、
    「落后数据日」的判据 `latest < expect` 恒为真以外的情形被绕过，
    页面照常显示「已跟上」并把天数多算一天 —— 而它看起来完全正常。
    同类的还有编辑器临时文件、写到一半的文件、手工导出的副本。
    """
    if not ST_DIR.exists():
        return []
    out = sorted((p.stem for p in ST_DIR.glob("*.csv") if _DATE_RE.match(p.stem)),
                 reverse=True)
    return out[:max(1, int(limit))] if limit else out


def load(day: str) -> dict[str, dict]:
    """读某一天的快照：code → {name, listed}。没有这一天就返回空 dict。"""
    path = ST_DIR / ("%s.csv" % str(day or "")[:10])
    if not path.exists():
        return {}
    out: dict[str, dict] = {}
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                c = str(r.get("code") or "")
                if c:
                    out[c] = {"name": str(r.get("name") or ""),
                              "listed": str(r.get("listed") or "")}
    except Exception:
        return {}
    return out


def name_as_of(code: str, day: str) -> dict | None:
    """某只票在 day **当天或之前最近一次**的名称。

    绝不往后找：用之后的名称回填历史就是前视，而这个函数存在的全部意义
    就是避免它。没有更早的快照时返回 None，让调用方自己决定怎么处理 ——
    返回空字符串会被当成「那天叫空名字」，比 None 更难查。
    """
    d = str(day or "")[:10]
    # 必须从**最近**一天往回找：days() 本身是倒序的，再 sorted() 一次就变成
    # 从最早开始，查到 12-10 会先命中 12-09 的名字 —— 名字改了却查不到，
    # 而返回值看起来完全正常（一个真实存在、日期也 ≤day 的名称）。
    for dd in [x for x in days() if x <= d]:
        got = load(dd).get(str(code))
        if got:
            return {"name": got["name"], "source_day": dd,
                    "st": _bad_name(got["name"]), "listed": got["listed"] == "1"}
    return None


def coverage() -> dict:
    """攒了多少天、覆盖到哪、最新一天的 ST 只数。界面用来说清「还不够用」。"""
    ds = days()
    if not ds:
        # 字段形状要与正常路径一致：前端只看 `days` 就够，但少一个 `stale`
        # 就会让「有没有在跑」这件事在空状态下无法判断，而空状态恰恰最需要它。
        return {"ok": False, "days": 0, "latest": "", "earliest": "",
                "expect": "", "missing": [], "stale": False,
                "note": "还没有任何名称快照。ST 层要等这里攒够样本才能打开 —— "
                        "每天收盘后自动落一份，之前的历史补不回来（行情源不给历史名称）。"}
    m = _meta()
    latest = ds[0]
    # 「应有」的交易日从数据日倒推，不看文件数。理由：归档线程里是
    # `except Exception: pass`，每天失败也无声无息 —— 卡片会一直显示
    # 「已攒 1 天」，而这几天的名称已经永久丢失。
    expect, missing = "", []
    stale = False
    try:
        import store
        expect = store.data_day()
    except Exception:
        expect = ""
    if expect and latest < expect:
        # 日历与快照用的是两种写法：`_market_days()` 给 '20261209'，快照文件名是
        # '2026-12-09'。直接比字符串恒为假 —— 守卫看着写好了，实际一次都不触发。
        lo, hi = latest.replace("-", ""), expect.replace("-", "")
        try:
            import pipeline
            missing = [_dash(d) for d in pipeline._market_days(upto=expect)
                       if lo < str(d).replace("-", "") <= hi]
            stale = bool(missing)
        except Exception:
            # 算不出来 ≠ 没落后。宁可报「不确定」，也不能报「已跟上」。
            stale = None
    out = {"ok": True, "days": len(ds), "latest": latest, "earliest": ds[-1],
           "latest_rows": int((m.get(latest) or {}).get("rows") or 0),
           "latest_st": int((m.get(latest) or {}).get("st") or 0),
           "expect": expect, "missing": missing, "stale": stale,
           "gap_days": len(missing)}
    if stale is None:
        out["note"] = (
            "已攒 %d 天（%s ~ %s），但落后数据日 %s 且**算不出缺了几天**"
            "（交易日历不可用）。别把它当「已跟上」—— 归档线程每天都失败也不会报警，"
            "去查调度日志。"
            % (len(ds), ds[-1], latest, expect))
    elif missing:
        out["note"] = (
            "已攒 %d 天（%s ~ %s），但落后数据日：%s 之后有 %d 个交易日没落快照"
            "（%s）。这几天的名称补不回来 —— 归档线程每天都失败也不会报警，"
            "看到这段就去查调度日志。"
            % (len(ds), ds[-1], latest, latest, len(missing),
               "、".join(missing[:6]) + ("…" if len(missing) > 6 else "")))
    else:
        # 名称是实时的、日线要等收盘入库，所以快照日期正常会比数据日**晚一天**。
        # 写成「已跟上数据日」会让人以为差了一天没落，得把这个差说清楚。
        same = (not expect) or latest >= expect
        out["note"] = ("已攒 %d 天（%s ~ %s）。%s样本够 250 天才能当 PIT 名称用；"
                       "在此之前 ST 层只能继续关着。"
                       % (len(ds), ds[-1], latest,
                          "已跟上（数据日 %s；名称是实时的，比日线早一天是正常的）。" % expect
                          if same else ""))
    return out
