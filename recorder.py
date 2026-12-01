# -*- coding: utf-8 -*-
"""实验记录（Gate A 的「可复现」底座）

为什么需要它
------------
页面上的数字（训练 RankIC、样本外净超额、参数曲面）此前只有一份产物文件，
回答不了三个最基本的问题：

  1. 这个数字是哪份数据跑出来的？—— 行情每天都在变，昨天的 9.8M 根和今天的不一样
  2. 是哪份代码跑出来的？—— 因子公式一改，旧结论就该作废，但没人知道它改过
  3. 是哪组参数跑出来的？—— 同一份数据，TopN=20 和 TopN=30 是两个策略

所以每次训练 / 回放 / 参数曲面都写一行 experiments：
  git_sha          当前代码版本（脏工作区也能看出是哪次提交之后改的）
  data_hash        数据指纹 = 数据日 + bar 行数 + 最后写入时间（三者任一变化即失效）
  feature_version  因子集版本（FEATURE_VERSION）
  params/metrics   完整参数与指标（JSON）
  artifacts        产物路径（model.json / dataset.csv）

失效判定（stale）只看 data_hash 与 feature_version：
代码变了不一定让结论失效（改 UI 不影响 IC），但数据或因子口径变了，旧数字一定不能再用。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import platform
import subprocess
from pathlib import Path

from paths import BASE

_GIT = {"sha": None, "at": 0.0}
_DATA = {"key": None, "hash": None}


# --------------------------------------------------------------------------
# 代码版本
# --------------------------------------------------------------------------

def _read_git_sha() -> str:
    """直接读 .git 文件，不调用 git 命令（子进程在 Windows 上偶尔卡住 2 秒）。"""
    g = BASE / ".git"
    try:
        head = (g / "HEAD").read_text(encoding="utf-8").strip()
        if head.startswith("ref:"):
            ref = head.split(":", 1)[1].strip()
            p = g / ref
            if p.exists():
                return p.read_text(encoding="utf-8").strip()[:40]
            # 已打包的仓库：refs 在 packed-refs 里
            pk = g / "packed-refs"
            if pk.exists():
                for line in pk.read_text(encoding="utf-8").splitlines():
                    parts = line.split()
                    if len(parts) == 2 and parts[1] == ref:
                        return parts[0][:40]
            return ""
        return head[:40]
    except Exception:
        return ""


def git_sha() -> str:
    """当前提交 sha（进程内缓存 60 秒，训练期间不会一直读盘）。"""
    import time
    now = time.time()
    if _GIT["sha"] is not None and now - _GIT["at"] < 60:
        return str(_GIT["sha"])
    sha = _read_git_sha()
    if not sha:
        try:
            sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(BASE),
                                 capture_output=True, text=True, timeout=3
                                 ).stdout.strip()[:40]
        except Exception:
            sha = ""
    _GIT.update(sha=sha, at=now)
    return sha


# --------------------------------------------------------------------------
# 数据指纹
# --------------------------------------------------------------------------

def data_hash(force: bool = False) -> str:
    """数据指纹：数据日 + bar 行数 + bar_meta 最后写入时间。

    COUNT(*) 在 980 万行的 WITHOUT ROWID 表上约 0.3~1 秒，所以按「数据日 + 最后写入
    时间」做进程内缓存 —— 这两者不变时行数不可能变（行情只增不改）。
    """
    import store
    c = store.conn()
    day = ""
    try:
        day = store.data_day()
    except Exception:
        pass
    upd = c.execute("SELECT MAX(updated) FROM bar_meta").fetchone()
    upd = str((upd or [""])[0] or "")
    key = (day, upd)
    if not force and _DATA["key"] == key and _DATA["hash"]:
        return str(_DATA["hash"])
    try:
        n = int(c.execute("SELECT COUNT(*) FROM bars").fetchone()[0])
    except Exception:
        n = 0
    raw = "%s|%s|%s" % (day, n, upd)
    h = hashlib.md5(raw.encode("utf-8")).hexdigest()[:12]
    _DATA.update(key=key, hash=h)
    return h


def data_detail() -> dict:
    """给页面看的可读版本：不返回 980 万行，只给三个能核对的口径。"""
    import store
    c = store.conn()
    try:
        day = store.data_day()
    except Exception:
        day = ""
    try:
        n = int(c.execute("SELECT COUNT(*) FROM bars").fetchone()[0])
    except Exception:
        n = 0
    try:
        upd = str(c.execute("SELECT MAX(updated) FROM bar_meta").fetchone()[0] or "")
    except Exception:
        upd = ""
    return {"data_day": day, "bars": n, "last_write": upd, "hash": data_hash()}


# --------------------------------------------------------------------------
# 写入 / 校验
# --------------------------------------------------------------------------

def snapshot() -> dict:
    """当前环境快照，写实验前调用一次。"""
    try:
        import screener
        fv = int(screener.FEATURE_VERSION)
    except Exception:
        fv = 0
    return {"git_sha": git_sha(), "data_hash": data_hash(),
            "feature_version": fv,
            "created": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "python": platform.python_version()}


def record(kind: str, params: dict | None = None, metrics: dict | None = None,
           artifacts: dict | None = None, note: str = "", exp_id: str = "") -> str:
    """写一条实验；任何异常都不向外抛 —— 记录失败不该让一次训练/回放白跑。"""
    import store
    try:
        snap = snapshot()
        return store.exp_put({**snap, "kind": kind, "id": exp_id,
                              "params": params or {}, "metrics": metrics or {},
                              "artifacts": artifacts or {}, "note": note})
    except Exception:
        return ""


def stale(exp: dict) -> dict:
    """判断一条历史实验是否已经失效，并给出原因。

    只认「数据变了」与「因子版本变了」：代码提交变化只是提示，不判失效，
    否则每改一行 CSS 都会让全部历史结论变红，等于没有信号。
    """
    if not exp:
        return {"stale": True, "reasons": ["记录不存在"]}
    reasons: list[str] = []
    cur_h, cur_fv = data_hash(), snapshot()["feature_version"]
    if exp.get("data_hash") and exp["data_hash"] != cur_h:
        reasons.append("行情数据已更新（%s → %s）" % (str(exp["data_hash"])[:8], cur_h[:8]))
    if exp.get("feature_version") and int(exp["feature_version"]) != cur_fv:
        reasons.append("因子版本变化（v%s → v%s）" % (exp["feature_version"], cur_fv))
    return {"stale": bool(reasons), "reasons": reasons,
            "same_code": (not exp.get("git_sha")) or exp["git_sha"] == git_sha()}


def dumps(o) -> str:
    return json.dumps(o, ensure_ascii=False, default=str)
