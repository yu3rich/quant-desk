# -*- coding: utf-8 -*-
"""newsfeed.py — 当日资讯（行情走势页用）

两类，性质不同，接口也分开：
  市场快讯  东财 7×24，不跟随代码，永远全市场视角
  个股资讯  东财搜索，按股票名称查，跟随当前代码

**只做展示，不打情绪分、不进选股打分链路。**

理由不是懒，是实证不成立：
  - 方正金工 2025-03：「热点漂移」周度 IC 3.7%、多空年化 27.3%，但 2024-09 反弹后
    阶段性失效，沪深300 里几乎无效
  - 华泰金工：舆情因子沪深300 内最好、全 A 最差；沪深300 多头不稳，2018 持续回撤
  - 瑞银 × 通联：空头端收益高于多头端，与资金流结合才把多空年化从 18.5% 提到 25%

给它打「利好 / 利空」标签，用户就会当信号用 —— 而它恰恰是最不该被当信号用的东西。
日后真要做因子，路径是：先落库攒样本 → 接 factors.py 的 IC 体检 → IC 时序稳定了再谈进模型。

数据源实测（2026-12-04）：
  东财快讯 newsapi.eastmoney.com/kuaixun/v1/getlist_102_ajaxResult_50_1_.html
      一次 50 条，字段 title / digest / showtime / url_w / newsid
  东财个股新闻 search-api-web.eastmoney.com/search/jsonp
      按名称查，hitsTotal 4000+，返回 cmsArticleWebOld
  财联社 nodeapi/updateTelegraphList —— HTTP 404，已不可用
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.parse

import requests

HDR = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"),
    "Referer": "https://kuaixun.eastmoney.com/",
}
KUAIXUN = "https://newsapi.eastmoney.com/kuaixun/v1/getlist_102_ajaxResult_50_1_.html"
SEARCH = "https://search-api-web.eastmoney.com/search/jsonp"

_CACHE: dict = {"kuaixun": (0.0, None), "stock": {}}
_TTL = 120
_STOCK_TTL = 300
_LOCK = threading.Lock()

# 快讯里大量「欧股开盘」「某公司公告」这类与 A 股无关的条目。不按关键词硬过滤 ——
# 那会漏掉真正的宏观信号；只在展示时按时间排序，让用户自己判断。
MAX_KUAIXUN = 40
MAX_STOCK = 8


def _clean(s) -> str:
    """去掉 HTML 标签与多余空白。东财的 digest 偶尔带 <b> 高亮。"""
    t = str(s or "")
    t = re.sub(r"<[^>]+>", "", t)
    t = t.replace("&nbsp;", " ").replace("&amp;", "&").replace("&quot;", '"')
    return re.sub(r"\s+", " ", t).strip()


def _kuaixun() -> list[dict]:
    """7×24 快讯。失败返回空列表（调用方回退缓存）。"""
    try:
        r = requests.get(KUAIXUN, headers=HDR, timeout=12)
        r.raise_for_status()
        txt = r.text
    except Exception:
        return []
    i, j = txt.find("{"), txt.rfind("}")
    if i < 0 or j <= i:
        return []
    try:
        obj = json.loads(txt[i:j + 1])
    except Exception:
        return []
    rows = obj.get("LivesList") or []
    out = []
    for x in rows:
        nid = str(x.get("newsid") or x.get("id") or "")
        title = _clean(x.get("title"))
        if not nid or not title:
            continue
        out.append({
            "id": nid,
            "kind": "kuaixun",
            "code": "",
            "title": title,
            "digest": _clean(x.get("digest"))[:220],
            "url": str(x.get("url_w") or x.get("url_m") or ""),
            "at": str(x.get("showtime") or ""),
        })
    out.sort(key=lambda x: x["at"], reverse=True)
    return out[:MAX_KUAIXUN]


def _stock_news(name: str, code: str = "") -> list[dict]:
    """个股资讯：按名称查（东财按代码查不到，必须用名称）。"""
    name = (name or "").strip()
    if not name:
        return []
    param = {
        "uid": "", "keyword": name,
        "type": ["cmsArticleWebOld"],
        "client": "web", "clientType": "web", "clientVersion": "curr",
        "param": {"cmsArticleWebOld": {
            "searchScope": "default", "sort": "time",
            # 多取一些再按相关性过滤：搜索按时间排，前 8 条里常有一半是
            # 全市场评论稿，只取 8 条过滤完可能一条不剩。
            "pageIndex": 1, "pageSize": 30,
            "preTag": "", "postTag": "",
        }},
    }
    url = (SEARCH + "?cb=x&param="
           + urllib.parse.quote(json.dumps(param, ensure_ascii=False)))
    try:
        r = requests.get(url, headers={**HDR, "Referer": "https://so.eastmoney.com/"},
                         timeout=12)
        r.raise_for_status()
        txt = r.text.strip()
    except Exception:
        return []
    i, j = txt.find("("), txt.rfind(")")
    if i < 0 or j <= i:
        return []
    try:
        obj = json.loads(txt[i + 1:j])
    except Exception:
        return []
    rows = ((obj.get("result") or {}).get("cmsArticleWebOld")) or []
    out = []
    for x in rows:
        title = _clean(x.get("title"))
        if not title:
            continue
        body = _clean(x.get("content"))
        # 东财的搜索结果按时间排，会把「A股冲高回落」这类全市场稿子也带进来 ——
        # 搜「贵州茅台」返回一堆大盘评论，对看这只票的人没有价值。
        # 只留正文或标题真的提到它的，标题命中排前面。
        in_title = name in title
        if not in_title and name not in body:
            continue
        out.append({
            "id": str(x.get("code") or title[:40]),
            "kind": "stock",
            "code": str(code or ""),
            "title": title,
            "digest": body[:220],
            "url": str(x.get("url") or ""),
            "at": str(x.get("date") or ""),
            "media": _clean(x.get("mediaName")),
            "_hit": 1 if in_title else 0,
        })
    out.sort(key=lambda r: (r["_hit"], r["at"]), reverse=True)
    for r in out:
        r.pop("_hit", None)
    return out[:MAX_STOCK]


def market(force: bool = False) -> dict:
    """市场快讯。"""
    now = time.time()
    with _LOCK:
        at, hit = _CACHE["kuaixun"]
        if not force and hit and now - at < _TTL:
            return hit
    rows = _kuaixun()
    if not rows:
        with _LOCK:
            _, hit = _CACHE["kuaixun"]
        if hit:
            return hit
        return {"ok": False, "error": "快讯读取失败（东财接口无返回）", "list": []}
    out = {"ok": True, "at": time.strftime("%Y-%m-%d %H:%M"), "list": rows}
    with _LOCK:
        _CACHE["kuaixun"] = (now, out)
    return out


def stock(name: str, code: str = "", force: bool = False) -> dict:
    """个股资讯。按名称 + 代码做缓存键 —— 同名股票极少，但代码一起存更稳。"""
    key = (code or "") + "|" + (name or "")
    now = time.time()
    with _LOCK:
        hit = _CACHE["stock"].get(key)
        if not force and hit and now - hit[0] < _STOCK_TTL:
            return hit[1]
    rows = _stock_news(name, code)
    out = {
        "ok": bool(rows),
        "at": time.strftime("%Y-%m-%d %H:%M"),
        "name": name,
        "list": rows,
    }
    if not rows:
        out["error"] = "没有查到这只票的相关资讯"
    with _LOCK:
        # 只留最近 40 个查询，避免用户一直换代码把内存撑大
        if len(_CACHE["stock"]) > 40:
            oldest = min(_CACHE["stock"], key=lambda k: _CACHE["stock"][k][0])
            _CACHE["stock"].pop(oldest, None)
        _CACHE["stock"][key] = (now, out)
    return out
