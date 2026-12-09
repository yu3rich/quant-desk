# -*- coding: utf-8 -*-
"""全量跑一遍 Python 回归测试，任一失败即非零退出。

为什么需要它
------------
27 个 `tests_*.py` 各自都有正确的退出码（`SystemExit` / `sys.exit(main())` /
`unittest.main()` / 未捕获的 AssertionError），但**没有一条命令把它们串起来**。
结果是「我跑了相关的那两个」变成常态，改了共享层（store / bench / listing）之后
漏跑的那几个没人知道 —— 而它们恰恰是「看着正常但算错了」的那一类。

用法
----
    python run_tests.py              # 全跑
    python run_tests.py --offline    # 跳过需要联网的用例
    python run_tests.py walk_forward bench   # 只跑匹配名字的（子串匹配）
    python run_tests.py -v           # 打印每个文件的输出

退出码：全部通过 0，任一失败 1，找不到用例 2。
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# 会真的打外部接口：断网/被限流时会失败，但那不是代码错。
# 默认仍跑（它们是数据源的契约测试，长期不跑等于没写），--offline 时跳过。
NETWORK = {"tests_quote_reuse.py", "tests_valsrc_sources.py"}


def discover() -> list[Path]:
    return sorted(ROOT.glob("tests_*.py"))


def main() -> int:
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("patterns", nargs="*", help="只跑文件名包含这些子串的用例")
    ap.add_argument("--offline", action="store_true", help="跳过需要联网的用例")
    ap.add_argument("-v", "--verbose", action="store_true", help="打印每个用例的输出")
    a = ap.parse_args()

    files = discover()
    if a.patterns:
        files = [f for f in files
                 if any(p in f.name for p in a.patterns)]
    if a.offline:
        files = [f for f in files if f.name not in NETWORK]
    if not files:
        print("没有匹配的测试文件")
        return 2

    py = sys.executable
    rows: list[tuple[str, bool, float, str]] = []
    print("跑 %d 个测试文件（%s）\n" % (len(files), py))
    for f in files:
        t0 = time.time()
        try:
            r = subprocess.run([py, str(f)], cwd=str(ROOT),
                               capture_output=True, text=True, timeout=600,
                               encoding="utf-8", errors="replace")
            ok, out = r.returncode == 0, (r.stdout or "") + (r.stderr or "")
        except subprocess.TimeoutExpired:
            ok, out = False, "超时（600s）"
        dt = time.time() - t0
        rows.append((f.name, ok, dt, out))
        print("  %s  %-32s %5.1fs" % ("OK  " if ok else "FAIL", f.name, dt))
        if not ok or a.verbose:
            tail = [ln for ln in out.strip().splitlines() if ln.strip()][-18:]
            for ln in tail:
                print("        " + ln)
            if not ok and not tail:
                print("        （没有任何输出，但退出码非零）")

    bad = [r for r in rows if not r[1]]
    total = sum(r[2] for r in rows)
    print("\n%s  %d/%d 通过，共 %.1fs" %
          ("全部通过" if not bad else "有失败", len(rows) - len(bad), len(rows), total))
    if bad:
        print("失败：" + "、".join(r[0] for r in bad))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
