/** 选股请求超时的处理：后端不会因为浏览器放弃等待就停下。
 *
 * 背景：/api/screen/run 里的空头辩护是同步 LLM 调用（4 只/批 + 裁决），
 * 慢的时候 2~5 分钟。前端默认 120 秒超时，一超时就报「选股失败」，
 * 可后端照样算完并写进 picks —— 于是出现「提示失败、候选榜却多了新股票、
 * 选股记录也多了一条」这种自相矛盾的状态。
 *
 * 这里锁两件事：
 *  1) 这个请求的超时必须放大（不是用默认 120 秒）；
 *  2) 真的超时了，要转成「等后台结果」，不能报失败。
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import { makePage, boot, readSrc, close } from "./helpers.mjs";

const CAND = {
  code: "600016", name: "民生银行", rank: 1, score: 0.0534, close: 104.94,
  close_real: 3.54, pct: 0.5682, pct_src: "bars", industry: "银行",
};

function apiFor(url, resume) {
  if (url.includes("/api/screen/resume")) return resume;
  if (url.includes("/api/screen/status")) {
    return {
      ok: true,
      data: { snapshot: { loaded: true, rows: 1500 }, dataset: { loaded: true, rows: 900 },
              cached_total: 5449, universe_total: 5580, modules: [] },
      model: { trained: true, engine: "lightgbm", meta: { metrics: {} } },
      llm: { enabled: false, configured: false }, planned: [],
    };
  }
  if (url.includes("/api/screen/llm")) return { ok: false, error: "测试不跑模型" };
  if (url.includes("/api/screen/freshness")) {
    return { ok: true, as_of: "2026-11-30", quote_cached: 5449, quote_lag: 0,
             snapshot: { count: 5449, as_of: "2026-11-30", lag: 0 },
             dataset: { rows: 900, date_max: "2026-11-30", label_mode: "rank", lag: 0 },
             model: { trained: true, age_days: 1, ic: 0.05 }, run: { running: false, steps: [] },
             actions: [] };
  }
  if (url.includes("/api/watchlist")) return { ok: true, items: [], count: 0 };
  if (url.includes("/api/bulk")) return { ok: true, running: false, cached_total: 5449 };
  if (url.includes("/api/chart")) return { ok: true, price: [1, 2], vol: [1, 2], pct: 0, times: [] };
  // 其它接口给最小可渲染的空结构：init 会顺带拉股票池/状态/复盘，
  // 返回 {} 会让 renderPool 之类直接抛错，把真正要测的逻辑掩盖掉。
  return { ok: true, items: [], rows: [], count: 0, total: 0, batches: [] };
}

const RESUME = {
  ok: true, as_of: "2026-11-30", last_pick_at: "2026-12-01 10:20:00",
  count: 1527, candidates: [CAND], funnel: { stages: [] },
  record: { ok: true, skipped: true, recorded_at: "2026-12-01 10:20:00" },
};

test("选股请求把超时放大到 10 分钟，不用默认 120 秒", () => {
  const src = readSrc("web/app.js");
  assert.match(src, /post\("\/api\/screen\/run", p, \{ timeout: 600000 \}\)/,
    "选股请求应显式传 timeout，否则空头辩护跑起来就会被浏览器先放弃");
  assert.match(src, /scrWaitBackground\(beforeAt\)/,
    "超时分支应转去等后台批次，而不是报「选股失败」");
});

test("请求超时后等后台落盘，再载入新一批候选", async () => {
  const ctx = makePage({ api: (url) => apiFor(url, RESUME) });
  try {
    await boot(ctx);
    const { window, doc } = ctx;
    // 轮询间隔 4 秒，测试里改成 0：只验行为，不真等
    window.setTimeout = (fn) => globalThis.setTimeout(fn, 0);
    doc.querySelector("#scrBody").innerHTML = "";
    await window.scrWaitBackground("2026-12-01 10:16:46");   // 旧批次号
    const body = doc.querySelector("#scrBody").textContent;
    assert.ok(body.includes("民生银行"), "新批次应被载入候选榜（实际：" + body.slice(0, 60) + "）");
    const head = doc.querySelector("#scrHeadline");
    assert.ok(!/正在生成|正在用本地行情/.test(head.textContent),
      "载入后标题不该还停在「正在生成」");
    assert.ok(head.hidden, "恢复态不写说明性标题（用户要求去掉）");
  } finally {
    close(ctx);
  }
});

test("批次号没变就不当成新结果", async () => {
  const ctx = makePage({
    api: (url) => apiFor(url, Object.assign({}, RESUME, {
      last_pick_at: "2026-12-01 10:16:46",
    })),
  });
  try {
    await boot(ctx);
    const { window, doc } = ctx;
    window.setTimeout = (fn) => globalThis.setTimeout(fn, 0);
    doc.querySelector("#scrBody").innerHTML = "";
    // 超时前先让它「等不到」：把等待上限压到 0 毫秒，避免测试空转 8 分钟
    const realNow = window.Date.now;
    let n = 0;
    window.Date.now = () => realNow() + (n++ ? 9 * 60 * 1000 : 0);
    await window.scrWaitBackground("2026-12-01 10:16:46");   // 与返回的批次号相同
    assert.equal(doc.querySelector("#scrBody").textContent.includes("民生银行"), false,
      "同一批次不应被当成「后台新结果」重新载入");
  } finally {
    close(ctx);
  }
});
