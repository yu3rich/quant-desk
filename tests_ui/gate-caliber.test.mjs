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

/* ---------- 三态结论：待验证 ≠ 通过，也不等于未过 ----------
   方案 P0-3 的 IF_RISK：校正后不显著时「不得保留 净超额 作为结论」。
   但也不能判成「未过」—— 口径没有问题，只是证据薄，处置是继续攒样本。
   所以胶囊、结论框、证据行三处都必须能区分出这第三种结果。 */

function _resCal(m, gate) {
  const r = _res(m);
  r.gate = Object.assign({ pass: true, verdict: "Gate A 待验证：…",
                           checks: [], warns: [], border_edges: [] }, gate);
  return r;
}

test("三态：校正不过 → 胶囊「待验证」、结论框琥珀色，不是绿色通过", () => {
  const ctx = makePage();
  try {
    const { doc, window } = ctx;
    window.gtRender(_resCal({ net_excess: 0.707, ir: 0.98, breakeven_bp: 40.3, n: 30 },
      { caliber: { state: "待验证", n_trials: 5, t_need: 2.58, t_adj: 1.0,
                   dsr: 0.61, ir: 0.98, ir_adj: -1.08 } }));
    const pill = doc.getElementById("gtPill");
    assert.equal(pill.textContent, "Gate A 待验证");
    assert.match(pill.className, /todo/, "琥珀色，与「通过」的绿色分开");
    assert.match(doc.getElementById("gtVerdict").className, /wait/, "结论框也要是琥珀");
    const ev = doc.getElementById("gtEvid").textContent;
    assert.match(ev, /多重检验校正：未过/, "证据行要写明未过");
    assert.match(ev, /5 组参数/, "要说清楚试了几组");
    assert.match(ev, /门槛 t=2\.58/, "门槛要露出来");
    assert.match(ev, /非重叠持仓期 30 个/, "期数必须和 t 并排 —— 30 期和 300 期的 t 不是一回事");
  } finally {
    close(ctx);
  }
});

test("三态：校正通过 → 仍是绿色「通过」，且写明试了几组", () => {
  const ctx = makePage();
  try {
    const { doc, window } = ctx;
    window.gtRender(_resCal({ net_excess: 0.9, ir: 2.4, breakeven_bp: 60, n: 60,
                              t: 4.6, t_nw: 4.2 },
      { caliber: { state: "通过", n_trials: 5, t_need: 2.58, t_adj: 4.2, dsr: 0.99 } }));
    const pill = doc.getElementById("gtPill");
    assert.equal(pill.textContent, "Gate A 通过");
    assert.match(pill.className, /\byes\b/);
    assert.match(doc.getElementById("gtEvid").textContent, /多重检验校正：通过/);
  } finally {
    close(ctx);
  }
});

test("三态：旧存档没做校正 → 如实写「未做」，不假装通过也不假装未过", () => {
  const ctx = makePage();
  try {
    const { doc, window } = ctx;
    window.gtRender(_resCal({ net_excess: 0.5, ir: 0.9, breakeven_bp: 30, n: 30 },
      { caliber: { state: "未校正", pass: null } }));
    const ev = doc.getElementById("gtEvid").textContent;
    assert.match(ev, /多重检验校正：未做（旧存档，需重跑）/);
    assert.equal(doc.getElementById("gtPill").textContent, "Gate A 通过",
      "没有校正数据时维持原结论（向后兼容），但证据行已经说清没做");
  } finally {
    close(ctx);
  }
});

/* ---------- 样本外使用次数 ----------
   反复跑样本外再改参数，样本外就变成样本内。项目原来完全没记这个数。 */

test("样本外使用次数：露在证据行；超上限时明说已不再是无偏样本", () => {
  const ctx = makePage();
  try {
    const { doc, window } = ctx;
    window.eval("GATE.usage = { count: 4, limit: 3, over: true };");
    window.gtRender(_resCal({ net_excess: 0.5, ir: 0.9, breakeven_bp: 30, n: 30 }, {}));
    const ev = doc.getElementById("gtEvid").textContent;
    assert.match(ev, /样本外已使用 4 次/);
    assert.match(ev, /不再是无偏样本/, "超过上限必须把后果说出来，不能只报数字");
  } finally {
    close(ctx);
  }
});

