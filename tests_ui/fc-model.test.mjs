/**
 * 因子体检页：模型实际权重 + 两条 t。
 *
 * 两件事都直指同一个问题 —— **界面不能替模型撒谎**：
 *   1. 体检表列了 24 个因子，读起来像「24 个信号权重差不多」。实测第一名
 *      独占 28.6%、前三合计 44.8%。不把这层写出来，读者会按「多因子分散」
 *      去理解一个实际上高度集中的模型。
 *   2. 「t 值」原来是 ICIR×√期数（把每期当独立观测），而持有 5 日、日频采样
 *      时相邻两期重叠 4 天 —— 那条 t 是虚高的。调整后的 t 才是判据，
 *      但也不能只显示它（看不到差了多少）。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { makePage, close } from "./helpers.mjs";

function _model(over) {
  const rows = [
    { key: "turnover", name: "换手率", w: 0.286 },
    { key: "ind_mom20", name: "行业20日动能", w: 0.0894 },
    { key: "ind_rel20", name: "行业内相对动量", w: 0.0693 },
    { key: "dist_ma60", name: "偏离60日线", w: 0.0556 },
    { key: "vol20", name: "20日波动", w: 0.0538 },
    { key: "amp20", name: "20日振幅", w: 0.0501 },
    { key: "mom20", name: "20日动量", w: 0.048 },
    { key: "rsi", name: "RSI", w: 0.041 },
    { key: "macd", name: "MACD", w: 0.03 },
    { key: "bias", name: "乖离率", w: 0.02 },
  ];
  return Object.assign({
    ok: true, trained: "2026-12-01 15:54:44", engine: "lightgbm",
    best_iteration: 48, n_estimators: 400, n_features: rows.length,
    rows, top1: 0.286, top3: 0.4447, top8: 0.6894,
    ic: 0.1143, ic_t_nw: 1.42,
  }, over || {});
}

test("模型权重：标题就说明这是权重不是有效性", () => {
  const ctx = makePage();
  try {
    ctx.window.fcModelW(_model());
    const el = ctx.doc.getElementById("fcModelW");
    const t = el.textContent;
    assert.match(t, /模型实际权重/);
    assert.match(t, /不是因子有效性/, "必须与 IC 表分开说，否则两个数并排会像矛盾");
    assert.match(t, /28\.6%/, "第一名权重要出现");
    assert.match(t, /换手率/, "要显示中文名，不是 key");
  } finally {
    close(ctx);
  }
});

test("模型权重：只列前 8，其余合成一条「其余 N 个」", () => {
  const ctx = makePage();
  try {
    ctx.window.fcModelW(_model());
    const el = ctx.doc.getElementById("fcModelW");
    const rows = [...el.querySelectorAll(".fc-mw-row")];
    assert.equal(rows.length, 9, "8 个因子 + 1 条「其余」");
    const rest = el.querySelector(".fc-mw-rest");
    assert.ok(rest, "必须有「其余」这条");
    assert.match(rest.textContent, /其余 2 个/, "10 个因子里后 2 个合成一条");
    // 其余合计 = 0.03 + 0.02 = 5.0%
    assert.match(rest.textContent, /5\.0%/, "其余那一条要给出合计权重");
  } finally {
    close(ctx);
  }
});

test("模型权重：第一名 ≥ 20% 时标出「风险集中」，不是静默显示", () => {
  const ctx = makePage();
  try {
    ctx.window.fcModelW(_model());
    const note = ctx.doc.querySelector("#fcModelW .fc-mw-note");
    assert.match(note.className, /hot/, "集中度超标要有视觉标记");
    assert.match(note.textContent, /风险集中|集中在一个信号/, "要说清后果");
    assert.match(note.textContent, /44\.5%/, "前三合计要出现");
  } finally {
    close(ctx);
  }
});

test("模型权重：集中度正常时不标红", () => {
  const ctx = makePage();
  try {
    ctx.window.fcModelW(_model({ top1: 0.11, top3: 0.3 }));
    const note = ctx.doc.querySelector("#fcModelW .fc-mw-note");
    assert.doesNotMatch(note.className, /hot/);
  } finally {
    close(ctx);
  }
});

test("模型权重：没有模型时如实说缺什么，不渲染空条", () => {
  const ctx = makePage();
  try {
    ctx.window.fcModelW({ ok: false, error: "还没有训练好的模型" });
    const el = ctx.doc.getElementById("fcModelW");
    assert.match(el.textContent, /还没有训练好的模型/);
    assert.equal(el.querySelectorAll(".fc-mw-row").length, 0, "没有数据就不画条");
  } finally {
    close(ctx);
  }
});

test("模型权重：early stop 的树数要露出来（48/400 是欠拟合的证据）", () => {
  const ctx = makePage();
  try {
    ctx.window.fcModelW(_model());
    const t = ctx.doc.getElementById("fcModelW").textContent;
    assert.match(t, /第 48\/400 棵/, "早停位置必须露出来");
  } finally {
    close(ctx);
  }
});

/* ---------- t 列：两条 t 并列 ----------
   tBad 的判据必须用调整后的 t。如果还按朴素 t 高亮，「|t|>2 才算显著」这条
   提示就会指向一条在重叠标签下虚高的数 —— 界面在教人误读。 */

