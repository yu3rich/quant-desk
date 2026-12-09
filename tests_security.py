# -*- coding: utf-8 -*-
"""P0-3 安全三件：--lan 强制口令、局域网只读、禁运行时 pip install。

为什么值得单独锁一份：这三条全是「默认就危险、而且看不出来」的类型。
`--lan` 原本只是一行 `bind_host("--lan" in sys.argv)`，放开之后没有登录、
没有鉴权，同网段任何人打开浏览器就能看账本、改券商账号、改选股参数 ——
界面上完全正常，不会报任何错。所以这里测的不是「功能能用」，而是
「没口令时它必须起不来 / 必须 401」。

口径：
  · 无口令启动 → 失败（lan_boot_check 返回非空）
  · 有口令但请求没带 → 401
  · 有口令且带了 → 只读放行，写接口 403
  · 运行时 pip install → 默认 403，并给出可照抄的手动命令
"""
import io
import os

import app as A

FAILED = []


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


def _lan(on, token="test-token-123"):
    """临时打开/关闭局域网模式，返回一个还原函数。"""
    saved = dict(A.LAN)
    A.LAN["on"], A.LAN["token"] = on, token
    return lambda: A.LAN.update(saved)


def test_parse_argv():
    print("\n[参数解析：三种写法都要认]")
    check(A.parse_argv([]) == {"lan": False, "token": "", "allow_install": False},
          "不带参数时三个开关都是关的")
    a = A.parse_argv(["--lan", "--token", "abcdefgh"])
    check(a["lan"] and a["token"] == "abcdefgh", "--token 空格写法")
    a = A.parse_argv(["--lan", "--token=abcdefgh"])
    check(a["token"] == "abcdefgh", "--token= 等号写法")
    a = A.parse_argv(["--allow-install"])
    check(a["allow_install"] is True and a["lan"] is False,
          "--allow-install 单独生效，不该顺手把 --lan 打开")
    os.environ["QUANTDESK_TOKEN"] = "from-env-1234"
    try:
        check(A.parse_argv(["--lan"])["token"] == "from-env-1234",
              "环境变量 QUANTDESK_TOKEN 兜底（命令行优先于它）")
        check(A.parse_argv(["--lan", "--token", "cli-1234"])["token"] == "cli-1234",
              "命令行给了就用命令行的")
    finally:
        os.environ.pop("QUANTDESK_TOKEN", None)


def test_lan_boot_check():
    print("\n[--lan 没口令必须起不来]")
    check(A.lan_boot_check({"lan": False, "token": ""}) == "",
          "不开 --lan 时不校验，本机自用照旧")
    msg = A.lan_boot_check({"lan": True, "token": ""})
    check("必须同时给口令" in msg, "开了 --lan 却没口令 → 拒绝启动，实际：%r" % msg)
    msg = A.lan_boot_check({"lan": True, "token": "   "})
    check("必须同时给口令" in msg, "只有空白字符也算没口令")
    msg = A.lan_boot_check({"lan": True, "token": "abc"})
    check("至少 8 位" in msg, "口令太短 → 拒绝启动，实际：%r" % msg)
    check(A.lan_boot_check({"lan": True, "token": "abcdefgh"}) == "",
          "8 位口令通过")


