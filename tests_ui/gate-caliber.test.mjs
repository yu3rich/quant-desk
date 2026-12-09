/**
 * Gate A 页的基准口径提示。
 *
 * Gate A 判的是「同池选股能力」，但页面上「相对沪深300 净超额」这个数
 * 最容易被读成「跑赢指数」。而组合含分红、价格指数不含分红，
 * 只写价格指数那个数等于把股息算成 alpha。所以必须双口径并列。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { makePage, close } from "./helpers.mjs";

function _res(m) {
  return {
    created: "2026-12-09 13:00:00", elapsed: 42.1, oos_days: 300,
    bench: { code: "sh.000300", name: "沪深300" },
    main: { metrics: m },
    gate: { pass: true, verdict: "Gate A 通过", checks: [], warns: [] },
    curve: [{ date: "2026-01-02", nav: 100, bench: 100, ew: 100 }],
    windows: [], surface: [], main_key: "20_10",
  };
}

test("Gate A：相对指数净超额双口径并列，标出哪个是同口径", () => {
  const ctx = makePage();
  try {
    const { doc, window } = ctx;
    window.gtRender(_res({
      net_excess: 0.66, ir: 1.28, breakeven_bp: 38,
      net_excess_index: -0.232, ir_index: -0.21,
      net_excess_index_tr: -0.337, ir_index_tr: -0.3,
    }));
    const v = doc.getElementById("gtVerdict").innerHTML;
    assert.match(v, /价格指数/, "必须写明价格指数口径");
    assert.match(v, /全收益/, "必须给出全收益口径");
    assert.match(v, /同口径/, "要指明哪个才是同口径");
    assert.match(v, /0\.337%/, "全收益那个数要出现（−0.337%/期）");
    assert.ok(!/NaN|undefined/.test(v), "不能渲染出 NaN/undefined");
  } finally {
    close(ctx);
  }
});

test("Gate A：全收益缺失时明说偏乐观，不静默退回价格指数", () => {
  const ctx = makePage();
  try {
    const { doc, window } = ctx;
    window.gtRender(_res({
      net_excess: 0.66, ir: 1.28, breakeven_bp: 38,
      net_excess_index: 0.113, ir_index: 0.14,
    }));
    const v = doc.getElementById("gtVerdict").innerHTML;
    assert.match(v, /全收益基准未同步/, "缺数据要说缺");
    assert.match(v, /0\.11pp\/期/, "要给出偏乐观的量级");
    assert.doesNotMatch(v, /同口径，含分红/, "没有全收益数据就不能说自己是同口径");
  } finally {
    close(ctx);
  }
});

test("Gate A：相对指数为空时不硬凑口径文案", () => {
  const ctx = makePage();
  try {
    const { doc, window } = ctx;
    window.gtRender(_res({ net_excess: 0.66, ir: 1.28, breakeven_bp: 38 }));
    const v = doc.getElementById("gtVerdict").innerHTML;
    assert.doesNotMatch(v, /全收益/, "没有相对指数数据时不要凭空提口径");
    assert.ok(!/NaN|undefined/.test(v));
  } finally {
    close(ctx);
  }
});
