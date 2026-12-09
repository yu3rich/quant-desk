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

/* ---------- 证据强度：t 值 / bootstrap 区间 / 压线通过 ----------
   审计 A2 要的是「压线时显示边界通过」和「能复现 t 与区间」。
   这些数不是业绩，是「这个业绩有多可信」——所以放在一行小字里，
   不进 KPI 卡（进了卡就会被当成又一个「赚了多少」的数字读）。 */

test("证据强度：t 值、自相关调整后的 t、bootstrap 区间都要露出来", () => {
  const ctx = makePage();
  try {
    const { doc, window } = ctx;
    const r = _res({
      net_excess: 0.203, ir: 0.5, breakeven_bp: 21,
      t: 1.41, t_nw: 1.12, ci_lo: -0.02, ci_hi: 0.41, n: 30,
    });
    r.gate.checks = [
      { name: "样本外长度", ok: true, value: "320 个交易日", need: "≥ 250" },
      { name: "扣成本净超额", ok: true, value: "+0.203%/期", need: "> 0" },
    ];
    window.gtRender(r);
    const t = doc.getElementById("gtEvid").textContent;
    assert.match(t, /t 1\.41/, "朴素 t 要露出来");
    assert.match(t, /自相关调整后 1\.12/, "调整后的 t 也要露，差得多说明显著来自自相关");
    assert.match(t, /bootstrap 区间/, "区间要露出来");
    assert.match(t, /-0\.020|−0\.020/, "区间下界要出现");
    assert.match(t, /\+0\.410/, "区间上界要出现");
    assert.match(t, /条件通过 2\/2/, "通过项数要能对得上 checks");
    assert.ok(!/NaN|undefined/.test(t), "不能渲染出 NaN/undefined");
  } finally {
    close(ctx);
  }
});

test("证据强度：旧存档没有 t_nw / 区间时留白，不硬凑「—」", () => {
  const ctx = makePage();
  try {
    const { doc, window } = ctx;
    window.gtRender(_res({ net_excess: 0.203, ir: 0.5, breakeven_bp: 21, t: 1.41 }));
    const t = doc.getElementById("gtEvid").textContent;
    assert.match(t, /t 1\.41/);
    assert.doesNotMatch(t, /自相关调整后/, "没有 NW-t 就不要提它");
    assert.doesNotMatch(t, /bootstrap/, "没有区间就不要提区间");
    assert.ok(!/NaN|undefined|—/.test(t), "缺数据宁可不说，不要摆一个破折号占位");
  } finally {
    close(ctx);
  }
});

test("压线通过：胶囊和结论都要与「稳稳通过」区分开", () => {
  const ctx = makePage();
  try {
    const { doc, window } = ctx;
    const r = _res({ net_excess: 0.10, ir: 0.55, breakeven_bp: 12, t: 1.4, n: 30 });
    r.gate = {
      pass: true, borderline: true, verdict: "Gate A 边界通过：注意这是压线通过（IR 0.55 < 0.6）",
      border_edges: ["IR 0.55 < 0.6"], checks: [], warns: [],
    };
    window.gtRender(r);
    const pill = doc.getElementById("gtPill");
    assert.match(pill.textContent, /压线通过/, "胶囊不能只写「通过」");
    assert.match(pill.className, /todo/, "压线用琥珀色，不是绿色");
    assert.match(doc.getElementById("gtEvid").textContent, /贴线 1 项/,
      "贴线几项也要写在证据强度里");
  } finally {
    close(ctx);
  }
});

test("稳稳通过：胶囊仍是绿色「通过」，不出现压线字样", () => {
  const ctx = makePage();
  try {
    const { doc, window } = ctx;
    const r = _res({ net_excess: 0.66, ir: 1.28, breakeven_bp: 38, t: 2.8, n: 30 });
    r.gate = { pass: true, borderline: false, verdict: "Gate A 通过",
               border_edges: [], checks: [], warns: [] };
    window.gtRender(r);
    const pill = doc.getElementById("gtPill");
    assert.equal(pill.textContent, "Gate A 通过");
    assert.match(pill.className, /\byes\b/);
    assert.doesNotMatch(doc.getElementById("gtEvid").textContent, /贴线/);
  } finally {
    close(ctx);
  }
});
