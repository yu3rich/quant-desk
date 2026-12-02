# -*- coding: utf-8 -*-
"""SQLite 存储层：K线行情 / 选股记录 / 实盘账本的统一数据库。

为什么是 SQLite：Python 标准库自带（零新依赖）、单文件、WAL 模式下
读写并发安全、事务原子写入（不再需要 tmp+replace 防半截文件）。

表设计按访问模式来：
- bars 用 WITHOUT ROWID，主键 (code, date) 即聚簇索引 ——
  「取某只股票最近 n 根」是一次连续范围扫描，比 5000 个 CSV 的 seek 尾读更稳，
  且横截面查询（按日期跨股票）一条 SQL 就能做。
- bar_meta 每股一行（复权口径/来源/末日），增量更新挑股票时一条 SQL 全拿，
  不再逐只打开 5000 个 json。
- picks 主键 (as_of, recorded_at, code)：同一数据日多次选股各存一批，
  按批次评估 T+N，不会把不同参数/口径的实验混成一个均值。
- ledger_days 每日快照整体存 JSON（嵌套结构：overview/positions/orders/snaps）。
- fills/orders/flows 用「去重键 k 做主键 + payload JSON」：
  去重语义与旧 _upsert 完全一致（键函数在 emtlink），INSERT OR IGNORE 天然幂等。

旧 CSV/JSON 首次启动自动迁入（flags 表记迁移完成），原文件保留不动作备份。
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import sqlite3
import threading
import time
from pathlib import Path

import pandas as pd

from paths import BASE, DATA
DB_PATH = DATA / "quant.db"
LEGACY_CACHE = DATA / "cache"
LEGACY_PICKS = DATA / "screen" / "picks.csv"

COLS = ("date", "open", "high", "low", "close", "volume", "amount", "pct", "turnover")
_NUM_COLS = COLS[1:]
_KV_TABLES = {"fills", "orders", "flows"}

_local = threading.local()
_init_lock = threading.Lock()
_ready = False

_SCHEMA = """
CREATE TABLE IF NOT EXISTS bars(
  code TEXT NOT NULL, date TEXT NOT NULL,
  open REAL, high REAL, low REAL, close REAL,
  volume REAL, amount REAL, pct REAL, turnover REAL,
  PRIMARY KEY(code, date)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS bar_meta(
  code TEXT PRIMARY KEY, basis TEXT, source TEXT, updated TEXT,
  last_date TEXT, start TEXT, rows INTEGER);
-- 指数日线单独一张表：bars 是「个股横截面」的唯一来源，universe/snapshot/因子
-- 都按它取代码。把 sh.000300 混进 bars 会让选股、快照、行业统计把指数当成一只股票。
CREATE TABLE IF NOT EXISTS index_bars(
  code TEXT NOT NULL, date TEXT NOT NULL, close REAL,
  PRIMARY KEY(code, date)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS picks(
  as_of TEXT NOT NULL, recorded_at TEXT NOT NULL, code TEXT NOT NULL,
  name TEXT, industry TEXT, rank INTEGER, score REAL, close REAL,
  PRIMARY KEY(as_of, recorded_at, code)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS picks_meta(
  as_of TEXT NOT NULL, recorded_at TEXT NOT NULL, code TEXT NOT NULL,
  payload TEXT,
  PRIMARY KEY(as_of, recorded_at, code)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS pick_archive(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  as_of TEXT, recorded_at TEXT, at TEXT, payload TEXT);
CREATE INDEX IF NOT EXISTS pick_archive_at ON pick_archive(id DESC);
-- 选股记录回看按 as_of 定位批次：没有它时 5000+ 条归档要全表扫
CREATE INDEX IF NOT EXISTS pick_archive_asof ON pick_archive(as_of, id DESC);
CREATE TABLE IF NOT EXISTS pick_bear(
  as_of TEXT NOT NULL, recorded_at TEXT NOT NULL,
  at TEXT, mode TEXT, payload TEXT,
  PRIMARY KEY(as_of, recorded_at)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS pick_llm(
  as_of TEXT NOT NULL, recorded_at TEXT NOT NULL,
  at TEXT, mode TEXT, model TEXT, payload TEXT,
  PRIMARY KEY(as_of, recorded_at)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS pick_llm_asof ON pick_llm(as_of);
CREATE TABLE IF NOT EXISTS ledger_days(day TEXT PRIMARY KEY, payload TEXT);
CREATE TABLE IF NOT EXISTS fills(k TEXT PRIMARY KEY, date TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS orders(k TEXT PRIMARY KEY, date TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS flows(k TEXT PRIMARY KEY, date TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS flags(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT, trigger TEXT, level TEXT,
  started TEXT, finished TEXT, ok INTEGER,
  data_day TEXT, steps TEXT, error TEXT);
CREATE INDEX IF NOT EXISTS runs_id_desc ON runs(id DESC);
CREATE INDEX IF NOT EXISTS runs_kind ON runs(kind, id DESC);
CREATE TABLE IF NOT EXISTS syslog(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL, level TEXT NOT NULL, src TEXT NOT NULL,
  act TEXT, msg TEXT, detail TEXT, ref TEXT);
CREATE INDEX IF NOT EXISTS syslog_id_desc ON syslog(id DESC);
CREATE INDEX IF NOT EXISTS syslog_level ON syslog(level, id DESC);
CREATE INDEX IF NOT EXISTS syslog_src ON syslog(src, id DESC);
-- 每天 prune 按 at 删除，避免全表扫
CREATE INDEX IF NOT EXISTS syslog_at ON syslog(at);
CREATE TABLE IF NOT EXISTS capital(
  code TEXT NOT NULL, date TEXT NOT NULL,
  lhb_net REAL, lhb_amt REAL, blk_amt REAL, blk_prem REAL,
  margin_bal REAL, margin_net REAL, north_ratio REAL, north_chg REAL,
  PRIMARY KEY(code, date)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS capital_date ON capital(date);
CREATE TABLE IF NOT EXISTS stock_report(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  code TEXT NOT NULL, name TEXT, as_of TEXT, at TEXT,
  mode TEXT, model TEXT, score REAL, rank INTEGER, price REAL, pct REAL,
  payload TEXT);
CREATE INDEX IF NOT EXISTS stock_report_code ON stock_report(code, id DESC);
-- 风险预算按交易日留一行，用于看「预算使用率」随时间的走势。
-- 只保留最近 400 行（约一年半交易日），避免体检每刷新一次就无限长。
CREATE TABLE IF NOT EXISTS risk_daily(
  date TEXT PRIMARY KEY, total REAL, budget REAL, usage REAL,
  top_code TEXT, top_name TEXT, top_risk REAL,
  exposure REAL, n_pos INTEGER, at TEXT);
-- 目标持仓计划：生成时存档，用来对比之后实际成交（计划-执行偏差）
CREATE TABLE IF NOT EXISTS plan(
  id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, as_of TEXT, payload TEXT);
-- 实验记录（Gate A 的可复现底座）：一次训练 / 一次样本外回放 / 一次参数曲面各一行。
-- 没有它，页面上的「净超额 −9.25%」回答不了「哪份数据、哪份模型、哪组参数跑出来的」，
-- 因子口径一改，旧结论也不会自动失效。data_hash 与 feature_version 就是失效判据。
CREATE TABLE IF NOT EXISTS experiments(
  id TEXT PRIMARY KEY, kind TEXT, created TEXT, git_sha TEXT, data_hash TEXT,
  feature_version INTEGER, params TEXT, metrics TEXT, artifacts TEXT, note TEXT);
CREATE INDEX IF NOT EXISTS experiments_created ON experiments(created DESC);
CREATE INDEX IF NOT EXISTS experiments_kind ON experiments(kind, created DESC);
-- ===== 模拟账户（sim_*）=====
-- 与实盘账本（ledger_days/fills/orders/flows）完全隔离：那套是「用户手工记账」，
-- 这套是「系统自动撮合」。混表会让「这条成交是真人下的还是模拟的」永远说不清，
-- 而模拟盘的验收价值恰恰在于「每笔成交都能追溯到一次决策 + 一个价格公式」。
CREATE TABLE IF NOT EXISTS sim_account(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  created TEXT, updated TEXT,
  initial_capital REAL, cash REAL,
  auto_mode TEXT,          -- 只有 auto；hybrid/manual 已移除，老值启动时归一
  status TEXT,             -- active / paused
  params TEXT,             -- JSON: mode/max_w/ind_cap/turnover_cap/topk/n_drop/hold/cash_floor
  style TEXT,              -- JSON: 持股偏向（行业禁配超配/市值档/估值档/集中度）
  guards TEXT,             -- JSON: 历史人工闸门参数，已停用，仅为读懂老数据保留
  note TEXT);
CREATE INDEX IF NOT EXISTS sim_account_status ON sim_account(status, id);
-- 委托单六态状态机：approved → filled，另有 cancelled/expired。
-- pending_confirm / rejected 只为读懂历史数据：模拟盘已没有人机分工，新单不会落到这两态。
-- 不设 filled 之外的成功态：partial 会让「已成交多少」出现第二个事实来源。
CREATE TABLE IF NOT EXISTS sim_order(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id INTEGER NOT NULL,
  as_of TEXT,              -- 信号日（决策依据的最后一个交易日）
  created TEXT, decided TEXT,
  code TEXT NOT NULL, name TEXT,
  side TEXT NOT NULL,      -- buy / sell
  qty INTEGER NOT NULL,
  ref_price REAL,          -- 信号日参考价，用于展示与人工判断
  status TEXT NOT NULL,
  source TEXT,             -- auto / manual
  need_human INTEGER DEFAULT 0,
  human_reason TEXT,
  reason TEXT,             -- 为什么下这一单（排名/因子/被踢出/风控）
  decided_by TEXT,
  fill_price REAL, fill_qty INTEGER,
  commission REAL, tax REAL, slippage REAL, fee REAL,
  filled_at TEXT, note TEXT);
CREATE INDEX IF NOT EXISTS sim_order_acc ON sim_order(account_id, id DESC);
CREATE INDEX IF NOT EXISTS sim_order_status ON sim_order(account_id, status, id DESC);
CREATE INDEX IF NOT EXISTS sim_order_asof ON sim_order(account_id, as_of);
-- 成交明细单独一张表：委托是「意图」，成交是「事实」。审计时两者必须能分开查，
-- 否则改一次委托状态就等于篡改历史成交。
CREATE TABLE IF NOT EXISTS sim_fill(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id INTEGER, order_id INTEGER,
  date TEXT, at TEXT, code TEXT, side TEXT,
  qty INTEGER, price REAL, amount REAL,
  commission REAL, tax REAL, slippage REAL, fee REAL,
  note TEXT);
CREATE INDEX IF NOT EXISTS sim_fill_acc ON sim_fill(account_id, date, id);
-- 每日净值：nav 以初始资金为 1.0 归一，bench_nav 同步沪深300，才比得出超额。
CREATE TABLE IF NOT EXISTS sim_nav(
  account_id INTEGER NOT NULL, date TEXT NOT NULL,
  total REAL, cash REAL, mv REAL, nav REAL,
  bench_nav REAL, pnl REAL, pnl_pct REAL,
  positions INTEGER, at TEXT,
  PRIMARY KEY(account_id, date));
-- 决策审计：每一轮「为什么这么调仓」留一份，含候选、被风格/漏斗剔除的、风控拦截的。
-- 没有它，一个月后回看净值回撤时无法回答「当时是模型判断错还是执行出了问题」。
CREATE TABLE IF NOT EXISTS sim_decision(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id INTEGER, as_of TEXT, at TEXT,
  kind TEXT,               -- plan / guard / reject / match / style
  payload TEXT);
CREATE INDEX IF NOT EXISTS sim_decision_acc ON sim_decision(account_id, id DESC);
-- 做T配对：反T 是「先卖底仓、盘中买回」两笔成交，必须显式配对才能回答
-- 「今天做T赚了还是亏了」「有没有卖了没买回变成减仓」。用 sim_fill 反推不行：
-- 买回失败时那笔卖出就是普通减仓，两者在成交流水里长得一模一样。
CREATE TABLE IF NOT EXISTS sim_t0(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id INTEGER, date TEXT, code TEXT, name TEXT,
  qty INTEGER,                 -- 计划卖出/买回的股数（同一笔配对同量）
  sell_px REAL, sell_at TEXT, sell_fill INTEGER,
  buy_px REAL, buy_at TEXT, buy_fill INTEGER,
  pnl REAL,                    -- 扣双边费用后的配对盈亏
  status TEXT,                 -- open(已卖待买回) / closed(已买回) / unpaired(收盘没买回)
  reason TEXT, note TEXT);
CREATE INDEX IF NOT EXISTS sim_t0_acc ON sim_t0(account_id, date, id);
-- 持仓期最高价：移动止盈要回答「从最高点回落了多少」。
-- 必须一行/账户/票、建仓时用成本价初始化，不能用「当日 high」现算 ——
-- 中途建仓的票如果算上建仓前的历史高点，回落幅度会永远够阈值，一开盘就卖。
CREATE TABLE IF NOT EXISTS sim_peak(
  account_id INTEGER NOT NULL, code TEXT NOT NULL,
  peak REAL, date TEXT, at TEXT,
  PRIMARY KEY(account_id, code));
"""


def conn() -> sqlite3.Connection:
    c = getattr(_local, "c", None)
    if c is None:
        DATA.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(str(DB_PATH), timeout=30)
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        c.execute("PRAGMA busy_timeout=30000")
        _local.c = c
    ensure()
    return c


@contextlib.contextmanager
def _migration_lock(timeout: float = 120.0):
    """跨进程互斥：首次启动时多个进程（主服务 / 行情子进程）可能同时迁移。

    SQLite 自身能串行写，但旧 CSV 迁移是「读文件 → 多批 INSERT」，没有文件锁时
    两个进程会重复扫 5000 个 CSV，并在低超时下互相抢写锁。这里用系统文件锁把
    整个 ensure 串起来；进程异常退出时锁由操作系统释放，不会留下死锁。
    """
    DATA.mkdir(parents=True, exist_ok=True)
    f = open(DATA / ".migrate.lock", "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0, os.SEEK_END)
            if f.tell() == 0:
                f.write(b"0")
                f.flush()
            f.seek(0)
            t0 = time.time()
            while True:
                try:
                    msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    if time.time() - t0 > timeout:
                        raise RuntimeError("等待数据库迁移锁超时")
                    time.sleep(0.2)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            if os.name == "nt":
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        f.close()


def ensure() -> None:
    """建表 + 一次性自动迁移（进程内只跑一次，多进程靠文件锁 + flags 表幂等）。"""
    global _ready
    if _ready:
        return
    with _init_lock:
        if _ready:
            return
        with _migration_lock():
            c = _local.c
            c.executescript(_SCHEMA)
            c.commit()
            if not _flag(c, "picks_multibatch"):
                _migrate_picks_pk(c)
            if not _flag(c, "bars_migrated"):
                _migrate_bars(c)
            if not _flag(c, "picks_migrated"):
                _migrate_picks(c)
            if not _flag(c, "sim_mode_auto"):
                _migrate_sim_mode(c)
        _ready = True


def _flag(c, k: str) -> bool:
    r = c.execute("SELECT v FROM flags WHERE k=?", (k,)).fetchone()
    return bool(r and r[0] == "1")


def _set_flag(c, k: str) -> None:
    c.execute("INSERT OR REPLACE INTO flags(k, v) VALUES(?, '1')", (k,))
    c.commit()


def migration_done(key: str) -> bool:
    """公开迁移状态查询：调用方据此跳过旧文件扫描，不必自己再判一遍。"""
    return _flag(conn(), key)


# --------------------------------------------------------------------------
# 旧数据迁移
# --------------------------------------------------------------------------

def _migrate_sim_mode(c) -> None:
    """模拟盘去掉 hybrid / manual 两档后，把老账户与悬空的待确认单一次收干净。

    两件事必须同时做，只做一半会留下「看不见的单」：
      · 账户模式归一成 auto —— 否则老的 hybrid 账户再跑一轮，委托仍会落成
        pending_confirm，而页面上的待确认队列已经删了，没人会去批准。
      · 存量 pending_confirm 委托作废 —— 它们是几轮前的目标，早该被新一轮覆盖，
        留在库里只会让「待确认 3 笔」这种数字在别处冒出来。
    不删历史成交与决策记录：那些是已经发生的事，删了就没法复盘。
    """
    n = c.execute("UPDATE sim_account SET auto_mode='auto' "
                  "WHERE auto_mode IS NOT NULL AND auto_mode<>'auto'").rowcount
    m = c.execute("UPDATE sim_order SET status='cancelled', "
                  "note='人工确认机制已移除，旧待确认单作废' "
                  "WHERE status='pending_confirm'").rowcount
    _set_flag(c, "sim_mode_auto")
    if n or m:
        try:
            log("store", "模拟盘迁移：%d 个账户归为全自动，%d 笔待确认单作废" % (n, m),
                level="info", act="sim")
        except Exception:
            pass


def _migrate_bars(c) -> None:
    files = sorted(LEGACY_CACHE.glob("*.csv")) if LEGACY_CACHE.exists() else []
    if not files:
        _set_flag(c, "bars_migrated")
        return
    failed = []
    for fp in files:
        code = fp.stem
        try:
            d = pd.read_csv(fp, dtype={"date": str})
            d["date"] = d["date"].astype(str).str.slice(0, 10)
            for col in _NUM_COLS:
                if col not in d.columns:
                    d[col] = None
                d[col] = pd.to_numeric(d[col], errors="coerce")
            d = d[(d["close"] > 0) & (d["open"] > 0)]
            d = d.sort_values("date").drop_duplicates("date")
            rows = [(code, r["date"],
                     *[None if pd.isna(r[col]) else float(r[col]) for col in _NUM_COLS])
                    for r in d.to_dict("records")]
            meta = {}
            mp = fp.with_suffix(".json")
            if mp.exists():
                try:
                    meta = json.loads(mp.read_text(encoding="utf-8")) or {}
                except Exception:
                    meta = {}
            if rows:
                c.executemany("INSERT OR REPLACE INTO bars VALUES(?,?,?,?,?,?,?,?,?,?)", rows)
            c.execute("INSERT OR REPLACE INTO bar_meta VALUES(?,?,?,?,?,?,?)",
                      (code, meta.get("basis", ""), meta.get("source", ""),
                       meta.get("updated", ""), meta.get("last_date", "") or (rows[-1][1] if rows else ""),
                       meta.get("start", ""), len(rows)))
            c.commit()
        except Exception:
            c.rollback()
            failed.append(fp.stem)
    if failed:
        # 不置迁移标记：下次启动会重试（INSERT OR REPLACE 幂等），避免静默丢数据
        raise RuntimeError("K线迁移失败 %d 只：%s ..." % (len(failed), ",".join(failed[:5])))
    _set_flag(c, "bars_migrated")


def _migrate_picks_pk(c) -> None:
    """旧表主键是 (as_of, code)，同一天再选会覆盖上一批。

    改成 (as_of, recorded_at, code) 后，同一数据日可以保留多次选股实验，
    记录页的「批次」才和实际语义一致。SQLite 改主键必须重建表。
    """
    try:
        info = c.execute("PRAGMA table_info(picks)").fetchall()
        pk = [r[1] for r in sorted(info, key=lambda x: x[5]) if r[5]]
    except Exception:
        pk = []
    if pk != ["as_of", "code"]:
        _set_flag(c, "picks_multibatch")
        return
    try:
        c.execute("ALTER TABLE picks RENAME TO picks_legacy_pk")
        c.execute(
            "CREATE TABLE picks("
            "as_of TEXT NOT NULL, recorded_at TEXT NOT NULL, code TEXT NOT NULL,"
            "name TEXT, industry TEXT, rank INTEGER, score REAL, close REAL,"
            "PRIMARY KEY(as_of, recorded_at, code)) WITHOUT ROWID")
        c.execute(
            "INSERT OR REPLACE INTO picks(as_of,recorded_at,code,name,industry,rank,score,close) "
            "SELECT as_of,COALESCE(recorded_at,''),code,name,industry,rank,score,close "
            "FROM picks_legacy_pk")
        c.execute("DROP TABLE picks_legacy_pk")
        c.commit()
    except Exception:
        try:
            c.rollback()
        except Exception:
            pass
        raise
    _set_flag(c, "picks_multibatch")


def _migrate_picks(c) -> None:
    if LEGACY_PICKS.exists():
        try:
            d = pd.read_csv(LEGACY_PICKS, dtype={"code": str, "as_of": str})
            rows = []
            for r in d.to_dict("records"):
                rows.append((str(r.get("as_of") or "")[:10], str(r.get("recorded_at") or ""),
                             str(r.get("code") or "").zfill(6),
                             r.get("name") or "", r.get("industry") or "",
                             _i(r.get("rank")), _f(r.get("score")), _f(r.get("close"))))
            c.executemany(
                "INSERT OR REPLACE INTO picks(as_of,recorded_at,code,name,industry,rank,score,close) "
                "VALUES(?,?,?,?,?,?,?,?)", rows)
            c.commit()
        except Exception as e:
            # 与 _migrate_bars 一致：失败不置标志，下次启动重试。
            # 过去无论成败都标记完成，一次编码错误就会让旧 picks 永久丢失。
            c.rollback()
            try:
                log("store", "picks 迁移失败，下次启动重试：%s" % e, level="error",
                    act="migrate")
            except Exception:
                pass
            return
    _set_flag(c, "picks_migrated")


def migrate_ledger(days: list[tuple[str, dict]],
                   kv: dict[str, list[tuple[str, str, dict]]]) -> None:
    """emtlink 专用：每日快照 + fills/orders/flows（键由 emtlink 的去重函数算好）。"""
    c = conn()
    if _flag(c, "ledger_migrated"):
        return
    for day, rec in days:
        c.execute("INSERT OR REPLACE INTO ledger_days VALUES(?,?)",
                  (day, json.dumps(rec, ensure_ascii=False)))
    for table, items in kv.items():
        if table not in _KV_TABLES:
            continue
        c.executemany("INSERT OR IGNORE INTO %s VALUES(?,?,?)" % table,
                      [(k, day, json.dumps(r, ensure_ascii=False)) for k, day, r in items])
    c.commit()
    _set_flag(c, "ledger_migrated")


def _f(v):
    try:
        x = float(v)
        return None if x != x else x
    except (TypeError, ValueError):
        return None


def _i(v):
    x = _f(v)
    return None if x is None else int(x)


# --------------------------------------------------------------------------
# K线
# --------------------------------------------------------------------------

def bars_tail(code: str, n: int) -> list[tuple]:
    """最近 n 根有效日线（升序）。主键范围扫描，与历史总量无关。"""
    rows = conn().execute(
        "SELECT date,open,high,low,close,volume,amount,pct,turnover "
        "FROM bars WHERE code=? AND close>0 AND open>0 ORDER BY date DESC LIMIT ?",
        (str(code).zfill(6), int(n))).fetchall()
    return [tuple(r) for r in reversed(rows)]


def bars_frame(code: str, n: int | None = None) -> pd.DataFrame | None:
    """整段（或尾部 n 根）日线 DataFrame，列与旧 CSV 完全一致。"""
    code = str(code).zfill(6)
    if n is None:
        rows = conn().execute(
            "SELECT date,open,high,low,close,volume,amount,pct,turnover "
            "FROM bars WHERE code=? AND close>0 AND open>0 ORDER BY date", (code,)).fetchall()
        rows = [tuple(r) for r in rows]
    else:
        rows = bars_tail(code, n)
    if not rows:
        return None
    return pd.DataFrame(rows, columns=COLS)


def _drop_chart_cache() -> None:
    """行情落库后清图表缓存。

    chartdata 的日线缓存 TTL 180 秒：补完当日 K 线后立刻看个股图，
    最长三分钟内还是旧图，表现成「更新完了图没变」。延迟 import 避免循环依赖。
    """
    try:
        import chartdata
        chartdata.invalidate()
    except Exception:
        pass


def bars_write(code: str, df: pd.DataFrame, source: str, basis: str,
               start: str | None = None) -> None:
    """整只覆盖写（一个事务：要么全见要么全不见，快照/回测不会读到半截数据）。"""
    code = str(code).zfill(6)
    d = df.copy()
    d["date"] = d["date"].astype(str).str.slice(0, 10)
    for col in _NUM_COLS:
        if col not in d.columns:
            d[col] = None
        d[col] = pd.to_numeric(d[col], errors="coerce")
    d = d[(d["close"] > 0) & (d["open"] > 0)].sort_values("date").drop_duplicates("date")
    rows = [(code, r["date"],
             *[None if pd.isna(r[col]) else float(r[col]) for col in _NUM_COLS])
            for r in d.to_dict("records")]
    c = conn()
    try:
        c.execute("DELETE FROM bars WHERE code=?", (code,))
        if rows:
            c.executemany("INSERT OR REPLACE INTO bars VALUES(?,?,?,?,?,?,?,?,?,?)", rows)
        c.execute("INSERT OR REPLACE INTO bar_meta VALUES(?,?,?,?,?,?,?)",
                  (code, basis, source, dt.date.today().isoformat(),
                   rows[-1][1] if rows else "", str(start)[:10] if start else "", len(rows)))
        c.commit()
    except Exception:
        # 不让半截 DELETE 留在连接事务里，避免后续 commit 把数据写丢
        try:
            c.rollback()
        except Exception:
            pass
        raise
    _drop_chart_cache()


def bars_append(code: str, bar: dict, meta: dict) -> None:
    """追加单根 bar（快照补当日线用）并更新 meta。"""
    code = str(code).zfill(6)
    c = conn()
    try:
        c.execute("INSERT OR REPLACE INTO bars VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (code, str(bar["date"])[:10],
                   *[_f(bar.get(col)) for col in _NUM_COLS]))
        c.execute("INSERT OR REPLACE INTO bar_meta VALUES(?,?,?,?,?,?,?)",
                  (code, meta.get("basis", ""), meta.get("source", ""), meta.get("updated", ""),
                   meta.get("last_date", ""), meta.get("start", ""), int(meta.get("rows") or 0)))
        c.commit()
    except Exception:
        try:
            c.rollback()
        except Exception:
            pass
        raise
    _drop_chart_cache()


# ---------- 指数日线（基准专用，不进个股横截面） ----------
def index_write(code: str, rows: list[tuple[str, float]]) -> int:
    """写入指数日线，rows 为 [(date, close)]，重复日期覆盖。"""
    if not rows:
        return 0
    conn().executemany(
        "INSERT INTO index_bars(code,date,close) VALUES(?,?,?) "
        "ON CONFLICT(code,date) DO UPDATE SET close=excluded.close",
        [(str(code), str(d)[:10], float(v)) for d, v in rows])
    conn().commit()
    return len(rows)


def index_series(code: str, start: str = "", end: str = "") -> list[tuple[str, float]]:
    q = "SELECT date,close FROM index_bars WHERE code=? AND close IS NOT NULL"
    args: list = [str(code)]
    if start:
        q += " AND date>=?"
        args.append(str(start)[:10])
    if end:
        q += " AND date<=?"
        args.append(str(end)[:10])
    q += " ORDER BY date"
    return [(r[0], float(r[1])) for r in conn().execute(q, args)]


def index_last(code: str) -> str:
    r = conn().execute("SELECT max(date) FROM index_bars WHERE code=?", (str(code),)).fetchone()
    return (r[0] or "") if r else ""


def meta_of(code: str) -> dict:
    r = conn().execute("SELECT basis,source,updated,last_date,start,rows FROM bar_meta WHERE code=?",
                       (str(code).zfill(6),)).fetchone()
    if not r:
        return {}
    return {"code": str(code).zfill(6), "basis": r[0], "source": r[1], "updated": r[2],
            "last_date": r[3], "start": r[4], "rows": r[5]}


def meta_map() -> dict[str, dict]:
    """全部 meta 一次取回（增量挑股票 / 限量优先级排序用）。"""
    out = {}
    for r in conn().execute("SELECT code,basis,source,updated,last_date,start,rows FROM bar_meta"):
        out[r[0]] = {"code": r[0], "basis": r[1], "source": r[2], "updated": r[3],
                     "last_date": r[4], "start": r[5], "rows": r[6]}
    return out


def cached_codes() -> list[str]:
    return [r[0] for r in conn().execute("SELECT code FROM bar_meta ORDER BY code")]


def cached_count() -> int:
    return int(conn().execute("SELECT COUNT(*) FROM bar_meta").fetchone()[0])


def data_day() -> str:
    """全市场「数据日」：多数股票都到齐的那个交易日。

    不能用 MAX(date) 当数据日：北交所走腾讯通道、个别股票被快照单独补齐时，
    会零星写进一两根当天（或次日）的 bar，全市场其实还停在昨天，
    MAX 却已经跳到新的一天 —— 时效检查据此判断就永远显示「已是最新」。
    取众数（并列取较早的一天）才代表「这一天的截面是全市场都有的」。
    """
    rows = conn().execute(
        "SELECT last_date, COUNT(*) FROM bar_meta WHERE last_date<>'' GROUP BY last_date"
    ).fetchall()
    if not rows:
        return ""
    best = max(int(n) for _d, n in rows)
    days = sorted(str(d)[:10] for d, n in rows if int(n) == best)
    return days[0] if days else ""


def data_day_cover(day: str) -> float:
    """某一天在缓存里的覆盖率（0~1），用来说明「这一天到底算不算齐」。

    分母只算「当前名单里还在市」的代码，和 bulkdata.status() 的口径保持一致。

    为什么不能拿 bar_meta 的总数当分母：bar_meta 里永远留着一批已退市 / 改码的
    历史遗留代码（本项目实测 68 只，最早停在 2018 年）。它们永远不可能跟到最新
    交易日，等于分母永久虚高 —— 数据明明齐了，覆盖率也上不了 100%，侧栏那条
    「重跑一次增量即可补齐」就一直挂着，而重跑一万次也补不上。
    bulkdata 早就发现了这个问题并只按当前名单算，这里没跟上，于是同一份数据
    在「股票池页」和「侧栏待办」显示了两个不同的覆盖率。
    """
    day = str(day or "")[:10]
    if not day:
        return 0.0
    alive = _alive_codes()
    if alive is None:
        total = cached_count()
        if not total:
            return 0.0
        n = conn().execute("SELECT COUNT(*) FROM bar_meta WHERE last_date=?",
                           (day,)).fetchone()[0]
        return round(int(n) / total, 4)
    if not alive:
        return 0.0
    ph = ",".join("?" * len(alive))
    n = conn().execute(
        "SELECT COUNT(*) FROM bar_meta WHERE last_date=? AND code IN (%s)" % ph,
        (day, *alive)).fetchone()[0]
    return round(int(n) / len(alive), 4)


# 在市名单的短缓存：覆盖率会被前端反复轮询，每次读 5000 行 CSV 不划算。
_ALIVE = {"day": "", "codes": None}


def _alive_codes() -> list[str] | None:
    """当前名单里在市（未退市）的代码；名单不可用就返回 None，调用方退回旧口径。

    两个数据源要合起来用，谁都不能单独当分母：
      - listing.csv（baostock query_stock_basic）有 ipo/out_date，能判退市，
        但 **baostock 完全不覆盖北交所**，357 只 920xxx 一行都没有；
      - universe.csv（东财 clist）覆盖全市场含北交所，但只有「当前时点」，无退市信息。

    所以口径是：以 universe 为主干（才是「当前全 A」），再减掉 listing 里
    明确标了 out_date 的。listing 里查不到的（北交所）一律算在市 ——
    未知不误杀，和 listing.as_of 的取舍一致。
    """
    try:
        import datetime as _dt
        today = _dt.date.today().isoformat()
        if _ALIVE["day"] == today and _ALIVE["codes"] is not None:
            return _ALIVE["codes"]
        import csv
        p = DATA / "universe.csv"
        if not p.exists():
            return None
        with open(p, encoding="utf-8-sig") as f:
            codes = [str(r.get("code") or "").zfill(6) for r in csv.DictReader(f)]
        codes = [c for c in codes if c and c != "000000"]
        if not codes:
            return None
        try:
            import listing
            rows = listing._rows() or {}
            if rows:
                dead = {c for c, r in rows.items()
                        if str(r.get("out_date") or "").strip()
                        or str(r.get("status") or "") == "0"}
                if dead:
                    codes = [c for c in codes if c not in dead]
        except Exception:
            pass
        if not codes:
            return None
        _ALIVE["day"] = today
        _ALIVE["codes"] = codes
        return codes
    except Exception:
        return None


def has_code(code: str) -> bool:
    return conn().execute("SELECT 1 FROM bar_meta WHERE code=?",
                          (str(code).zfill(6),)).fetchone() is not None


def clear_bars() -> int:
    """清空日线缓存。

    980 万行一次性 DELETE 会让 WAL 暴涨、写锁持续几十秒，其它写连接（行情增量、
    账本同步）会撞上 busy_timeout 被记成失败。这里按 500 只一批提交，把长事务拆开。
    """
    c = conn()
    n = cached_count()
    codes = [r[0] for r in c.execute("SELECT code FROM bar_meta").fetchall()]
    try:
        for i in range(0, len(codes), 500):
            batch = codes[i:i + 500]
            qs = ",".join("?" * len(batch))
            c.execute("DELETE FROM bars WHERE code IN (%s)" % qs, batch)
            c.execute("DELETE FROM bar_meta WHERE code IN (%s)" % qs, batch)
            c.commit()
        # 兜底：bar_meta 里没有、但 bars 里残留的（理论上不该有）
        if c.execute("SELECT 1 FROM bars LIMIT 1").fetchone():
            c.execute("DELETE FROM bars")
        c.commit()
    except Exception:
        try:
            c.rollback()
        except Exception:
            pass
        raise
    return n


# --------------------------------------------------------------------------
# 选股记录
# --------------------------------------------------------------------------

def picks_replace(as_of: str, rows: list[dict]) -> tuple[int, int, int]:
    """写入一个选股批次；同一 (as_of, recorded_at) 重跑时覆盖该批。

    不同批次（同一数据日改了参数再选）会各自保留，记录页按批次展示；
    T+N 后验也按批次聚合，避免把几次不同实验混成一期。
    """
    as_of = str(as_of)[:10]
    if not rows:
        return 0, 0, picks_count()
    rec = str(rows[0].get("recorded_at") or "")
    data = [(as_of, rec, str(r.get("code") or "").zfill(6), r.get("name") or "",
             r.get("industry") or "", _i(r.get("rank")), _f(r.get("score")),
             _f(r.get("close"))) for r in rows]
    c = conn()
    old = int(c.execute("SELECT COUNT(*) FROM picks WHERE as_of=? AND recorded_at=?",
                        (as_of, rec)).fetchone()[0])
    try:
        c.execute("DELETE FROM picks WHERE as_of=? AND recorded_at=?", (as_of, rec))
        c.executemany(
            "INSERT OR REPLACE INTO picks(as_of,recorded_at,code,name,industry,rank,score,close) "
            "VALUES(?,?,?,?,?,?,?,?)", data)
        c.commit()
    except Exception:
        try:
            c.rollback()
        except Exception:
            pass
        raise
    total = int(c.execute("SELECT COUNT(*) FROM picks").fetchone()[0])
    return len(data), old, total


def picks_delete(as_of: str, recorded_at: str) -> int:
    """删除一个批次（as_of + recorded_at 唯一定位），返回删除条数。

    同一批的空头辩护一起删：它解释的就是「这一批为什么留这几只」，
    批次没了还留着理由，下次同 as_of 的新批次会看到一份对不上的结论。
    """
    c = conn()
    cur = c.execute("DELETE FROM picks WHERE as_of=? AND recorded_at=?",
                    (str(as_of)[:10], str(recorded_at)))
    try:
        c.execute("DELETE FROM pick_bear WHERE as_of=? AND recorded_at=?",
                  (str(as_of)[:10], str(recorded_at)))
    except Exception:
        pass
    c.commit()
    return int(cur.rowcount)


def bear_put(as_of: str, recorded_at: str, payload: dict, mode: str = "") -> int:
    """把一批候选的空头辩护结果随批次存下来，返回写入条数（0/1）。

    和 `pick_archive` 的区别：档案记「选了什么、被哪层漏斗淘汰」，
    这里单独存辩护全文（每只票 ≥3 条理由 + 触发条件 + 裁决理由），
    因为它是另一个模型产出的、可能要重跑，混在档案里会让档案越来越大。
    """
    as_of = str(as_of)[:10]
    rec = str(recorded_at or "")
    if not rec or not isinstance(payload, dict):
        return 0
    c = conn()
    c.execute("INSERT OR REPLACE INTO pick_bear(as_of,recorded_at,at,mode,payload) "
              "VALUES(?,?,?,?,?)",
              (as_of, rec, dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               str(mode or payload.get("mode") or ""),
               json.dumps(payload, ensure_ascii=False, default=_jsonable)))
    c.commit()
    return 1


def bear_get(as_of: str = "", recorded_at: str = "") -> dict | None:
    """读一批的空头辩护；只给 as_of 时取该数据日最近存的一份。"""
    c = conn()
    if recorded_at:
        row = c.execute("SELECT payload FROM pick_bear WHERE as_of=? AND recorded_at=?",
                        (str(as_of)[:10], str(recorded_at))).fetchone()
    elif as_of:
        row = c.execute("SELECT payload FROM pick_bear WHERE as_of=? "
                        "ORDER BY recorded_at DESC LIMIT 1", (str(as_of)[:10],)).fetchone()
    else:
        row = c.execute("SELECT payload FROM pick_bear ORDER BY as_of DESC, recorded_at DESC "
                        "LIMIT 1").fetchone()
    if not row or not row[0]:
        return None
    try:
        return json.loads(row[0])
    except Exception:
        return None


def llm_put(as_of: str, recorded_at: str, payload: dict, mode: str = "",
            model: str = "") -> int:
    """把一批候选的 LLM 重排结果（分数 / 理由 / 名次）随批次存库。

    以前只写 data/screen/llm_last.json 单个文件，只能记住「最近一次」：
    换一批选股就整体覆盖，恢复时又要求候选集完全相等，于是改了 TopN 就恢复不出来，
    界面上表现为「刷新一下 LLM 分析就没了」。按 (as_of, recorded_at) 入库后，
    每一批都能各自取回，互不覆盖。
    """
    as_of = str(as_of)[:10]
    rec = str(recorded_at or "")
    if not rec or not isinstance(payload, dict):
        return 0
    items = payload.get("items") or payload.get("rows") or []
    if not items:
        return 0
    body = {"as_of": as_of, "recorded_at": rec,
            "mode": payload.get("mode", "local"),
            "model": payload.get("model", ""),
            "saved_at": payload.get("saved_at") or _now(),
            "items": items}
    c = conn()
    c.execute("INSERT OR REPLACE INTO pick_llm(as_of,recorded_at,at,mode,model,payload) "
              "VALUES(?,?,?,?,?,?)",
              (as_of, rec, _now(), str(mode or body["mode"]), str(model or body["model"]),
               json.dumps(body, ensure_ascii=False, default=_jsonable)))
    c.commit()
    return 1


def llm_get(as_of: str = "", recorded_at: str = "") -> dict | None:
    """读一批的 LLM 重排结果；只给 as_of 时取该数据日最近存的一份。"""
    c = conn()
    if recorded_at:
        row = c.execute("SELECT payload, recorded_at FROM pick_llm WHERE as_of=? AND recorded_at=?",
                        (str(as_of)[:10], str(recorded_at))).fetchone()
    elif as_of:
        row = c.execute("SELECT payload, recorded_at FROM pick_llm WHERE as_of=? "
                        "ORDER BY recorded_at DESC LIMIT 1", (str(as_of)[:10],)).fetchone()
    else:
        row = c.execute("SELECT payload, recorded_at FROM pick_llm "
                        "ORDER BY as_of DESC, recorded_at DESC LIMIT 1").fetchone()
    if not row or not row[0]:
        return None
    try:
        d = json.loads(row[0])
        # 12-01 之前写入的存档 body 里没有 recorded_at；从列回填，
        # 让前端的批次校验对历史数据同样生效（否则旧批次会被当成无批次而放行）。
        if not d.get("recorded_at"):
            d["recorded_at"] = str(row[1] or "")
        return d
    except Exception:
        return None


def llm_list(limit: int = 50) -> list[dict]:
    """按批次列出 LLM 重排存档（最新在前），供「重排前后 TopN」离线 A/B 使用。

    本地规则解读（mode=local）也会入库，但它不是 AI 判断，调用方要自行过滤。
    """
    c = conn()
    rows = c.execute(
        "SELECT as_of,recorded_at,at,mode,model,payload FROM pick_llm "
        "ORDER BY as_of DESC, recorded_at DESC LIMIT ?",
        (max(1, min(int(limit), 500)),)).fetchall()
    out = []
    for as_of, rec, at, mode, model, payload in rows:
        try:
            body = json.loads(payload or "{}")
        except Exception:
            continue
        out.append({"as_of": str(as_of or "")[:10], "recorded_at": str(rec or ""),
                    "at": at, "mode": mode or body.get("mode", ""),
                    "model": model or body.get("model", ""), "payload": body})
    return out


def llm_latest(as_of: str = "") -> dict | None:
    """取最新一份重排结果（优先同一数据日，否则取全库最近一份）。

    恢复候选榜用这个：翻页/刷新时数据日可能已经往前走了，但上一批的解读仍然有效，
    只要按代码取交集套回去即可。
    """
    p = llm_get(as_of=as_of) if as_of else None
    return p or llm_get()


def picks_frame() -> pd.DataFrame:
    rows = conn().execute(
        "SELECT as_of,code,name,industry,rank,score,close,recorded_at FROM picks").fetchall()
    d = pd.DataFrame([tuple(r) for r in rows],
                     columns=["as_of", "code", "name", "industry", "rank", "score",
                              "close", "recorded_at"])
    if len(d):
        d["code"] = d["code"].astype(str).str.zfill(6)
        d["as_of"] = d["as_of"].astype(str)
        d["recorded_at"] = d["recorded_at"].astype(str)
    return d


def picks_count() -> int:
    return int(conn().execute("SELECT COUNT(*) FROM picks").fetchone()[0])


def picks_version() -> tuple:
    """记录页缓存键：条数 + 最近记录时间（替代旧 CSV 的 mtime/size）。"""
    r = conn().execute("SELECT COUNT(*), MAX(recorded_at) FROM picks").fetchone()
    return (int(r[0]), r[1] or "")


# --------------------------------------------------------------------------
# 选股附注（因子值 / 漏斗层 / LLM 裁决）与决策档案
# --------------------------------------------------------------------------

def picks_meta_put(as_of: str, recorded_at: str, rows: list[dict]) -> int:
    """写入一个批次的附注。rows: [{code, ...任意字段}]。

    与 picks 分开存的原因：picks 的列要稳定（历史批次共用），而附注的字段会
    随分析维度演进（今天加漏斗层、明天加 LLM 裁决），用 JSON 才不会每次改表。
    """
    as_of = str(as_of)[:10]
    rec = str(recorded_at or "")
    if not rows or not rec:
        return 0
    data = []
    for r in rows:
        code = str(r.get("code") or "").zfill(6)
        if not code:
            continue
        payload = {k: v for k, v in r.items() if k != "code"}
        data.append((as_of, rec, code,
                     json.dumps(payload, ensure_ascii=False, default=_jsonable)))
    if not data:
        return 0
    c = conn()
    try:
        c.execute("DELETE FROM picks_meta WHERE as_of=? AND recorded_at=?", (as_of, rec))
        c.executemany("INSERT OR REPLACE INTO picks_meta(as_of,recorded_at,code,payload) "
                      "VALUES(?,?,?,?)", data)
        c.commit()
    except Exception:
        try:
            c.rollback()
        except Exception:
            pass
        raise
    return len(data)


def _jsonable(v):
    """numpy 标量 / NaN 转成 JSON 安全值（附注里全是因子值，最容易踩这个）。"""
    try:
        if isinstance(v, float) and v != v:
            return None
        if hasattr(v, "item"):
            return v.item()
    except Exception:
        pass
    return str(v) if v is not None else None


def picks_meta_map(as_of: str = "", recorded_at: str = "") -> dict:
    """(as_of, recorded_at, code) → 附注 dict。带参数时只取该批次。"""
    sql = "SELECT as_of,recorded_at,code,payload FROM picks_meta"
    args: tuple = ()
    if as_of and recorded_at:
        sql += " WHERE as_of=? AND recorded_at=?"
        args = (str(as_of)[:10], str(recorded_at))
    out = {}
    for r in conn().execute(sql, args).fetchall():
        try:
            out[(str(r[0]), str(r[1]), str(r[2]))] = json.loads(r[3] or "{}")
        except Exception:
            out[(str(r[0]), str(r[1]), str(r[2]))] = {}
    return out


def archive_put(as_of: str, recorded_at: str, payload: dict) -> int:
    """存一份完整决策快照（TopN 因子值 / 模型分 / LLM 理由 / 否决理由）。

    半年后复盘「当时为什么选它」时，只有这份档案能回答；runs/syslog 只记了动作。
    """
    c = conn()
    cur = c.execute("INSERT INTO pick_archive(as_of,recorded_at,at,payload) VALUES(?,?,?,?)",
                    (str(as_of)[:10], str(recorded_at or ""),
                     dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                     json.dumps(payload, ensure_ascii=False, default=_jsonable)))
    c.commit()
    return int(cur.lastrowid or 0)


def archive_meta_list(limit: int = 20, as_of: str = "") -> list[dict]:
    """只取摘要列，不解析 payload。

    resume 要在 40 份存档里找「recorded_at 匹配」的那一份，每份 payload 可能
    几 MB（含 3000 条淘汰明细）。先把摘要查出来定位 id，再单独读那一份，
    比一次拉 40 份完整 JSON 快一个数量级。
    """
    sql = "SELECT id,as_of,recorded_at,at FROM pick_archive"
    args: tuple = ()
    if as_of:
        sql += " WHERE as_of=?"
        args = (str(as_of)[:10],)
    sql += " ORDER BY id DESC LIMIT ?"
    return [{"id": r[0], "as_of": r[1], "recorded_at": r[2], "at": r[3]}
            for r in conn().execute(sql, args + (int(limit),)).fetchall()]


def archive_list(limit: int = 20, as_of: str = "") -> list[dict]:
    sql = "SELECT id,as_of,recorded_at,at,payload FROM pick_archive"
    args: tuple = ()
    if as_of:
        sql += " WHERE as_of=?"
        args = (str(as_of)[:10],)
    sql += " ORDER BY id DESC LIMIT ?"
    out = []
    for r in conn().execute(sql, args + (int(limit),)).fetchall():
        try:
            payload = json.loads(r[4] or "{}")
        except Exception:
            payload = {}
        out.append({"id": r[0], "as_of": r[1], "recorded_at": r[2], "at": r[3],
                    "payload": payload})
    return out


def archive_get(aid: int) -> dict:
    r = conn().execute("SELECT id,as_of,recorded_at,at,payload FROM pick_archive WHERE id=?",
                       (int(aid),)).fetchone()
    if not r:
        return {}
    try:
        payload = json.loads(r[4] or "{}")
    except Exception:
        payload = {}
    return {"id": r[0], "as_of": r[1], "recorded_at": r[2], "at": r[3], "payload": payload}


# --------------------------------------------------------------------------
# 单股分析存档：每次分析一份，列表要轻量，所以摘要字段单独成列
# --------------------------------------------------------------------------

def report_put(code: str, as_of: str, payload: dict, mode: str = "",
               model: str = "", name: str = "", score=None, rank=None,
               price=None, pct=None) -> int:
    c = conn()
    cur = c.execute(
        "INSERT INTO stock_report(code,name,as_of,at,mode,model,score,rank,price,pct,payload)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (str(code).zfill(6), str(name or ""), str(as_of)[:10],
         dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
         str(mode or ""), str(model or "")[:80],
         _f(score), _i(rank), _f(price), _f(pct),
         json.dumps(payload, ensure_ascii=False, default=_jsonable)))
    c.commit()
    return int(cur.lastrowid or 0)


def report_list(code: str = "", limit: int = 60) -> list[dict]:
    """历史列表只取摘要列，不解析 payload（每次分析几 KB，列表页没必要全读）。"""
    sql = "SELECT id,code,name,as_of,at,mode,model,score,rank,price,pct FROM stock_report"
    args: tuple = ()
    if code:
        sql += " WHERE code=?"
        args = (str(code).zfill(6),)
    sql += " ORDER BY id DESC LIMIT ?"
    return [{"id": r[0], "code": r[1], "name": r[2], "as_of": r[3], "at": r[4],
             "mode": r[5], "model": r[6], "score": r[7], "rank": r[8],
             "price": r[9], "pct": r[10]}
            for r in conn().execute(sql, args + (int(limit),)).fetchall()]


def report_get(rid: int) -> dict:
    r = conn().execute(
        "SELECT id,code,name,as_of,at,mode,model,score,rank,price,pct,payload"
        " FROM stock_report WHERE id=?", (int(rid),)).fetchone()
    if not r:
        return {}
    try:
        payload = json.loads(r[11] or "{}")
    except Exception:
        payload = {}
    return {"id": r[0], "code": r[1], "name": r[2], "as_of": r[3], "at": r[4],
            "mode": r[5], "model": r[6], "score": r[7], "rank": r[8],
            "price": r[9], "pct": r[10], "payload": payload}


def report_delete(rid: int) -> int:
    c = conn()
    n = c.execute("DELETE FROM stock_report WHERE id=?", (int(rid),)).rowcount
    c.commit()
    return int(n or 0)


def report_clear(code: str) -> int:
    c = conn()
    n = c.execute("DELETE FROM stock_report WHERE code=?",
                  (str(code).zfill(6),)).rowcount
    c.commit()
    return int(n or 0)


# --------------------------------------------------------------------------
# 风险预算日表：一天一行，看使用率走势
# --------------------------------------------------------------------------

def risk_daily_put(d: dict) -> int:
    """按账本日期 upsert。同一天多次刷新只更新数值，不新增行。"""
    day = str(d.get("date") or "")[:10]
    if not day:
        return 0
    c = conn()
    c.execute(
        "INSERT INTO risk_daily(date,total,budget,usage,top_code,top_name,top_risk,"
        "exposure,n_pos,at) VALUES(?,?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(date) DO UPDATE SET total=excluded.total,budget=excluded.budget,"
        " usage=excluded.usage,top_code=excluded.top_code,top_name=excluded.top_name,"
        " top_risk=excluded.top_risk,exposure=excluded.exposure,n_pos=excluded.n_pos,"
        " at=excluded.at",
        (day, _f(d.get("total")), _f(d.get("budget")), _f(d.get("usage")),
         str(d.get("top_code") or "")[:12], str(d.get("top_name") or "")[:40],
         _f(d.get("top_risk")), _f(d.get("exposure")), _i(d.get("n_pos")),
         dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    c.execute("DELETE FROM risk_daily WHERE date NOT IN "
              "(SELECT date FROM risk_daily ORDER BY date DESC LIMIT 400)")
    c.commit()
    return 1


def risk_daily_list(limit: int = 30) -> list[dict]:
    """按日期升序返回，前端画趋势时不用再倒序。"""
    rows = conn().execute(
        "SELECT date,total,budget,usage,top_code,top_name,top_risk,exposure,n_pos,at"
        " FROM risk_daily ORDER BY date DESC LIMIT ?", (int(limit),)).fetchall()
    out = [{"date": r[0], "total": r[1], "budget": r[2], "usage": r[3],
            "top_code": r[4], "top_name": r[5], "top_risk": r[6],
            "exposure": r[7], "n_pos": r[8], "at": r[9]} for r in rows]
    out.reverse()
    return out


# --------------------------------------------------------------------------
# 目标持仓计划：最近一份用于对比实际成交
# --------------------------------------------------------------------------

def plan_put(payload: dict) -> int:
    """存一份计划，只保留最近 60 份 —— 计划是过程记录，不是长期资产。"""
    c = conn()
    cur = c.execute("INSERT INTO plan(at,as_of,payload) VALUES(?,?,?)",
                    (dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                     str(payload.get("date") or "")[:10],
                     json.dumps(payload, ensure_ascii=False, default=_jsonable)))
    c.execute("DELETE FROM plan WHERE id NOT IN "
              "(SELECT id FROM plan ORDER BY id DESC LIMIT 60)")
    c.commit()
    return int(cur.lastrowid or 0)


def plan_latest() -> dict:
    r = conn().execute("SELECT id,at,as_of,payload FROM plan ORDER BY id DESC LIMIT 1").fetchone()
    if not r:
        return {}
    try:
        payload = json.loads(r[3] or "{}")
    except Exception:
        payload = {}
    return {"id": r[0], "at": r[1], "as_of": r[2], "payload": payload}


# --------------------------------------------------------------------------
# 实验记录：训练 / 回放 / 参数曲面各一行，用来回答「这个数字是谁跑出来的」
# --------------------------------------------------------------------------

_EXP_COLS = ("id", "kind", "created", "git_sha", "data_hash",
             "feature_version", "params", "metrics", "artifacts", "note")


def _exp_row(r) -> dict:
    d = dict(zip(_EXP_COLS, r))
    for k in ("params", "metrics", "artifacts"):
        try:
            d[k] = json.loads(d.get(k) or "{}")
        except Exception:
            d[k] = {}
    return d


def exp_put(rec: dict) -> str:
    """写一条实验记录，返回 id。

    id 由「时间 + 参数指纹」构成，重复跑同一组参数会得到不同 id（时间不同），
    但参数指纹相同 —— 这样既能保留每次运行，又能在页面上看出「同一组参数跑了两遍」。
    """
    c = conn()
    eid = str(rec.get("id") or "").strip()
    if not eid:
        eid = dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + str(rec.get("kind") or "exp")[:8]
    c.execute(
        "INSERT OR REPLACE INTO experiments"
        "(id,kind,created,git_sha,data_hash,feature_version,params,metrics,artifacts,note)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        (eid, str(rec.get("kind") or ""),
         str(rec.get("created") or dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
         str(rec.get("git_sha") or ""), str(rec.get("data_hash") or ""),
         int(rec.get("feature_version") or 0),
         json.dumps(rec.get("params") or {}, ensure_ascii=False, default=_jsonable),
         json.dumps(rec.get("metrics") or {}, ensure_ascii=False, default=_jsonable),
         json.dumps(rec.get("artifacts") or {}, ensure_ascii=False, default=_jsonable),
         str(rec.get("note") or "")))
    c.commit()
    return eid


def exp_list(limit: int = 30, kind: str = "") -> list[dict]:
    """按时间倒序列出实验；kind 为空则不过滤。"""
    sql = "SELECT " + ",".join(_EXP_COLS) + " FROM experiments"
    args: list = []
    if kind:
        sql += " WHERE kind=?"
        args.append(kind)
    sql += " ORDER BY created DESC, id DESC LIMIT ?"
    args.append(max(1, min(int(limit or 30), 300)))
    return [_exp_row(r) for r in conn().execute(sql, args)]


def exp_get(eid: str) -> dict | None:
    r = conn().execute("SELECT " + ",".join(_EXP_COLS) +
                       " FROM experiments WHERE id=?", (str(eid),)).fetchone()
    return _exp_row(r) if r else None


def exp_latest(kind: str = "") -> dict | None:
    rows = exp_list(1, kind)
    return rows[0] if rows else None


# --------------------------------------------------------------------------
# 实盘账本
# --------------------------------------------------------------------------

def ledger_put(day: str, rec: dict) -> None:
    c = conn()
    c.execute("INSERT OR REPLACE INTO ledger_days VALUES(?,?)",
              (str(day)[:10], json.dumps(rec, ensure_ascii=False)))
    c.commit()


def ledger_get(day: str) -> dict:
    r = conn().execute("SELECT payload FROM ledger_days WHERE day=?", (str(day)[:10],)).fetchone()
    if not r:
        return {}
    try:
        return json.loads(r[0]) or {}
    except Exception:
        return {}


def ledger_days() -> list[str]:
    return [r[0] for r in conn().execute("SELECT day FROM ledger_days ORDER BY day DESC")]


def ledger_all(limit: int = 800) -> list[dict]:
    out = []
    for r in conn().execute("SELECT payload FROM ledger_days ORDER BY day DESC LIMIT ?",
                            (int(limit),)):
        try:
            d = json.loads(r[0])
            if d:
                out.append(d)
        except Exception:
            continue
    return out


def kv_upsert(table: str, items: list[tuple[str, str, dict]]) -> int:
    """按去重键幂等写入，返回新增条数。items: (key, date, row)。"""
    if table not in _KV_TABLES or not items:
        return 0
    c = conn()
    before = c.total_changes
    c.executemany("INSERT OR IGNORE INTO %s VALUES(?,?,?)" % table,
                  [(k, d, json.dumps(r, ensure_ascii=False)) for k, d, r in items])
    c.commit()
    return int(c.total_changes - before)


def kv_rows(table: str) -> list[dict]:
    if table not in _KV_TABLES:
        return []
    out = []
    for r in conn().execute("SELECT payload FROM %s ORDER BY date, k" % table):
        try:
            out.append(json.loads(r[0]))
        except Exception:
            continue
    return out


def kv_count(table: str) -> int:
    if table not in _KV_TABLES:
        return 0
    return int(conn().execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0])


# --------------------------------------------------------------------------
# 更新记录（数据中枢统一日志：流水线多步 + 各页快捷单步）
# --------------------------------------------------------------------------

def _now() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def run_start(kind: str, trigger: str = "manual", level: str = "") -> int:
    """开一条运行记录（ok=NULL 表示进行中），返回 id。"""
    c = conn()
    cur = c.execute("INSERT INTO runs(kind,trigger,level,started,ok) VALUES(?,?,?,?,NULL)",
                    (kind, trigger, level, _now()))
    c.commit()
    return int(cur.lastrowid)


def run_finish(rid: int, ok: bool, steps=None, data_day: str = "", error: str = "") -> None:
    c = conn()
    c.execute("UPDATE runs SET finished=?, ok=?, steps=?, data_day=?, error=? WHERE id=?",
              (_now(), 1 if ok else 0, json.dumps(steps or [], ensure_ascii=False),
               str(data_day or "")[:10], str(error or "")[:300], int(rid)))
    c.commit()


def run_log(kind: str, ok: bool, steps=None, trigger: str = "shortcut", level: str = "",
            data_day: str = "", error: str = "", started: str = "", ms: int = 0) -> int:
    """同步快捷操作一次性落一条记录（started/finished 同刻，耗时由 ms 给出）。"""
    c = conn()
    at = started or _now()
    cur = c.execute(
        "INSERT INTO runs(kind,trigger,level,started,finished,ok,data_day,steps,error) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (kind, trigger, level, at, at, 1 if ok else 0, str(data_day or "")[:10],
         json.dumps(steps or [], ensure_ascii=False), str(error or "")[:300]))
    c.commit()
    return int(cur.lastrowid)


def _run_row(r) -> dict:
    try:
        steps = json.loads(r[8]) if r[8] else []
    except Exception:
        steps = []
    ms = 0
    try:
        t0 = dt.datetime.strptime(r[4], "%Y-%m-%d %H:%M:%S")
        t1 = dt.datetime.strptime(r[5], "%Y-%m-%d %H:%M:%S") if r[5] else t0
        ms = int((t1 - t0).total_seconds() * 1000)
    except Exception:
        ms = 0
    if not ms and steps:
        ms = sum(int(s.get("ms") or 0) for s in steps)
    return {"id": r[0], "kind": r[1], "trigger": r[2], "level": r[3],
            "started": r[4], "finished": r[5],
            "ok": (None if r[6] is None else bool(r[6])),
            "data_day": r[7], "steps": steps, "error": r[9], "ms": ms}


def runs_list(limit: int = 60) -> list[dict]:
    return [_run_row(r) for r in conn().execute(
        "SELECT id,kind,trigger,level,started,finished,ok,data_day,steps,error "
        "FROM runs ORDER BY id DESC LIMIT ?", (int(limit),))]


def run_get(rid: int) -> dict | None:
    r = conn().execute(
        "SELECT id,kind,trigger,level,started,finished,ok,data_day,steps,error "
        "FROM runs WHERE id=?", (int(rid),)).fetchone()
    return _run_row(r) if r else None


def runs_page(limit: int = 60, offset: int = 0, kind: str = "", trigger: str = "",
              ok: str = "", q: str = "") -> dict:
    """更新记录分页 + 筛选。runs 是「做过什么、成没成」，保留全部，不做清理。"""
    where, args = [], []
    if kind and kind != "all":
        where.append("kind=?")
        args.append(kind)
    if trigger and trigger != "all":
        where.append("trigger=?")
        args.append(trigger)
    if ok == "1":
        where.append("ok=1")
    elif ok == "0":
        where.append("ok=0")
    elif ok == "run":
        where.append("ok IS NULL")
    if q:
        where.append("(kind LIKE ? OR steps LIKE ? OR error LIKE ?)")
        args += ["%%%s%%" % q] * 3
    tail = (" WHERE " + " AND ".join(where)) if where else ""
    c = conn()
    total = int(c.execute("SELECT COUNT(*) FROM runs" + tail, args).fetchone()[0] or 0)
    rows = c.execute(
        "SELECT id,kind,trigger,level,started,finished,ok,data_day,steps,error "
        "FROM runs" + tail + " ORDER BY id DESC LIMIT ? OFFSET ?",
        args + [max(1, int(limit)), max(0, int(offset))]).fetchall()
    return {"ok": True, "runs": [_run_row(r) for r in rows], "total": total,
            "offset": int(offset), "limit": int(limit)}


# --------------------------------------------------------------------------
# 系统运行日志（syslog）
#
# 和 runs 的分工：
#   runs    = 一次「动作」的结果（谁、什么时候、成功否、几步、多久）—— 给业务看
#   syslog  = 过程中的细节与异常（为什么失败、退避到几点、降级到哪个源、异常栈）
# 用 ref 把两者串起来（syslog.ref 存 runs.id）。
# --------------------------------------------------------------------------

LOG_KEEP_DAYS = 30          # 保留天数
LOG_KEEP_ROWS = 50000       # 保留条数上限
_LOG_OFF = str(os.environ.get("QD_SYSLOG", "")).strip().lower() in ("0", "off", "false", "no")


def log(src: str, msg: str, level: str = "info", act: str = "",
        detail: str = "", ref: str = "") -> None:
    """写一条系统日志。

    **任何异常都吞掉**：写日志不能反过来把主流程弄挂 —— 排查工具自己先崩了最坑。
    debug 级别默认不落库（tick 每 30 秒一次，全存下来只会把有用的淹掉），
    排查时设环境变量 QD_SYSLOG=debug 再开。
    """
    if _LOG_OFF:
        return
    if level == "debug" and os.environ.get("QD_SYSLOG", "").lower() != "debug":
        return
    try:
        c = conn()
        c.execute("INSERT INTO syslog(at,level,src,act,msg,detail,ref) VALUES(?,?,?,?,?,?,?)",
                  (_now(), str(level)[:8], str(src)[:24], str(act)[:60],
                   str(msg)[:500], str(detail)[:4000], str(ref)[:64]))
        c.commit()
    except Exception:
        pass


def log_many(items, src: str = "ui") -> int:
    """批量写日志（前端把若干条右上角通知攒一拍再发过来）。

    一条 INSERT 一个事务，避免 30 条通知变成 30 次 fsync。返回实际写入条数。
    只接受 dict 列表，字段一律截断 —— 前端传来的东西不能信长度。
    """
    if _LOG_OFF or not items:
        return 0
    rows = []
    at = _now()
    for it in list(items)[:40]:
        if not isinstance(it, dict):
            continue
        lv = str(it.get("level") or "info").lower()
        if lv not in ("info", "warn", "error", "debug"):
            lv = "info"
        if lv == "debug" and os.environ.get("QD_SYSLOG", "").lower() != "debug":
            continue
        msg = str(it.get("msg") or "").strip()
        if not msg:
            continue
        rows.append((at, lv[:8], str(src)[:24], str(it.get("act") or "")[:60],
                     msg[:500], str(it.get("detail") or "")[:4000],
                     str(it.get("ref") or "")[:64]))
    if not rows:
        return 0
    try:
        c = conn()
        c.executemany("INSERT INTO syslog(at,level,src,act,msg,detail,ref) "
                      "VALUES(?,?,?,?,?,?,?)", rows)
        c.commit()
        return len(rows)
    except Exception:
        return 0


def _log_row(r) -> dict:
    return {"id": r[0], "at": r[1], "level": r[2], "src": r[3],
            "act": r[4] or "", "msg": r[5] or "", "detail": r[6] or "", "ref": r[7] or ""}


def logs_list(limit: int = 200, offset: int = 0, level: str = "", src: str = "",
              q: str = "") -> dict:
    where, args = [], []
    # URL 里的 "+" 会被按表单规则解成空格（warn+ → "warn "），这里统一还原，
    # 否则「需关注」筛选在直接用 curl / 旧浏览器时静默失效。
    level = str(level or "").strip().replace(" ", "+")
    src = str(src or "").strip()
    q = str(q or "").strip()
    if level and level != "all":
        if level == "warn+":                 # 只看需要关注的
            where.append("level IN ('warn','error')")
        else:
            where.append("level=?")
            args.append(level)
    if src and src != "all":
        where.append("src=?")
        args.append(src)
    if q:
        where.append("(msg LIKE ? OR detail LIKE ? OR act LIKE ? OR src LIKE ?)")
        args += ["%%%s%%" % q] * 4
    tail = (" WHERE " + " AND ".join(where)) if where else ""
    c = conn()
    total = int(c.execute("SELECT COUNT(*) FROM syslog" + tail, args).fetchone()[0] or 0)
    rows = c.execute("SELECT id,at,level,src,act,msg,detail,ref FROM syslog" + tail +
                     " ORDER BY id DESC LIMIT ? OFFSET ?",
                     args + [max(1, min(1000, int(limit))), max(0, int(offset))]).fetchall()
    return {"ok": True, "items": [_log_row(r) for r in rows], "total": total,
            "offset": int(offset), "limit": int(limit)}


def log_facets() -> dict:
    """来源清单 + 各级别计数：页面筛选下拉与徽标用。"""
    c = conn()
    srcs = [r[0] for r in c.execute(
        "SELECT src, COUNT(*) n FROM syslog GROUP BY src ORDER BY n DESC LIMIT 40")]
    cnt = {k: 0 for k in ("info", "warn", "error")}
    for lv, n in c.execute("SELECT level, COUNT(*) FROM syslog GROUP BY level"):
        if lv in cnt:
            cnt[lv] = int(n or 0)
    # 最近 24 小时：判断「现在有没有在出问题」，全量计数会被历史噪声淹没
    since = (dt.datetime.now() - dt.timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
    recent = {k: 0 for k in ("info", "warn", "error")}
    for lv, n in c.execute(
            "SELECT level, COUNT(*) FROM syslog WHERE at>=? GROUP BY level", (since,)):
        if lv in recent:
            recent[lv] = int(n or 0)
    return {"ok": True, "sources": srcs, "counts": cnt, "recent": recent}


def log_prune(days: int = LOG_KEEP_DAYS, keep: int = LOG_KEEP_ROWS) -> int:
    """按时间和条数清理，返回删了多少条。

    runs 不动：那是业务事实，用户明确要求全部保留。
    """
    c = conn()
    n = 0
    try:
        cut = (dt.datetime.now() - dt.timedelta(days=max(1, int(days)))).strftime("%Y-%m-%d %H:%M:%S")
        n += int(c.execute("DELETE FROM syslog WHERE at<?", (cut,)).rowcount or 0)
        # 超过上限时按 id 截断（保留最新）
        row = c.execute("SELECT id FROM syslog ORDER BY id DESC LIMIT 1 OFFSET ?",
                        (max(1000, int(keep)),)).fetchone()
        if row:
            n += int(c.execute("DELETE FROM syslog WHERE id<=?", (int(row[0]),)).rowcount or 0)
        c.commit()
    except Exception:
        pass
    return n


def log_text(limit: int = 2000, level: str = "", src: str = "", q: str = "") -> str:
    """导出成纯文本，直接贴给排查用（也可当附件）。"""
    d = logs_list(limit=limit, level=level, src=src, q=q)
    out = ["# QuantDesk 运行日志  %s  共 %d 条（导出 %d 条）" %
           (_now(), d.get("total") or 0, len(d.get("items") or [])), ""]
    for x in reversed(d.get("items") or []):
        out.append("%s [%s] %s/%s %s%s" % (
            x["at"], x["level"].upper(), x["src"], x["act"] or "-", x["msg"],
            ("\n    " + x["detail"].replace("\n", "\n    ")) if x["detail"] else ""))
    return "\n".join(out)

# --------------------------------------------------------------------------
# 资金流（两融 / 龙虎榜 / 大宗 / 北向）
# --------------------------------------------------------------------------

CAP_COLS = ("lhb_net", "lhb_amt", "blk_amt", "blk_prem",
            "margin_bal", "margin_net", "north_ratio", "north_chg")


def capital_put(rows: list[dict]) -> int:
    """按 (code, date) 覆盖写一行。缺的字段写 NULL 而不是 0——
    「没上榜」和「净买额为 0」是两件事，混起来会让因子产生假信号。"""
    if not rows:
        return 0
    data = []
    for r in rows:
        code = str(r.get("code") or "").zfill(6)
        date = str(r.get("date") or "")[:10]
        if not code or len(date) != 10:
            continue
        vals = []
        for k in CAP_COLS:
            v = r.get(k)
            try:
                vals.append(None if v is None else float(v))
            except Exception:
                vals.append(None)
        data.append((code, date, *vals))
    if not data:
        return 0
    c = conn()
    c.executemany(
        "INSERT OR REPLACE INTO capital(code,date," + ",".join(CAP_COLS) + ") "
        "VALUES(?,?," + ",".join("?" * len(CAP_COLS)) + ")", data)
    c.commit()
    return len(data)


def capital_rows(codes: list[str] | None = None, start: str = "", end: str = "") -> pd.DataFrame:
    sql = ("SELECT code,date," + ",".join(CAP_COLS) + " FROM capital WHERE 1=1")
    args: list = []
    if codes:
        marks = ",".join("?" * len(codes))
        sql += " AND code IN (%s)" % marks
        args += [str(c).zfill(6) for c in codes]
    if start:
        sql += " AND date>=?"
        args.append(str(start)[:10])
    if end:
        sql += " AND date<=?"
        args.append(str(end)[:10])
    sql += " ORDER BY code, date"
    cur = conn().execute(sql, tuple(args))
    names = ["code", "date"] + list(CAP_COLS)
    return pd.DataFrame([tuple(r) for r in cur.fetchall()], columns=names)


def capital_meta() -> dict:
    """每个字段的最新日期与行数 —— 判断哪一路数据停了。"""
    c = conn()
    out = {}
    for k in CAP_COLS:
        r = c.execute("SELECT MAX(date), COUNT(*) FROM capital WHERE %s IS NOT NULL" % k).fetchone()
        out[k] = {"last": (r[0] or "") if r else "", "rows": int(r[1] or 0) if r else 0}
    r = c.execute("SELECT COUNT(*), MIN(date), MAX(date) FROM capital").fetchone()
    out["_all"] = {"rows": int(r[0] or 0), "start": r[1] or "", "end": r[2] or ""}
    return out


def amount_sum(codes: list[str], start: str, end: str) -> dict[str, float]:
    """区间成交额合计（批量、单条 SQL）。资金流因子要用它做分母。"""
    codes = [str(c).zfill(6) for c in (codes or [])]
    if not codes:
        return {}
    out: dict[str, float] = {}
    step = 400                      # 避开 SQLite 变量上限（默认 999）
    for i in range(0, len(codes), step):
        part = codes[i:i + step]
        marks = ",".join("?" * len(part))
        sql = ("SELECT code, SUM(amount) FROM bars WHERE code IN (%s) "
               "AND date>=? AND date<=? GROUP BY code" % marks)
        for code, amt in conn().execute(sql, tuple(part) + (str(start)[:10], str(end)[:10])):
            if amt:
                out[str(code)] = float(amt)
    return out


# --------------------------------------------------------------------------
# 模拟账户（sim_*）：账户 / 委托 / 成交 / 净值 / 决策审计
#
# 与实盘账本分开的理由见 _SCHEMA 注释。这里只做存储，不做撮合 ——
# 撮合口径（T+1 开盘、涨跌停、整手、费用）全部在 simtrade.py，
# 保证「价格公式」只有一处实现，测试也只需要守一处。
# --------------------------------------------------------------------------

_SIM_ACCOUNT_COLS = ("id", "name", "created", "updated", "initial_capital",
                     "cash", "auto_mode", "status", "params", "style", "guards", "note")


def _sim_account_row(r) -> dict:
    d = dict(zip(_SIM_ACCOUNT_COLS, r))
    for k in ("params", "style", "guards"):
        try:
            d[k] = json.loads(d.get(k) or "{}")
        except Exception:
            d[k] = {}
    for k in ("initial_capital", "cash"):
        try:
            d[k] = float(d.get(k) or 0)
        except (TypeError, ValueError):
            d[k] = 0.0
    return d


def sim_account_list() -> list[dict]:
    rows = conn().execute(
        "SELECT %s FROM sim_account ORDER BY id" % ",".join(_SIM_ACCOUNT_COLS)).fetchall()
    return [_sim_account_row(r) for r in rows]


def sim_account_get(aid: int) -> dict:
    r = conn().execute(
        "SELECT %s FROM sim_account WHERE id=?" % ",".join(_SIM_ACCOUNT_COLS),
        (int(aid),)).fetchone()
    return _sim_account_row(r) if r else {}


def sim_account_put(rec: dict) -> int:
    """新增或更新账户，返回 id。

    name 唯一：多个账户同名时页面上「主力账户」指代不清，且决策审计会串。
    重名直接报错而不是静默改名 —— 静默改名会让用户以为建了两个账户。

    更新走「读-合并-写」：只传 {'id':1,'status':'paused'} 时，
    没传的 cash / params / style 必须沿用旧值。直接按缺省 0 写会
    把账户现金清零、参数重置 —— 页面改一个开关就爆仓，属于最坏的那类 bug。
    """
    c = conn()
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    aid = int(rec.get("id") or 0)
    old: dict = {}
    if aid:
        old = sim_account_get(aid)
        if not old:
            raise ValueError("账户 %d 不存在" % aid)

    def pick(k, d=None):
        if k in rec and rec[k] is not None:
            return rec[k]
        if k in old:
            return old[k]
        return d

    name = str(pick("name", "") or "").strip()
    if not name:
        raise ValueError("账户名不能为空")
    dup = c.execute("SELECT id FROM sim_account WHERE name=? AND id<>?",
                    (name, aid)).fetchone()
    if dup:
        raise ValueError("账户名「%s」已存在" % name)
    vals = (name,
            float(pick("initial_capital", 0) or 0),
            float(pick("cash", 0) or 0),
            str(pick("auto_mode", "auto") or "auto"),
            str(pick("status", "active") or "active"),
            json.dumps(pick("params", {}) or {}, ensure_ascii=False, default=_jsonable),
            json.dumps(pick("style", {}) or {}, ensure_ascii=False, default=_jsonable),
            json.dumps(pick("guards", {}) or {}, ensure_ascii=False, default=_jsonable),
            str(pick("note", "") or ""))
    if aid:
        # created 不覆盖：账户的建立时间是可审计事实，改参数不该改写它
        c.execute("UPDATE sim_account SET name=?,initial_capital=?,cash=?,auto_mode=?,"
                  "status=?,params=?,style=?,guards=?,note=?,updated=? WHERE id=?",
                  vals + (now, aid))
        c.commit()
        return aid
    cur = c.execute("INSERT INTO sim_account(name,created,updated,initial_capital,cash,"
                    "auto_mode,status,params,style,guards,note) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (vals[0], str(rec.get("created") or now), now) + vals[1:])
    c.commit()
    return int(cur.lastrowid or 0)


def sim_account_cash(aid: int, cash: float) -> None:
    """只改现金（撮合后回写）。单独一个函数，避免为了改现金把整个账户读改写一遍。"""
    conn().execute("UPDATE sim_account SET cash=?, updated=? WHERE id=?",
                   (float(cash), dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    int(aid)))
    conn().commit()


def sim_account_delete(aid: int) -> int:
    """删账户连同它的委托/成交/净值/决策一起删。

    不留孤儿行：留着的话重新建一个同名账户会继承上一个账户的成交历史，
    净值曲线直接从半山腰开始 —— 这种「看起来有数据」的错误比空账户危险。
    """
    c = conn()
    aid = int(aid)
    n = 0
    for t in ("sim_fill", "sim_order", "sim_nav", "sim_decision", "sim_t0", "sim_peak"):
        n += c.execute("DELETE FROM %s WHERE account_id=?" % t, (aid,)).rowcount
    c.execute("DELETE FROM sim_account WHERE id=?", (aid,))
    c.commit()
    return n


_SIM_ORDER_COLS = ("id", "account_id", "as_of", "created", "decided", "code", "name",
                   "side", "qty", "ref_price", "status", "source", "need_human",
                   "human_reason", "reason", "decided_by", "fill_price", "fill_qty",
                   "commission", "tax", "slippage", "fee", "filled_at", "note")


def _sim_order_row(r) -> dict:
    d = dict(zip(_SIM_ORDER_COLS, r))
    for k in ("qty", "need_human", "fill_qty"):
        try:
            d[k] = int(d.get(k) or 0)
        except (TypeError, ValueError):
            d[k] = 0
    for k in ("ref_price", "fill_price", "commission", "tax", "slippage", "fee"):
        try:
            d[k] = float(d.get(k) or 0)
        except (TypeError, ValueError):
            d[k] = 0.0
    return d


def sim_order_put(rec: dict) -> int:
    c = conn()
    cur = c.execute(
        "INSERT INTO sim_order(account_id,as_of,created,code,name,side,qty,ref_price,"
        "status,source,need_human,human_reason,reason,note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (int(rec.get("account_id") or 0), str(rec.get("as_of") or ""),
         str(rec.get("created") or dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
         str(rec.get("code") or ""), str(rec.get("name") or ""),
         str(rec.get("side") or "buy"), int(rec.get("qty") or 0),
         float(rec.get("ref_price") or 0), str(rec.get("status") or "approved"),
         str(rec.get("source") or "auto"), 1 if rec.get("need_human") else 0,
         str(rec.get("human_reason") or ""), str(rec.get("reason") or ""),
         str(rec.get("note") or "")))
    c.commit()
    return int(cur.lastrowid or 0)


_ORDER_PATCHABLE = {"status", "decided", "decided_by", "fill_price", "fill_qty",
                    "commission", "tax", "slippage", "fee", "filled_at", "note",
                    "qty", "human_reason", "need_human"}


def sim_order_update(oid: int, patch: dict) -> int:
    """按白名单更新委托。白名单是必要的：account_id / code / side 改了
    就等于「同一张单换了标的」，成交历史会跟委托对不上。"""
    kv = {k: v for k, v in (patch or {}).items() if k in _ORDER_PATCHABLE}
    if not kv:
        return 0
    sql = "UPDATE sim_order SET " + ",".join("%s=?" % k for k in kv) + " WHERE id=?"
    cur = conn().execute(sql, tuple(kv.values()) + (int(oid),))
    conn().commit()
    return int(cur.rowcount or 0)


def sim_order_list(account_id: int = 0, status: str = "", limit: int = 200) -> list[dict]:
    sql = "SELECT %s FROM sim_order WHERE 1=1" % ",".join(_SIM_ORDER_COLS)
    args: list = []
    if account_id:
        sql += " AND account_id=?"
        args.append(int(account_id))
    if status:
        marks = ",".join("?" * len(status.split(",")))
        sql += " AND status IN (%s)" % marks
        args.extend(status.split(","))
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(int(limit))
    return [_sim_order_row(r) for r in conn().execute(sql, tuple(args)).fetchall()]


def sim_order_get(oid: int) -> dict:
    r = conn().execute("SELECT %s FROM sim_order WHERE id=?" % ",".join(_SIM_ORDER_COLS),
                       (int(oid),)).fetchone()
    return _sim_order_row(r) if r else {}


def sim_fill_put(rec: dict) -> int:
    c = conn()
    cur = c.execute(
        "INSERT INTO sim_fill(account_id,order_id,date,at,code,side,qty,price,amount,"
        "commission,tax,slippage,fee,note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (int(rec.get("account_id") or 0), int(rec.get("order_id") or 0),
         str(rec.get("date") or ""),
         str(rec.get("at") or dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
         str(rec.get("code") or ""), str(rec.get("side") or "buy"),
         int(rec.get("qty") or 0), float(rec.get("price") or 0),
         float(rec.get("amount") or 0), float(rec.get("commission") or 0),
         float(rec.get("tax") or 0), float(rec.get("slippage") or 0),
         float(rec.get("fee") or 0), str(rec.get("note") or "")))
    c.commit()
    return int(cur.lastrowid or 0)


def sim_fill_list(account_id: int = 0, limit: int = 500) -> list[dict]:
    sql = ("SELECT id,account_id,order_id,date,at,code,side,qty,price,amount,"
           "commission,tax,slippage,fee,note FROM sim_fill")
    args: list = []
    if account_id:
        sql += " WHERE account_id=?"
        args.append(int(account_id))
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(int(limit))
    keys = ("id", "account_id", "order_id", "date", "at", "code", "side", "qty",
            "price", "amount", "commission", "tax", "slippage", "fee", "note")
    return [dict(zip(keys, r)) for r in conn().execute(sql, tuple(args)).fetchall()]


def sim_bought_on(account_id: int, date: str) -> dict[str, int]:
    """某日买入的股数（按代码聚合）。T+1 可卖量 = 现持仓 − 当日买入。

    单独查一次而不是拿 sim_fill_list 过滤：盘中每轮都要算，limit 截断
    会让「当天买了很多笔」时少减一部分，可卖量虚高 → 卖出超过底仓。
    """
    sql = ("SELECT code, SUM(qty) FROM sim_fill WHERE account_id=? AND date=? "
           "AND side='buy' GROUP BY code")
    return {str(c).zfill(6): int(q or 0)
            for c, q in conn().execute(sql, (int(account_id), str(date)[:10])).fetchall()}


def sim_positions(account_id: int, until: str = "") -> list[dict]:
    """从成交明细聚合持仓（加权平均成本，费用计入成本）。

    刻意不建持仓表：物化持仓与成交是两份事实，任何一次撮合失败或手工修数
    都会让它们不一致，而「持仓和成交对不上」这种 bug 极难发现。
    按 id 顺序重放成交，永远只有一份真相。

    until 非空时只重放该日（含）之前的成交。补算历史净值必须传它：
    否则拿今天的持仓去估上周的净值，那条曲线会「提前」反映后面才发生的调仓。
    """
    sql = ("SELECT code, side, qty, price, fee FROM sim_fill WHERE account_id=?")
    args: list = [int(account_id)]
    if until:
        sql += " AND date<=?"
        args.append(str(until)[:10])
    sql += " ORDER BY id"
    rows = conn().execute(sql, tuple(args)).fetchall()
    pos: dict[str, dict] = {}
    for code, side, qty, price, fee in rows:
        q = int(qty or 0)
        if q <= 0:
            continue
        p = pos.setdefault(code, {"code": code, "qty": 0, "cost": 0.0,
                                  "realized": 0.0, "fees": 0.0, "bought": 0,
                                  "sold": 0})
        p["fees"] += float(fee or 0)
        px = float(price or 0)
        if side == "buy":
            old = p["qty"] * p["cost"]
            p["qty"] += q
            p["bought"] += q
            p["cost"] = (old + q * px + float(fee or 0)) / p["qty"] if p["qty"] else 0.0
        else:
            sq = min(q, p["qty"])
            if sq > 0:
                p["realized"] += sq * (px - p["cost"]) - float(fee or 0)
                p["qty"] -= sq
                p["sold"] += sq
                if p["qty"] == 0:
                    p["cost"] = 0.0
    return [v for v in pos.values() if v["qty"] > 0]


def sim_nav_put(rec: dict) -> None:
    """按 (account_id, date) upsert：同一天重跑撮合只更新，不叠加。"""
    conn().execute(
        "INSERT INTO sim_nav(account_id,date,total,cash,mv,nav,bench_nav,pnl,pnl_pct,"
        "positions,at) VALUES(?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(account_id,date) DO UPDATE SET total=excluded.total,cash=excluded.cash,"
        "mv=excluded.mv,nav=excluded.nav,bench_nav=excluded.bench_nav,pnl=excluded.pnl,"
        "pnl_pct=excluded.pnl_pct,positions=excluded.positions,at=excluded.at",
        (int(rec.get("account_id") or 0), str(rec.get("date") or ""),
         float(rec.get("total") or 0), float(rec.get("cash") or 0),
         float(rec.get("mv") or 0), float(rec.get("nav") or 0),
         float(rec.get("bench_nav") or 0), float(rec.get("pnl") or 0),
         float(rec.get("pnl_pct") or 0), int(rec.get("positions") or 0),
         str(rec.get("at") or dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))))
    conn().commit()


def sim_nav_list(account_id: int, limit: int = 500) -> list[dict]:
    keys = ("date", "total", "cash", "mv", "nav", "bench_nav", "pnl", "pnl_pct",
            "positions")
    rows = conn().execute(
        "SELECT date,total,cash,mv,nav,bench_nav,pnl,pnl_pct,positions FROM sim_nav "
        "WHERE account_id=? ORDER BY date DESC LIMIT ?",
        (int(account_id), int(limit))).fetchall()
    out = [dict(zip(keys, r)) for r in rows]
    out.reverse()
    return out


def sim_nav_last(account_id: int) -> dict:
    r = conn().execute(
        "SELECT date,total,cash,mv,nav,bench_nav,pnl,pnl_pct,positions FROM sim_nav "
        "WHERE account_id=? ORDER BY date DESC LIMIT 1", (int(account_id),)).fetchone()
    if not r:
        return {}
    keys = ("date", "total", "cash", "mv", "nav", "bench_nav", "pnl", "pnl_pct", "positions")
    return dict(zip(keys, r))


def sim_decision_put(rec: dict) -> int:
    """决策审计只保留最近 2000 条/账户 —— 它是过程记录，不是长期资产。"""
    c = conn()
    aid = int(rec.get("account_id") or 0)
    cur = c.execute(
        "INSERT INTO sim_decision(account_id,as_of,at,kind,payload) VALUES(?,?,?,?,?)",
        (aid, str(rec.get("as_of") or ""),
         str(rec.get("at") or dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
         str(rec.get("kind") or "plan"),
         json.dumps(rec.get("payload") or {}, ensure_ascii=False, default=_jsonable)))
    c.execute("DELETE FROM sim_decision WHERE account_id=? AND id NOT IN "
              "(SELECT id FROM sim_decision WHERE account_id=? ORDER BY id DESC LIMIT 2000)",
              (aid, aid))
    c.commit()
    return int(cur.lastrowid or 0)


def sim_decision_list(account_id: int, limit: int = 60, kind: str = "") -> list[dict]:
    sql = "SELECT id,as_of,at,kind,payload FROM sim_decision WHERE account_id=?"
    args: list = [int(account_id)]
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(int(limit))
    out = []
    for i, as_of, at, k, payload in conn().execute(sql, tuple(args)).fetchall():
        try:
            body = json.loads(payload or "{}")
        except Exception:
            body = {}
        out.append({"id": i, "as_of": as_of, "at": at, "kind": k, "payload": body})
    return out


# --------------------------------------------------------------------------
# 做T配对（sim_t0）
# --------------------------------------------------------------------------

_T0_COLS = ("id", "account_id", "date", "code", "name", "qty", "sell_px", "sell_at",
            "sell_fill", "buy_px", "buy_at", "buy_fill", "pnl", "status",
            "reason", "note")


def sim_t0_put(rec: dict) -> int:
    c = conn()
    cur = c.execute(
        "INSERT INTO sim_t0(account_id,date,code,name,qty,sell_px,sell_at,sell_fill,"
        "buy_px,buy_at,buy_fill,pnl,status,reason,note) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (int(rec.get("account_id") or 0), str(rec.get("date") or "")[:10],
         str(rec.get("code") or "").zfill(6), str(rec.get("name") or ""),
         int(rec.get("qty") or 0), float(rec.get("sell_px") or 0),
         str(rec.get("sell_at") or ""), int(rec.get("sell_fill") or 0),
         float(rec.get("buy_px") or 0), str(rec.get("buy_at") or ""),
         int(rec.get("buy_fill") or 0), float(rec.get("pnl") or 0),
         str(rec.get("status") or "open"), str(rec.get("reason") or "")[:200],
         str(rec.get("note") or "")[:200]))
    c.commit()
    return int(cur.lastrowid or 0)


def sim_t0_update(tid: int, patch: dict) -> int:
    cols = [k for k in patch if k in _T0_COLS and k not in ("id", "account_id")]
    if not cols:
        return 0
    sql = "UPDATE sim_t0 SET " + ",".join("%s=?" % k for k in cols) + " WHERE id=?"
    c = conn()
    n = c.execute(sql, tuple(patch[k] for k in cols) + (int(tid),)).rowcount
    c.commit()
    return int(n or 0)


def sim_t0_get(tid: int) -> dict:
    r = conn().execute("SELECT " + ",".join(_T0_COLS) + " FROM sim_t0 WHERE id=?",
                       (int(tid),)).fetchone()
    return dict(zip(_T0_COLS, r)) if r else {}


def sim_t0_list(account_id: int = 0, date: str = "", status: str = "",
                limit: int = 200) -> list[dict]:
    sql = "SELECT " + ",".join(_T0_COLS) + " FROM sim_t0 WHERE 1=1"
    args: list = []
    if account_id:
        sql += " AND account_id=?"
        args.append(int(account_id))
    if date:
        sql += " AND date=?"
        args.append(str(date)[:10])
    if status:
        sql += " AND status=?"
        args.append(status)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(int(limit))
    return [dict(zip(_T0_COLS, r)) for r in conn().execute(sql, tuple(args)).fetchall()]


def sim_t0_summary(account_id: int, date: str = "") -> dict:
    """当日做T汇总：配对数 / 已买回 / 没买回 / 净盈亏（含费用）。"""
    date = str(date or "")[:10]
    rows = sim_t0_list(account_id, date=date, limit=200) if date else \
        sim_t0_list(account_id, limit=200)
    closed = [r for r in rows if r["status"] in ("closed", "forced")]
    return {"count": len(rows), "closed": len(closed),
            "open": sum(1 for r in rows if r["status"] == "open"),
            "unpaired": sum(1 for r in rows if r["status"] == "unpaired"),
            "pnl": round(sum(float(r.get("pnl") or 0) for r in closed), 2),
            "items": rows}


# --------------------------------------------------------------------------
# 持仓期最高价（sim_peak）
# --------------------------------------------------------------------------

_PEAK_COLS = ("account_id", "code", "peak", "date", "at")


def sim_peak_put(rec: dict) -> int:
    """写一只票的持仓期最高价（UPSERT，只保留更高的那个）。"""
    aid, code = int(rec.get("account_id") or 0), str(rec.get("code") or "").zfill(6)
    peak = float(rec.get("peak") or 0)
    c = conn()
    old = c.execute("SELECT peak FROM sim_peak WHERE account_id=? AND code=?",
                    (aid, code)).fetchone()
    if old and float(old[0] or 0) >= peak:
        return 0
    c.execute("INSERT OR REPLACE INTO sim_peak(account_id,code,peak,date,at) "
              "VALUES(?,?,?,?,?)",
              (aid, code, peak, str(rec.get("date") or "")[:10],
               str(rec.get("at") or dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))))
    c.commit()
    return 1


def sim_peak_get(account_id: int, code: str) -> dict:
    r = conn().execute("SELECT " + ",".join(_PEAK_COLS) + " FROM sim_peak "
                       "WHERE account_id=? AND code=?",
                       (int(account_id), str(code or "").zfill(6))).fetchone()
    return dict(zip(_PEAK_COLS, r)) if r else {}


def sim_peak_list(account_id: int) -> list[dict]:
    sql = "SELECT " + ",".join(_PEAK_COLS) + " FROM sim_peak WHERE account_id=?"
    return [dict(zip(_PEAK_COLS, r)) for r in
            conn().execute(sql, (int(account_id),)).fetchall()]


def sim_peak_del(account_id: int, code: str = "") -> int:
    """清仓后删掉：同一只票重新建仓时，峰值必须从新的成本价重新起算。"""
    c = conn()
    if code:
        n = c.execute("DELETE FROM sim_peak WHERE account_id=? AND code=?",
                      (int(account_id), str(code).zfill(6))).rowcount
    else:
        n = c.execute("DELETE FROM sim_peak WHERE account_id=?",
                      (int(account_id),)).rowcount
    c.commit()
    return int(n or 0)
