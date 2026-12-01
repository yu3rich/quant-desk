/** 7 项修复的 UI 回归：重排 A/B 卡片、按钮、渲染，以及 P0-2 前端不再冒充模型口径。 */
import { test } from "node:test";
import assert from "node:assert/strict";
import { makePage, readSrc, close } from "./helpers.mjs";

const SRC = readSrc("web/app.js");
const HTML = readSrc("web/index.html");

test("选股页新增「LLM 重排的离线 A/B」卡片与按钮", () => {
  assert.match(HTML, /id="pkRerankAb"/, "要有渲染容器");
  assert.match(HTML, /id="btnPkRerankAb"/, "要有计算按钮");
  assert.match(SRC, /async function pkRerankAbRun/, "要有请求函数");
  assert.match(SRC, /function pkRerankAbRender/, "要有渲染函数");
  assert.match(SRC, /\$\("#btnPkRerankAb"\)[^\n]*pkRerankAbRun/, "按钮要绑定");
  assert.match(SRC, /\/api\/review\/rerank-ab\?limit=40&topn=10/, "走新的 A/B 接口");
});

test("P0-2：AI 解读请求不再把「构造训练集」的 horizon 当模型口径", () => {
  const from = SRC.indexOf("async function screenLlm");
  const to = SRC.indexOf("function scrLlmBadge");
  assert.ok(from > 0 && to > from, "能定位到 screenLlm");
  const seg = SRC.slice(from, to);
  assert.doesNotMatch(seg, /horizon\s*:/, "rerank 请求体里不应再有 horizon 字段");
  assert.match(SRC, /horizon: scrNum\("#scrHorizon", 10\)/, "训练参数里的 horizon 要保留");
  assert.match(SRC, /score_context|模型口径由后端/, "注释或代码说明口径来自后端");
});

test("重排 A/B 渲染 delta、判定与说明", () => {
  const ctx = makePage();
  try {
    const { window, doc } = ctx;
    window.pkRerankAbRender({
      summary: [{ h: 5, base_ret: 1.0, llm_ret: 2.5, delta: 1.5, hit: 70,
                  batches: 6, verdict: "有效：重排后 TopN 更好" },
                { h: 10, base_ret: 1.0, llm_ret: 0.2, delta: -0.8, hit: 40,
                  batches: 6, verdict: "倾向无效：重排反而更差，建议停用" }],
      note: "样本少于 5 期不下结论",
    }, "pkRerankAb");
    const box = doc.querySelector("#pkRerankAb");
    assert.match(box.textContent, /有效：重排后 TopN 更好/);
    assert.match(box.textContent, /倾向无效/);
    assert.match(box.textContent, /原始/);
    assert.match(box.textContent, /重排在亏钱/, "delta 为负要有醒目提示");
    assert.match(box.textContent, /样本少于 5 期/);
    assert.equal(box.className, "", "有结果时去掉 hint 样式");
  } finally {
    close(ctx);
  }
});

test("重排 A/B 区分「还没到期」与「根本没有批次」", () => {
  const ctx = makePage();
  try {
    const { window, doc } = ctx;
    window.pkRerankAbRender({ summary: [], batches_seen: 3 }, "pkRerankAb");
    assert.match(doc.querySelector("#pkRerankAb").textContent, /窗口还没走完/,
      "有存档但未到期，不能说成没有批次");
    window.pkRerankAbRender({ summary: [], batches_seen: 0 }, "pkRerankAb");
    assert.match(doc.querySelector("#pkRerankAb").textContent, /还没有可比的批次/);
  } finally {
    close(ctx);
  }
});

test("点计算会请求 /api/review/rerank-ab", async () => {
  const ctx = makePage({ api: () => ({ ok: true, summary: [], batches_seen: 0 }) });
  try {
    await ctx.window.pkRerankAbRun(null);
    assert.ok(ctx.calls.some((c) => c.url.includes("/api/review/rerank-ab")),
      "实际发出的请求：" + ctx.calls.map((c) => c.url).join(", "));
  } finally {
    close(ctx);
  }
});
