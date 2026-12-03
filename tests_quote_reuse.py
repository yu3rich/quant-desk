# -*- coding: utf-8 -*-
"""回归：实时快照与全市场估值共用同一次腾讯批量抓取。

背景：管线里「实时快照」（spot.refresh）与「全市场估值」（valsrc._src_tx）打的是
同一个接口 qt.gtimg.cn/q=，都是每批 60 只、都是全市场。同一份响应里既有行情
（现价/涨跌/开高低/成交额/换手）也有估值（PE-TTM/PB/总市值/流通市值/量比），
各抓一遍等于把近百个请求打两遍、多占一份限流额度。

口径：估值优先复用 spot 刚抓到的那份原始字段（240 秒内），只补缓存里没有的代码；
缓存过期或没抓过时，行为与从前完全一致（自己抓）。
"""
import time

import store
import valsrc
import spot

FAILED = []


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILED.append(msg)


def fake_fields(code: str, price: str = "10.5") -> list:
    """腾讯一行 50 个字段的最小样本（只填本用例要断言的几个下标）。"""
    f = [""] * 50
    f[0] = "1"
    f[1] = "测试股"
    f[2] = code
    f[3] = price
    f[30] = "20261203150000"
    f[38] = "1.2"        # 换手
    f[39] = "12.3"       # PE-TTM
    f[44] = "10.0"       # 流通市值（亿）
    f[45] = "100.0"      # 总市值（亿）
    f[46] = "1.5"        # PB
    f[49] = "0.9"        # 量比
    return f


class Resp:
    def __init__(self, text):
        self.text = text
        self.encoding = "gbk"


class Guard:
    """把 requests.get 换成计数器：serve 为空时谁联网就炸，给了数据则当假接口。"""

    def __init__(self, serve=None):
        self.calls = []
        self.serve = serve or {}

    def __call__(self, url, **kw):
        self.calls.append(url)
        if not self.serve:
            raise AssertionError("不该联网：%s" % url[:80])
        keys = url.split("q=")[-1].split(",")
        body = "".join('v_%s="%s";' % (k, "~".join(self.serve[k[2:]]))
                       for k in keys if k[2:] in self.serve)
        return Resp(body)


def run_case(codes, raw, at=None, serve=None):
    saved_codes = store.cached_codes
    saved_get = valsrc.requests.get
    saved_raw = dict(spot._RAW)
    guard = Guard(serve)
    try:
        store.cached_codes = lambda: list(codes)
        valsrc.requests.get = guard
        spot._RAW["by"] = dict(raw)
        spot._RAW["at"] = time.time() if at is None else at
        r = valsrc._src_tx("20261203")
    finally:
        store.cached_codes = saved_codes
        valsrc.requests.get = saved_get
        spot._RAW.clear()
        spot._RAW.update(saved_raw)
    return r, guard.calls


def test_reuse_all():
    print("\n[快照刚抓过：估值 0 请求]")
    codes = ["600000", "000001", "300750"]
    raw = {c: fake_fields(c) for c in codes}
    r, calls = run_case(codes, raw)
    check(r.get("ok") is True, "应返回 ok")
    check(len(r.get("rows") or []) == 3, "三只都应出估值行（实际 %d）" % len(r.get("rows") or []))
    check(not calls, "不应再打 qt.gtimg.cn（实际 %d 次）" % len(calls))
    check("复用" in (r.get("note") or ""), "note 要说明是复用：%s" % r.get("note"))
    row = next((x for x in r["rows"] if x["ts_code"].startswith("600000")), None)
    if row:
        check(row.get("pe_ttm") == 12.3 and row.get("pb") == 1.5, "PE/PB 应解析正确")
        check(row.get("total_mv") == 1000000, "总市值 100 亿应转成 1000000 万元")
        check(row.get("trade_date") == "20261203", "交易日应取字段 30 的前 8 位")


def test_partial_reuse():
    print("\n[缓存只覆盖一部分：只补缺的那几只]")
    codes = ["600000", "000001", "300750"]
    raw = {c: fake_fields(c) for c in codes[:2]}      # 缺 300750
    r, calls = run_case(codes, raw, serve={"300750": fake_fields("300750")})
    check(len(r.get("rows") or []) == 3, "复用的两只 + 补抓的一只都要在（实际 %d）"
          % len(r.get("rows") or []))
    check(len(calls) == 1, "只应补抓 1 批（实际 %d 次）" % len(calls))
    if calls:
        check("300750" in calls[0], "补抓的批次里应只有缺的那只：%s" % calls[0][-24:])


def test_cache_expiry():
    print("\n[原始字段的 240 秒有效期]")
    saved = dict(spot._RAW)
    try:
        spot._RAW["by"] = {"600000": fake_fields("600000")}
        spot._RAW["at"] = time.time() - 600
        check(spot.recent_raw(240) == {}, "超过 240 秒不再复用（估值会自己抓）")
        spot._RAW["at"] = time.time()
        check(len(spot.recent_raw(240)) == 1, "新鲜时应能取到")
        spot._RAW["by"] = {}
        check(spot.recent_raw(240) == {}, "没抓过时返回空")
    finally:
        spot._RAW.clear()
        spot._RAW.update(saved)


def main():
    test_reuse_all()
    test_partial_reuse()
    test_cache_expiry()
    print("\n%d 失败" % len(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
