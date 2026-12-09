/**
 * 基准与成本体检卡片：
 *  - 按钮/容器/API/渲染函数齐全
 *  - 指标缺失时显示 —，不把 null 渲染成 0.00 或 NaN
 *  - 成本表按换手 × 滑点展开，负值走 down 色
 */
import test from "node:test";
import assert from "node:assert/strict";
import { makePage, close, readSrc } from "./helpers.mjs";

const html = readSrc("web/index.html");
const js = readSrc("web/app.js");

test("基准体检：卡片、按钮、API 与渲染函数齐全", () => {
  assert.match(html, /id="btnPkBench"/, "历史选股记录页应有计算按钮");
  assert.match(html, /id="pkBench"/, "应有结果容器");
  assert.match(html, /基准与成本体检/);
  assert.match(js, /function pkBenchRun/);
  assert.match(js, /function pkBenchRender/);
  assert.match(js, /\/api\/review\/bench/);
  assert.match(js, /metrics_ew/, "必须同时用同池等权基准，不能只看指数");
});

test("指标缺失显示 —，不出现 NaN/undefined", () => {
  const ctx = makePage();
  try {
    const { doc, window } = ctx;
    const box = doc.getElementById("pkBench");
    assert.ok(box, "页面应有 #pkBench");
    window.pkBenchRender({
      days: 0, periods: 0, pool: 0, engine: "", note: "",
      metrics_ew: {}, metrics: {}, cost: { grid: [] }, curve: []
    });
    const out = box.innerHTML;
    assert.ok(!/NaN|undefined/.test(out), "缺值不能渲染成 NaN/undefined");
    assert.match(out, /—/, "缺值应显示 —");
  } finally {
    close(ctx);
  }
});

test("正常结果：年化超额、IR、盈亏平衡滑点与成本表都在", () => {
  const ctx = makePage();
  try {
    const { doc, window } = ctx;
    const box = doc.getElementById("pkBench");
    window.pkBenchRender({
      days: 250, periods: 250, pool: 298, engine: "lightgbm",
      note: "in-sample 回放：只能当乐观上限。",
      metrics_ew: { excess_ann: -9.25, ir: -0.83, excess_dd: -29.88, beta: 0.9, bench_ann: -31.02 },
      metrics: { bench_ann: -15.6 },
      cost: {
        avg_turnover: 6.8, breakeven_bp: 0, hold: 10,
        grid: [{ turnover: 0.3, cells: [
          { slip_bp: 0, net: -38.95 }, { slip_bp: 5, net: -39.71 },
          { slip_bp: 10, net: -40.46 }, { slip_bp: 20, net: -41.97 },
          { slip_bp: 30, net: -43.49 }] }]
      },
      curve: [{ date: "2026-01-02", nav: 100, bench: 100, ew: 100 }]
    });
    const out = box.innerHTML;
    assert.match(out, /年化超额/);
    assert.match(out, /\u22129\.25%/, "超额应带符号显示（真减号）");
    assert.match(out, /信息比率/);
    assert.match(out, /已无超额/, "超额为负时应直说，不要显示 0.0bp 让人误读");
    assert.match(out, /滑点 30bp/, "成本表应展开到 30bp");
    assert.match(out, /class="ta-r neg"/, "负值应走跌色");
    assert.match(out, /in-sample/, "必须保留 in-sample 提示");
  } finally {
    close(ctx);
  }
});

/**
 * 基准双口径：组合用后复权价（含分红），价格指数不含分红。
 * 只显示一个口径，无论哪个，都会被当成 alpha 引用 —— 所以两个必须并排。
 */
test("双口径：价格指数与全收益并排，标蓝的是同口径那一行", () => {
  const ctx = makePage();
  try {
    const { doc, window } = ctx;
    const box = doc.getElementById("pkBench");
    window.pkBenchRender({
      days: 254, periods: 250, pool: 300, engine: "lightgbm", note: "",
      bench: { code: "sh.000300", name: "沪深300", source: "index",
               tr: { available: true, code: "csi.H00300", name: "沪深300全收益",
                     from: "2025-11-12", gap_days: 0, diff_pp_ann: 2.09 } },
      metrics_ew: { excess_ann: -9.25, ir: -0.83, excess_dd: -29.88, bench_ann: -31.02 },
      metrics: { bench_ann: -12.57, excess_ann: 9.23, ir: 0.5 },
      metrics_tr: { bench_ann: -10.48, excess_ann: 7.15, ir: 0.38 },
      cost: { avg_turnover: 6.8, breakeven_bp: 0, hold: 10,
              breakeven_bp_index: 43.9, breakeven_bp_index_tr: 35.9, grid: [] },
      curve: [{ date: "2025-11-12", nav: 100, bench: 99.87, bench_tr: 99.87, ew: 100 }]
    });
    const out = box.innerHTML;
    assert.match(out, /价格指数（不含分红）/, "价格指数口径必须标明不含分红");
    assert.match(out, /全收益指数（含分红）/, "全收益口径必须出现");
    assert.match(out, /is-actual/, "同口径那一行要标蓝，不能两行一样重");
    assert.match(out, /2\.09pp\/年/, "要写出两个口径差多少（股息量级）");
    assert.match(out, /8\.0bp/, "盈亏平衡滑点的虚高量也要写出来");
    assert.match(out, /2025-11-12/, "要交代全收益序列从哪天起有数据");
    assert.ok(!/NaN|undefined/.test(out), "双口径渲染不能出 NaN/undefined");
  } finally {
    close(ctx);
  }
});

test("双口径：全收益缺失时退回单口径，但必须明说偏乐观而不是静默", () => {
  const ctx = makePage();
  try {
    const { doc, window } = ctx;
    const box = doc.getElementById("pkBench");
    window.pkBenchRender({
      days: 254, periods: 250, pool: 300, engine: "lightgbm", note: "",
      bench: { code: "sh.000300", name: "沪深300", source: "index",
               tr: { available: false, code: "csi.H00300", name: "" } },
      metrics_ew: { excess_ann: -9.25, ir: -0.83, excess_dd: -29.88, bench_ann: -31.02 },
      metrics: { bench_ann: -12.57, excess_ann: 9.23, ir: 0.5 },
      metrics_tr: null,
      cost: { avg_turnover: 6.8, breakeven_bp: 0, hold: 10, grid: [] },
      curve: [{ date: "2025-11-12", nav: 100, bench: 99.87, ew: 100 }]
    });
    const out = box.innerHTML;
    assert.match(out, /全收益基准未同步/, "缺数据要说缺，不能装作同口径");
    assert.match(out, /0\.11pp\/期/, "要给出偏乐观的量级");
    assert.doesNotMatch(out, /全收益指数（含分红）<\/td>/, "缺数据时不应渲染全收益那一行");
    assert.match(out, /价格指数（不含分红）/, "价格指数口径仍要显示，但标明不含分红");
  } finally {
    close(ctx);
  }
});