function _row(over) {
  return Object.assign({
    key: "turnover", name: "换手率", group: "量价", model_only: false,
    ic: 0.031, icir: 0.21, t: 2.4, t_nw: 1.1, nw_lag: 4,
    pos: 62, n: 120, ls: 1.2, turnover: 0.3, autocorr: 0.8, cover: 0.98,
    deciles: [1, 2, 3, 4, 5, 6, 7, 8, 9, 10], series: [], monthly: [],
  }, over || {});
}

test("t 列：朴素 t 与调整后 t 同一格两行，判据用调整后那条", () => {
  const ctx = makePage();
  try {
    ctx.window.fcRender({
      periods: 120, pool: 300, bench_n: 300, horizon: 5, factor_version: 3,
      date_from: "2026-01-01", date_to: "2026-12-01",
      rows: [_row()], note: "", model: _model(),
    });
    const td = ctx.doc.querySelector("#fcBody td:nth-child(5)");
    assert.match(td.textContent, /2\.4/, "朴素 t 要显示");
    const nw = td.querySelector(".fc-tnw");
    assert.ok(nw, "调整后的 t 要单独一行");
    assert.match(nw.textContent, /1\.1/);
    // 朴素 t=2.4 过线但调整后 1.1 不过 → 不能高亮成「显著」
    assert.doesNotMatch(td.className, /fc-hl/,
      "判据是调整后的 t：1.1 < 2 就不该标成显著");
  } finally {
    close(ctx);
  }
});

test("t 列：调整后也过线时才高亮", () => {
  const ctx = makePage();
  try {
    ctx.window.fcRender({
      periods: 120, pool: 300, bench_n: 300, horizon: 5, factor_version: 3,
      date_from: "2026-01-01", date_to: "2026-12-01",
      rows: [_row({ t: 3.6, t_nw: 2.8 })], note: "", model: _model(),
    });
    const td = ctx.doc.querySelector("#fcBody td:nth-child(5)");
    assert.match(td.className, /fc-hl/, "调整后 2.8 > 2，才算显著");
  } finally {
    close(ctx);
  }
});

test("t 列：旧缓存没有 t_nw 时只显示朴素 t，不写占位", () => {
  const ctx = makePage();
  try {
    ctx.window.fcRender({
      periods: 120, pool: 300, bench_n: 300, horizon: 5, factor_version: 3,
      date_from: "2026-01-01", date_to: "2026-12-01",
      rows: [_row({ t_nw: null, nw_lag: null })], note: "", model: null,
    });
    const td = ctx.doc.querySelector("#fcBody td:nth-child(5)");
    assert.equal(td.querySelector(".fc-tnw"), null, "没有值就不占第二行");
    assert.ok(!/NaN|undefined/.test(td.textContent));
  } finally {
    close(ctx);
  }
});

/* ---------- data-tip 不能被打穿 ----------
   真机上发现过一次：t 值缺失时用 fcFmt 拼 data-tip，而 fcFmt 在 null 时返回
   `<span class="dim">—</span>` —— 里面的双引号把 `data-tip="..."` 提前闭合，
   整个 <td> 的结构就散了（列数从 11 变成 7，数据串到别的列下面）。
   这类错误在静态检查里看不出来，只有量真机 DOM 才发现。 */

test("t 列：缺值的 data-tip 不含 HTML，单元格列数不变", () => {
  const ctx = makePage();
  try {
    ctx.window.fcRender({
      periods: 120, pool: 300, bench_n: 300, horizon: 5, factor_version: 3,
      date_from: "2026-01-01", date_to: "2026-12-01",
      rows: [_row({ t: null, t_nw: null, nw_lag: null }),
             _row({ key: "vol20", name: "20日波动", t: 1.2, t_nw: 0.9 })],
      note: "", model: null,
    });
    const trs = [...ctx.doc.querySelectorAll("#fcBody tr")];
    assert.equal(trs.length, 2);
    for (const tr of trs) {
      assert.equal(tr.children.length, 11, "11 列就是 11 列，不能被属性里的引号打断");
    }
    const tips = trs.map((tr) => tr.children[4].getAttribute("data-tip"));
    assert.ok(tips[0] && !/[<>]/.test(tips[0]),
      "缺值的 data-tip 必须是纯文本：%s" % tips[0]);
    assert.match(tips[0], /未能做自相关调整/);
    assert.match(tips[1], /按 4 阶调整/);
  } finally {
    close(ctx);
  }
});

test("t 列：没有调整值时不高亮（不拿朴素 t 顶替判据）", () => {
  const ctx = makePage();
  try {
    ctx.window.fcRender({
      periods: 120, pool: 300, bench_n: 300, horizon: 5, factor_version: 3,
      date_from: "2026-01-01", date_to: "2026-12-01",
      rows: [_row({ t: 3.2, t_nw: null, nw_lag: null })],
      note: "", model: null,
    });
    const td = ctx.doc.querySelector("#fcBody td:nth-child(5)");
    assert.doesNotMatch(td.className, /fc-hl/,
      "朴素 t=3.2 过线但没调整值 → 不能标成显著（那正是虚高的那条）");
  } finally {
    close(ctx);
  }
});