def test_lan_auth():
    print("\n[局域网：没口令 401，有口令才放行]")
    restore = _lan(False)
    try:
        with A.app.test_client() as c:
            r = c.get("/")
            check(r.status_code == 200, "不开 --lan 时首页照旧 200，实际 %d" % r.status_code)
    finally:
        restore()

    restore = _lan(True, "test-token-123")
    try:
        with A.app.test_client() as c:
            r = c.get("/")
            check(r.status_code == 401,
                  "局域网模式下无口令访问首页必须 401，实际 %d" % r.status_code)
            body = r.get_json() or {}
            check(body.get("ok") is False and "口令" in str(body.get("error") or ""),
                  "401 要说明是缺口令，而不是干巴巴一个 401")

            r = c.get("/?token=wrong-token-x")
            check(r.status_code == 401, "口令错 → 401，实际 %d" % r.status_code)

            r = c.get("/?token=test-token-123")
            check(r.status_code == 200, "口令对 → 200，实际 %d" % r.status_code)
            check(any("qd_token" in h for h in r.headers.getlist("Set-Cookie")),
                  "用 ?token= 打开一次要种 cookie，否则页面里的 js/css 全 401")

            c.set_cookie("qd_token", "test-token-123")
            r = c.get("/api/status")
            check(r.status_code != 401, "带 cookie 后接口不再 401，实际 %d" % r.status_code)
    finally:
        restore()


def test_lan_readonly():
    print("\n[局域网：写接口一律 403，只放行查询类 POST]")
    restore = _lan(True, "test-token-123")
    try:
        with A.app.test_client() as c:
            c.set_cookie("qd_token", "test-token-123")
            for path in ("/api/sources", "/api/journal", "/api/acct/config",
                         "/api/emt/config", "/api/data/pack/import",
                         "/api/screen/run", "/api/watchlist"):
                r = c.post(path, json={})
                check(r.status_code == 403,
                      "%s 在局域网下必须 403，实际 %d" % (path, r.status_code))
            # 白名单里的只读查询：不该被守卫拦（可能因为参数不对报别的错，但不能是 403）
            for path in ("/api/factors", "/api/screen/picks"):
                r = c.post(path, json={})
                check(r.status_code != 403,
                      "%s 是只读查询，不该被 403 拦掉，实际 %d" % (path, r.status_code))
    finally:
        restore()


def test_no_runtime_pip():
    print("\n[运行时 pip install 默认关闭]")
    saved = dict(A.ALLOW)
    try:
        A.ALLOW["install"] = False
        with A.app.test_client() as c:
            r = c.post("/api/acct/deps/install", json={"deps": ["easytrader"]})
            body = r.get_json() or {}
            check(r.status_code == 403, "默认必须 403，实际 %d" % r.status_code)
            check("pip install" in str(body.get("error") or ""),
                  "拒绝时要给出可照抄的手动命令，实际：%r" % body.get("error"))
    finally:
        A.ALLOW.update(saved)

    src = io.open("app.py", encoding="utf-8").read()
    # app.py 自己不许拼 pip 命令：一旦这里出现，说明有第二条安装路径绕过了守卫
    check('"pip", "install"' not in src,
          "app.py 里不该有 pip 命令，安装只能走 acctsource 那一条")
    acct = io.open("acctsource.py", encoding="utf-8").read()
    check(acct.count('"pip", "install"') == 1,
          "pip install 只允许出现在 acctsource 的安装器里（实际 %d 处）"
          % acct.count('"pip", "install"'))
    # 唯一那处调用必须在 ALLOW 守卫之后 —— 否则「默认关闭」是假的
    i_allow = src.find('if not ALLOW["install"]:')
    i_call = src.find("acctsource.install_deps")
    check(0 <= i_allow < i_call,
          "install_deps 的调用点必须在 ALLOW 守卫之后（%d vs %d）" % (i_allow, i_call))


def test_config_not_tracked():
    print("\n[config.json 不进球 ]")
    gi = io.open(".gitignore", encoding="utf-8").read()
    check("\nconfig.json" in gi, ".gitignore 要忽略 config.json（运行时状态，用户会改）")
    check(os.path.exists("config.example.json"), "示例文件要留着，否则新人不知道有哪些键")


if __name__ == "__main__":
    test_parse_argv()
    test_lan_boot_check()
    test_lan_auth()
    test_lan_readonly()
    test_no_runtime_pip()
    test_config_not_tracked()
    if FAILED:
        print("\n失败 %d 项：%s" % (len(FAILED), "；".join(FAILED)))
        raise SystemExit(1)
    print("\n全部通过")
