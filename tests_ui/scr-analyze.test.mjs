/**
 * 候选榜「单股分析」：后台跑、状态灯转圈、跑完弹可点提示。
 *
 * 这条链最容易被改坏的地方不是「能不能跑」，而是三条边界：
 *   1. 不能把用户当前正在看的标的换掉（后台任务抢页面是最烦人的那种「帮忙」）
 *   2. 同一只票连点不能同时跑两次（LLM 一次 10~30 秒，白等双倍）
 *   3. 完成后必须能一键进结果，而不是让人自己去历史里翻
 */
import test from "node:test";
import assert from "node:assert/strict";
import { makePage, close } from "./helpers.mjs";

function mk(opts = {}) {
  const seen = [];
  const ctx = makePage({
    api: (url, body) => {
      seen.push({ url, body });
      if (url.indexOf("/api/stock/analyze") === 0) {
        if (opts.slow) return { ok: true, id: 7, mode: "ai", report: "报告",
          detail: { code: "600016", name: "民生银行" } };
        return { ok: true, id: 7, mode: "ai", report: "报告",
          detail: { code: "600016", name: "民生银行" } };
      }
      if (url.indexOf("/api/stock/reports/7") === 0) {
        return { ok: true, id: 7, code: "600016", mode: "ai",
          payload: { detail: { code: "600016", name: "民生银行" }, report: "报告" } };
      }
      if (url.indexOf("/api/stock/reports") === 0) return { ok: true, items: [] };
      return { ok: true };
    },
  });
  return { ctx, seen };
}

test("后台单股分析：不换当前标的、完成弹可点提示、点进去看结果", async () => {
  const { ctx, seen } = mk();
  try {
    const w = ctx.window;
    // 用户此刻正在单股分析页看另一只票
    w.eval('STK.code = "000001"; STK.loaded = true;');
    await w.scrBgAnalyze("600016", "民生银行");

    const hit = seen.filter((x) => x.url.indexOf("/api/stock/analyze") === 0);
    assert.equal(hit.length, 1, "发起了一次分析");
    assert.match(hit[0].body, /600016/, "带上了代码");

    assert.equal(w.eval("STK.code"), "000001", "后台任务不能把当前标的换成 600016");
    assert.equal(w.eval("STK.report"), "", "也不能把当前报告塞进页面");

    const msg = ctx.doc.querySelector("#toast .msg.msg-act");
    assert.ok(msg, "完成提示要可点（.msg-act）");
    assert.match(msg.textContent, /单股分析完成/);

    msg.click();
    assert.equal(ctx.doc.querySelector(".panel.on").dataset.panel, "stock",
      "点提示要进单股分析页");
    assert.ok(seen.some((x) => x.url.indexOf("/api/stock/reports/7") === 0),
      "并且直接打开那条存档");
  } finally {
    close(ctx);
  }
});

test("同一只票连点不重复发起", async () => {
  const { ctx, seen } = mk();
  try {
    const w = ctx.window;
    const p1 = w.scrBgAnalyze("600016", "民生银行");
    const p2 = w.scrBgAnalyze("600016", "民生银行");
    await Promise.all([p1, p2]);
    const hit = seen.filter((x) => x.url.indexOf("/api/stock/analyze") === 0);
    assert.equal(hit.length, 1, "连点两下只跑一次 LLM");
  } finally {
    close(ctx);
  }
});

test("分析失败要说清是哪只票失败，且不留下转圈状态", async () => {
  const ctx = makePage({
    api: (url) => (url.indexOf("/api/stock/analyze") === 0
      ? { ok: false, error: "LLM 未配置" } : { ok: true }),
  });
  try {
    const w = ctx.window;
    await w.scrBgAnalyze("600016", "民生银行");
    const err = ctx.doc.querySelector("#toast .msg.err");
    assert.ok(err, "失败要弹错误提示");
    assert.match(err.textContent, /民生银行/);
    assert.match(err.textContent, /LLM 未配置/);
    assert.equal(w.eval("SCR_BG_ANALYZING.size"), 0, "失败后要放掉去重锁，否则这只票再也点不动");
  } finally {
    close(ctx);
  }
});