test("样本外使用次数：没超上限时只说次数，不吓人", () => {
  const ctx = makePage();
  try {
    const { doc, window } = ctx;
    window.eval("GATE.usage = { count: 2, limit: 3, over: false };");
    window.gtRender(_resCal({ net_excess: 0.5, ir: 0.9, breakeven_bp: 30, n: 30 }, {}));
    const ev = doc.getElementById("gtEvid").textContent;
    assert.match(ev, /样本外已使用 2 次/);
    assert.match(ev, /上限 3 次/);
    assert.doesNotMatch(ev, /不再是无偏样本/);
  } finally {
    close(ctx);
  }
});

test("样本外使用次数：没有计数数据时整条不出现，不写「0 次」", () => {
  const ctx = makePage();
  try {
    const { doc, window } = ctx;
    window.eval("GATE.usage = null;");
    window.gtRender(_resCal({ net_excess: 0.5, ir: 0.9, breakeven_bp: 30, n: 30 }, {}));
    assert.doesNotMatch(doc.getElementById("gtEvid").textContent, /样本外已使用/);
  } finally {
    close(ctx);
  }
});

/* ---------- 蒙特卡洛 ----------
   多重检验校正问「这组参数是不是挑出来的」，蒙特卡洛问「这 N 只票本身
   是不是抽对了」。两个运气来源，缺一不算证据。 */

test("蒙特卡洛：露在证据行，写明抽几只、抽几次、p 值与运气区间", () => {
  const ctx = makePage();
  try {
    const { doc, window } = ctx;
    window.gtRender(_resCal({ net_excess: 0.707, ir: 0.98, breakeven_bp: 40.3, n: 60 },
      { caliber: { state: "待验证", n_trials: 5, t_need: 2.58, t_adj: -0.09,
                   dsr: 0.101, mc_p: 0.62,
                   mc: { p: 0.62, M: 400, n: 20, q05: -0.48, q50: 0.01,
                         q95: 0.52, beat: 38.0, periods: 60 } } }));
    const ev = doc.getElementById("gtEvid").textContent;
    assert.match(ev, /蒙特卡洛：未过/, "p 不小于 0.05 必须判未过");
    assert.match(ev, /随机抽 20 只/, "要说清抽几只");
    assert.match(ev, /× 400 次/, "要说清模拟次数");
    assert.match(ev, /p=0\.62/, "p 值要露出来");
    assert.match(ev, /0\.520%|0\.52/, "运气上界要给出来");
    assert.ok(!/NaN|undefined/.test(ev), "不能渲染出 NaN/undefined");
  } finally {
    close(ctx);
  }
});

test("蒙特卡洛：p < 0.05 判通过；旧存档没有 mc 时整条不出现", () => {
  const ctx = makePage();
  try {
    const { doc, window } = ctx;
    window.gtRender(_resCal({ net_excess: 0.9, ir: 2.4, breakeven_bp: 60, n: 60 },
      { caliber: { state: "通过", n_trials: 5, t_need: 2.58, t_adj: 4.2, dsr: 0.99,
                   mc_p: 0.01,
                   mc: { p: 0.01, M: 400, n: 20, q05: -0.2, q50: 0.0, q95: 0.2,
                         beat: 99.0, periods: 60 } } }));
    assert.match(doc.getElementById("gtEvid").textContent, /蒙特卡洛：通过/);

    // 旧存档：caliber 里没有 mc —— 不能拿别的数字顶替，也不能整块消失后
    // 让人以为「蒙特卡洛做过了且没问题」。
    window.gtRender(_resCal({ net_excess: 0.5, ir: 0.9, breakeven_bp: 30, n: 30 },
      { caliber: { state: "未校正", pass: null } }));
    assert.ok(!/蒙特卡洛/.test(doc.getElementById("gtEvid").textContent),
      "没做过就不写，留空比编一个更好");
  } finally {
    close(ctx);
  }
});
