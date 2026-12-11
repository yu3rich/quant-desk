"""WAL 收缩：checkpoint(TRUNCATE) 要把已落库的旧帧真正从文件里切掉。

为什么值得单独钉一条：SQLite 的 `journal_mode=WAL` 只保证「写不阻塞读」，
默认的 `wal_autocheckpoint(1000 页)` 只在提交后把帧推进主库，**从不缩小文件**。
2026-12-11 实测 `data/quant.db-wal` 长到 32GB，而 `wal_checkpoint(PASSIVE)` 报
870/870 —— 有效帧只有 3.4MB，整块文件是空壳。这种「看着占满磁盘、删了也不丢数据」
的状态，界面上一点异常都没有，所以必须有测试钉住：切完文件归零、数据一行不少。

另一个坑：最后一个连接关闭时 SQLite 会自己 checkpoint 并**删掉** -wal 文件，
所以测量必须在连接还开着的时候做，否则 `stat()` 直接 FileNotFoundError。
"""
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

import store


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print("  OK  %s" % msg)


def main():
    root = Path(tempfile.mkdtemp(prefix="wal-"))
    dbp = root / "t.db"
    wal = dbp.with_name(dbp.name + "-wal")

    c = sqlite3.connect(str(dbp))
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE t(a INTEGER PRIMARY KEY, b TEXT)")
    c.executemany("INSERT INTO t(a,b) VALUES(?,?)",
                  [(i, "x" * 200) for i in range(3000)])
    c.commit()
    c.execute("PRAGMA wal_checkpoint(PASSIVE)")   # 推进主库，但文件不缩
    before = wal.stat().st_size
    check(before > 100 * 1024, "WAL 已有内容（%d 字节）" % before)

    old = store.DB_PATH
    store.DB_PATH = dbp
    try:
        r = store.checkpoint()
        check(r["ok"], "TRUNCATE 成功（busy=%s）" % r.get("busy"))
        check(wal.stat().st_size == 0, "文件切到 0（原 %d 字节）" % before)

        r2 = store.checkpoint()
        check(r2["ok"] and r2["before"] == 0, "再调一次直接短路，不报错")
    finally:
        store.DB_PATH = old

    n = c.execute("select count(*) from t").fetchone()[0]
    c.close()
    check(n == 3000, "截断后 3000 行仍在")

    shutil.rmtree(root, ignore_errors=True)
    print("\n全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
