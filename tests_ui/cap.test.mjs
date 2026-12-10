/**
 * 容量测算卡：两个口径必须并列。
 *
 * 为什么不能只报一个：
 *   · 「单票参与率 10%」是行业惯用的「不显著冲击」线，但它**不是可交易上限** ——
 *     实测（2026-12-10）参与率 10% 对应的规模是 2.4 亿，而冲击把盈亏平衡滑点
 *     （40.3bp）吃光时的规模只有 1156 万，差 20 倍。只报 2.4 亿会把容量高估一个量级。
 *   · 反过来只报 1156 万也不够：读者需要知道这个数是怎么来的（参与率、冲击模型）。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { makePage, close } from "./helpers.mjs";

function _r(over) {
  const curve = [1e5, 1e6, 5e6, 1e7, 5e7, 1e8, 5e8, 1e9, 5e9, 1e10].map((s, i) => ({
    scale: s, particip: s / 2.4e9, impact_bp: Math.round(3.7 * Math.sqrt(s / 1e5) * 10) / 10,
    over: i >= 4,
  }));
  return Object.assign({
    ok: true, as_of: "2026-12-09", n: 20, days: 20, target: 200000,
    amt_med: 227122921, amt_p25: 120225616, sigma: 0.0581, k: 0.5,
    particip: 0.0001, impact_bp: 5.3, impact_bp_oneway: 2.65,
    cap_per_stock: 12022562, cap_total: 240451231, be_scale: 11557873,
    ratio: 0.0173, level: "一般", breakeven_bp: 40.3, be_eaten_pct: 13.2,
    curve, note: "按最近一次候选（20 只）的近 20 日成交额估算。",
    verdict: "规模不构成主要约束。",
  }, over || {});
}

test("容量：两个口径都要露，且标明哪个才是真上限", () => {
  const ctx = makePage();
  try {
    ctx.window.capRender(_r());
    const t = ctx.doc.getElementById("capKpis").textContent;
    assert.match(t, /真正容量上限/);
    assert.match(t, /1156 万|1156万/, "真正上限要出现");
    assert.match(t, /不显著冲击上限/);
    assert.match(t, /2\.4 亿/, "参与率 10% 的口径也要出现，但要标明不是上限");
    assert.match(t, /偏乐观|不是可交易上限/, "必须写清这个数偏乐观");
    assert.match(t, /1\.7%/, "目标规模占真正上限的比例");
    assert.ok(!/NaN|undefined/.test(t));
  } finally {
    close(ctx);
  }
});

test("容量：目标规模超过上限时判「重大」，文案不能说「不构成约束」", () => {
  const ctx = makePage();
  try {
    ctx.window.capRender(_r({ target: 20000000, ratio: 1.73, level: "重大",
      verdict: "规模已经是约束：冲击吃掉了大部分盈亏平衡滑点，绩效读数不能外推到更大的资金。" }));
    const t = ctx.doc.getElementById("capKpis").textContent;
    assert.match(t, /重大/);
    assert.match(ctx.doc.getElementById("capNote").textContent, /规模已经是约束/);
    assert.doesNotMatch(ctx.doc.getElementById("capNote").textContent, /不构成主要约束/);
  } finally {
    close(ctx);
  }
});

test("容量：没有盈亏平衡滑点时如实说「还没有」，不硬编一个上限", () => {
  const ctx = makePage();
  try {
    ctx.window.capRender(_r({ breakeven_bp: null, be_scale: null, ratio: null,
      level: "未知", be_eaten_pct: null,
      note: "参与率 10% 时约 2.40 亿（还没有盈亏平衡滑点可反解真正上限）。",
      verdict: "缺盈亏平衡滑点，判不了规模是否成约束。" }));
    const kp = ctx.doc.getElementById("capKpis").textContent;
    assert.match(kp, /—/, "缺值就是「—」，不编数字");
    const note = ctx.doc.getElementById("capNote").textContent;
    assert.match(note, /还没有盈亏平衡滑点/, "要说清为什么没有真上限");
    assert.match(note, /判不了规模/, "结论本身也要说判不了，不能留空");
  } finally {
    close(ctx);
  }
});

test("容量：算不出来时说清缺什么（要先跑一次选股）", () => {
  const ctx = makePage();
  try {
    ctx.window.capRender({ ok: false, error: "最近一次选股的候选不足 5 只" });
    assert.equal(ctx.doc.getElementById("capKpis").textContent, "", "没数据就不摆 KPI");
    assert.match(ctx.doc.getElementById("capNote").textContent, /候选不足/);
    assert.match(ctx.doc.getElementById("capNote").textContent, /先去选股工作台/,
      "要给出下一步动作，不能只说失败");
  } finally {
    close(ctx);
  }
});

test("容量：曲线画出来了，且超高点的标记在数据里（不是靠颜色糊过去）", () => {
  const ctx = makePage();
  try {
    ctx.window.capRender(_r());
    const inst = ctx.charts.find((c) => c.el === "capChart");
    assert.ok(inst && inst.options && inst.options.series,
      "曲线要真的 setOption 到 capChart 上");
    assert.equal(inst.options.series[0].data.length, 10, "十档规模");
    assert.ok(inst.options.series[0].markLine,
      "盈亏平衡阈值线必须有，否则看不出交点在哪");
  } finally {
    close(ctx);
  }
});
