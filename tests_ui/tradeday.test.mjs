/**
 * 「新」按交易日算，不按自然日 / 24 小时。
 *
 * 核心回归：周五收盘的候选榜，周六 / 周日 / 长假里都不该亮「重新选股」彩虹提醒；
 * 只有「应到交易日往前走了一格、榜单还停在旧数据日」才提醒。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { readSrc, makePage, close } from "./helpers.mjs";

const JS = readSrc("web/app.js");

function page() {
  return makePage({
    api: (url) => {
      if (url.includes("/api/screen/freshness")) {
        return { ok: true, snapshot: {}, dataset: { label_mode: "rank" }, model: {},
          actions: [], run: { running: false, steps: [] } };
      }
      if (url.includes("/api/screen/status")) {
        return { ok: true, data: { snapshot: { loaded: true, rows: 0 },
          dataset: { loaded: true, rows: 0 }, cached_total: 0, universe_total: 0, modules: [] },
          model: { trained: false, meta: {} }, llm: { enabled: false }, planned: [] };
      }
      // init 会跑 renderPool / 侧栏待办，缺兜底会用 undefined.map 崩掉
      return { ok: true, items: [], rows: [], count: 0 };
    },
  });
}

function setPipe(w, obj) {
  w.eval("PIPE.data = " + JSON.stringify(obj) + ";");
}

test("源码守卫：选股过期判据里不再有自然日 / 24 小时", () => {
  assert.doesNotMatch(JS, /24\s*\*\s*3600\s*\*\s*1000/, "不再用挂钟 24 小时判过期");
  assert.doesNotMatch(JS, /scrLastRunDay\(\)\s*===\s*todayStr\(\)/,
    "不再用「自然日的今天」判断选过没选过");
  assert.match(JS, /function expectedDay\(\)/, "统一从后端应到交易日取基准");
  assert.match(JS, /return day < exp;/, "过期 = 榜单数据日落后于应到交易日");
  assert.match(JS, /batches && r\.batches\[0\] && r\.batches\[0\]\.as_of/,
    "选股历史用批次数据日，不用 recorded_at 的自然日");
});

test("周末 / 长假：应到交易日没往前走，榜单不该被判过期", () => {
  const ctx = page();
  try {
    setPipe(ctx.window, { expected: "2026-12-04", as_of: "2026-12-04", quote_lag: 0 });
    assert.equal(ctx.window.scrIsStale({ as_of: "2026-12-04" }), false,
      "周五收盘的榜单，周末依旧是最新（旧逻辑按 24 小时会误报）");
    assert.equal(ctx.window.scrIsStale({ as_of: "2026-12-04", is_historical: false }), false);
  } finally {
    close(ctx);
  }
});

test("新交易日到了：榜单还停在旧数据日就要提醒", () => {
  const ctx = page();
  try {
    setPipe(ctx.window, { expected: "2026-12-07", as_of: "2026-12-07", quote_lag: 0 });
    assert.equal(ctx.window.scrIsStale({ as_of: "2026-12-04" }), true,
      "周一应到日到了，榜单还是上周五的");
    assert.equal(ctx.window.scrIsStale({ as_of: "2026-12-07" }), false,
      "榜单已重算到周一：不提醒");
  } finally {
    close(ctx);
  }
});

test("本交易日已留档就不再闪；行情落后时仍必须一直闪", () => {
  const ctx = page();
  try {
    const w = ctx.window;
    setPipe(w, { expected: "2026-12-07", as_of: "2026-12-07", quote_lag: 0 });
    w.scrMarkRun("2026-12-07");
    assert.equal(w.scrIsStale({ as_of: "2026-12-04" }), false,
      "用户在本交易日已经选过 / 留过档");
    setPipe(w, { expected: "2026-12-07", as_of: "2026-12-04", quote_lag: 1 });
    assert.equal(w.scrIsStale({ as_of: "2026-12-04" }), true,
      "行情落后：同一批旧数据选了也白选，提醒不能被压掉");
  } finally {
    close(ctx);
  }
});

test("日历不可用时不按自然日误报；expected 为空回退数据日", () => {
  const ctx = page();
  try {
    const w = ctx.window;
    setPipe(w, { expected: "", as_of: "", quote_lag: 0 });
    assert.equal(w.expectedDay(), "", "取不到应到交易日就是空");
    assert.equal(w.scrIsStale({ as_of: "2026-11-01" }), false,
      "没有判断依据宁可不提醒，也不拿自然日误报");
    setPipe(w, { expected: "", as_of: "2026-12-04", quote_lag: 0 });
    assert.equal(w.expectedDay(), "2026-12-04", "回退到缓存数据日");
    assert.equal(w.scrIsStale({ as_of: "2026-12-04" }), false);
  } finally {
    close(ctx);
  }
});

test("留档记的是交易日，不是点按钮那天的自然日", () => {
  const ctx = page();
  try {
    const w = ctx.window;
    setPipe(w, { expected: "2026-12-04", as_of: "2026-12-04", quote_lag: 0 });
    w.scrMarkRun("2026-12-04");
    assert.equal(w.localStorage.getItem("quantdesk_scr_last_run"), "2026-12-04",
      "写入传入的交易日，不被 todayStr() 覆盖");
    assert.equal(w.scrLastRunDay(), "2026-12-04");
  } finally {
    close(ctx);
  }
});

test("彩虹提示文案改成交易日口径", () => {
  const ctx = page();
  try {
    const d = ctx.doc;
    ctx.window.scrMarkStale(true);
    const btn = d.querySelector("#btnScrRun");
    assert.equal(btn.classList.contains("stale"), true);
    assert.match(btn.dataset.tip, /交易日/);
    assert.doesNotMatch(btn.dataset.tip, /24 小时|今天/);
    ctx.window.scrMarkStale(false);
    assert.equal(btn.dataset.tip, "", "收灯时清空提示");
  } finally {
    close(ctx);
  }
});

test("待办与数据链的文案不再用「今日」冒充交易日", () => {
  assert.doesNotMatch(JS, /"今日未入库"/, "数据链标签改口径");
  assert.doesNotMatch(JS, /今天的数据都已更新/, "待办空态改口径");
  assert.match(JS, /本交易日的数据都已更新/);
  assert.match(JS, /行业分类已超过 21 个交易日未更新/);
});
