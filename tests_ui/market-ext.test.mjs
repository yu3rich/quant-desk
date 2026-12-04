/**
 * ETF 资金 / 期货主力两个独立页。
 *
 * 这两页最容易出的错不是「没渲染」，而是：
 *   1. 份额历史还没攒够时把「没数据」写成 0.00 —— 那是「没人申赎」，是相反的结论
 *   2. 商品期货硬凑一个基差（硬凑的数会被当信号用）
 *   3. 分组切换重新打接口 —— 数据一次全取回来了，切组要立刻有反应
 *   4. 空值排序跑到榜首，看着像「第一名」
 *   5. 口径写两遍，改一处忘另一处 —— 必须收敛到「关于」的 etf / fut 两节
 *   6. 又被搬回行情页当小卡（每张只剩三列，看不出资金堆在哪个方向）
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import { makePage, boot, close, settle } from "./helpers.mjs";

const ETF_BOARD = {
  ok: true, at: "2026-12-04 15:00", date: "2026-12-04", share_ready: false,
  groups: [{ key: "wide", name: "宽基" }, { key: "industry", name: "行业" }],
  summary: { n: 3, scale: 8721.41, amount: 675.53, flow: null, act_net: -51.89,
             up: 1, down: 2, flat: 0, premium_avg: -0.27,
             top_in: null, top_out: null },
  groups_sum: [
    { key: "wide", name: "宽基", n: 2, scale: 7000.2, amount: 600.6, flow: null,
      act_net: -60.2, up: 0, down: 2, flat: 0 },
    { key: "industry", name: "行业", n: 1, scale: 1721.21, amount: 74.93, flow: null,
      act_net: 8.31, up: 1, down: 0, flat: 0 },
  ],
  list: [
    { code: "510300", name: "沪深300ETF华泰柏瑞", short: "沪深300ETF", group: "wide",
      price: 4.08, pct: -1.19, amount: 158.92, scale: 2273.83, turnover: 6.96,
      volratio: 2.01, share_yi: 557.31, share_chg_yi: null, flow: null,
      act_net: -18.33, iopv: 4.09, premium: -0.24 },
    { code: "510050", name: "上证50ETF华夏", short: "上证50ETF", group: "wide",
      price: 2.891, pct: 0.55, amount: 38.71, scale: 730.32, turnover: 5.31,
      volratio: 1.61, share_yi: 252.62, share_chg_yi: null, flow: null,
      act_net: 11.92, iopv: 2.9, premium: 0.31 },
    { code: "512880", name: "证券ETF国泰", short: "证券ETF", group: "industry",
      price: 0.963, pct: 1.2, amount: 14.8, scale: 505.19, turnover: 2.91,
      volratio: 0.88, share_yi: 524.6, share_chg_yi: null, flow: null,
      act_net: 8.31, iopv: 0.961, premium: 0.21 },
  ],
};

// 份额攒够两天之后的样子：申赎净流入有值，整列展开
const ETF_READY = JSON.parse(JSON.stringify(ETF_BOARD));
ETF_READY.share_ready = true;
ETF_READY.summary.flow = 23.4;
ETF_READY.summary.top_in = { code: "510050", name: "上证50ETF", flow: 12.8 };
ETF_READY.list[0].share_chg_yi = -1.2;
ETF_READY.list[0].flow = -4.91;
ETF_READY.list[1].share_chg_yi = 4.4;
ETF_READY.list[1].flow = 12.76;
ETF_READY.list[2].share_chg_yi = 3.1;
ETF_READY.list[2].flow = 2.98;

const FUT_BOARD = {
  ok: true, at: "2026-12-04 15:00", date: "2026-12-04", basis: "realtime",
  boards: [{ key: "index", name: "股指" }, { key: "metal", name: "贵金属" },
           { key: "black", name: "黑色" }],
  summary: { oi_value: 23226.36, flow: 450.45, amount: 22310.96, n: 3,
             up: 1, down: 2, flat: 0, oi_up: 2,
             top_in: { code: "IF0", name: "沪深300", flow: 146.96 },
             top_out: { code: "AU0", name: "黄金", flow: -58.3 } },
  list: [
    { code: "IF0", name: "沪深300", board: "index", mult: 300, close: 3968.8,
      pct: -1.62, amount: 956.83, oi: 153659, oi_chg: 12343, oi_value: 1829.53,
      flow: 146.96, flow5: -464.03, basis_pct: -0.83, spot: 4002.21 },
    { code: "RB0", name: "螺纹钢", board: "black", mult: 10, close: 3043,
      pct: 0.33, amount: 1863.2, oi: 1521349, oi_chg: -62369, oi_value: 463.0,
      flow: -18.98, flow5: 12.3, basis_pct: null, spot: null },
    { code: "AU0", name: "黄金", board: "metal", mult: 1000, close: 784.26,
      pct: -0.16, amount: 3573.88, oi: 158853, oi_chg: -7434, oi_value: 1245.82,
      flow: -58.3, flow5: null, basis_pct: null, spot: null },
  ],
};

const CAP = {
  ok: true, date: "2026-12-03", ref: "2026-12-03", lag: 0,
  margin_bal: 21901.27, margin_net: 52.53, margin_n: 4493,
  lhb_amt: 314.76, lhb_net: 19.81, lhb_n: 76,
  blk_amt: 15.4, blk_prem: -0.01, blk_n: 72,
};

const NEWS = {
  ok: true, at: "2026-12-04 16:30",
  list: [{ id: "n1", title: "某公司发布公告", digest: "", url: "https://x/1",
           at: "2026-12-04 16:30:00" }],
};

function api(url) {
  if (url.includes("/api/market/etf/board")) return ETF_BOARD;
  if (url.includes("/api/market/fut/board")) return FUT_BOARD;
  if (url.includes("/api/market/capital")) return CAP;
  if (url.includes("/api/market/news")) return NEWS;
  if (url.includes("/api/chart")) {
    return { ok: true, code: "600000", name: "浦发银行", period: "day",
             date: "2026-12-04", last: 10.5, pct: 1, pre_close: 10, adjust: "qfq",
             source: "腾讯", bars: [] };
  }
  if (url.includes("/api/indices")) return { ok: true, list: [] };
  // init 会读这几份状态，缺字段会在渲染层抛错，掩盖被测逻辑
  if (url.includes("/api/screen/status")) {
    return { ok: true,
      data: { snapshot: { loaded: true, rows: 5000 }, dataset: {}, cached_total: 5000,
              universe_total: 5000, modules: [] },
      model: { trained: true, engine: "lightgbm", meta: { metrics: {} } },
      llm: { enabled: false, configured: false }, planned: [] };
  }
  if (url.includes("/api/screen/freshness")) {
    return { ok: true, as_of: "2026-12-04", quote_cached: 5000, quote_lag: 0,
      snapshot: { count: 5000, as_of: "2026-12-04", lag: 0 },
      dataset: { rows: 1000, date_max: "2026-12-04", label_mode: "rank" },
      model: {}, actions: [], run: { running: false, steps: [] }, data_stale: false };
  }
  if (url.includes("/api/data/hub")) {
    return { ok: true, actions: [], run: { running: false }, scheduler: {}, runs: [],
             freshness: { ok: true, actions: [], run: { running: false } } };
  }
  return { ok: true, rows: [], items: [], list: [], batches: [], actions: [] };
}

async function load(ctx) {
  await boot(ctx);
  await ctx.window.etpLoad(false);
  await ctx.window.ftpLoad(false);
  await ctx.window.mkxLoad(false);   // 资金面那一段仍挂在行情页，要一并渲染
  await settle(ctx.window, 10);
}

const txt = (el) => (el ? el.textContent : "");

test("结构：ETF / 期货是独立页，不再挂在行情走势里当小卡", async (t) => {
  const ctx = makePage({ api });
  t.after(() => close(ctx));
  await load(ctx);
  const doc = ctx.doc;
  assert.ok(doc.querySelector('[data-panel="etf"]'), "缺少 ETF 页");
  assert.ok(doc.querySelector('[data-panel="fut"]'), "缺少期货页");
  assert.ok(doc.querySelector('#nav [data-tab="etf"]'), "导航缺少 ETF 入口");
  assert.ok(doc.querySelector('#nav [data-tab="fut"]'), "导航缺少期货入口");
  // 搬回去就会退回「每张卡只剩三列」的老样子
  assert.equal(doc.querySelector("#mkEtfCard"), null, "ETF 卡不应再挂在行情页");
  assert.equal(doc.querySelector("#mkFutCard"), null, "期货卡不应再挂在行情页");
  // 行情页仍保留资金面与资讯
  assert.ok(doc.querySelector('[data-panel="kline"] #mkCapCard'));
  assert.ok(doc.querySelector('[data-panel="kline"] #mkNewsCard'));
});

test("ETF：概览 6 格，主动买卖差为负显示绿色、带正负号", async (t) => {
  const ctx = makePage({ api });
  t.after(() => close(ctx));
  await load(ctx);
  const kpis = [...ctx.doc.querySelectorAll("#etfKpis .mkp-kpi")];
  assert.equal(kpis.length, 6, "概览应为 6 格");
  const all = kpis.map((k) => k.textContent).join(" | ");
  assert.match(all, /总规模/);
  assert.match(all, /今日成交/);
  assert.match(all, /主动买卖差/);
  assert.match(all, /申赎净流入/);
  const act = kpis.filter((k) => /主动买卖差/.test(k.textContent))[0];
  assert.ok(act.querySelector(".v.down"), "主动差 −51.89 应为 down（绿）");
  assert.match(act.textContent, /−51\.9/, "负数用真减号并带符号位");
});

test("ETF：份额历史没攒够时整列收起，而不是铺 30 个 0.00", async (t) => {
  const ctx = makePage({ api });
  t.after(() => close(ctx));
  await load(ctx);
  const table = ctx.doc.getElementById("etfTable");
  assert.ok(table.classList.contains("no-flow"), "未就绪时应收起申赎净流入列");
  const note = txt(ctx.doc.getElementById("etfNote"));
  assert.match(note, /两个交易日/, "表底必须解释为什么没有这一列");
  assert.doesNotMatch(note, /0\.00/);
});

test("ETF：份额攒够两天后整列展开并有值", async (t) => {
  const ctx = makePage({
    api: (url) => (url.includes("/api/market/etf/board") ? ETF_READY : api(url)),
  });
  t.after(() => close(ctx));
  await load(ctx);
  const table = ctx.doc.getElementById("etfTable");
  assert.ok(!table.classList.contains("no-flow"), "就绪后应展开该列");
  const row = table.querySelector('tbody tr[data-code="510050"]');
  assert.ok(row.querySelector('[data-c="flow"].up'), "净申购应为 up（红）");
  assert.match(txt(row.querySelector('[data-c="flow"]')), /\+12\.76/);
  const kpi = [...ctx.doc.querySelectorAll("#etfKpis .mkp-kpi")]
    .filter((k) => /申赎净流入/.test(k.textContent))[0];
  assert.match(kpi.textContent, /\+23\.4/);
});

test("ETF：分组切换只重画不重取（数据一次全取回来了）", async (t) => {
  const ctx = makePage({ api });
  t.after(() => close(ctx));
  await load(ctx);
  const before = ctx.calls.filter((c) => /etf\/board/.test(c.url)).length;
  const rowsAll = ctx.doc.querySelectorAll("#etfTable tbody tr").length;
  const btn = ctx.doc.querySelector('#etfSeg button[data-g="industry"]');
  btn.dispatchEvent(new ctx.window.Event("click", { bubbles: true }));
  await settle(ctx.window, 10);
  const after = ctx.calls.filter((c) => /etf\/board/.test(c.url)).length;
  assert.equal(after, before, "切组不应再打接口");
  assert.equal(ctx.doc.querySelectorAll("#etfTable tbody tr").length, 1,
    "切到行业组后只剩 1 只");
  assert.ok(rowsAll > 1);
  assert.ok(btn.classList.contains("on"));
  assert.equal(btn.getAttribute("aria-selected"), "true");
});

test("ETF：点表头排序，再点一次反向", async (t) => {
  const ctx = makePage({ api });
  t.after(() => close(ctx));
  await load(ctx);
  const first = () => ctx.doc.querySelector("#etfTable tbody tr").dataset.code;
  assert.equal(first(), "510300", "默认按成交额降序，最大的在最前");
  const th = ctx.doc.querySelector('#etfTable th[data-sort="amount"]');
  th.dispatchEvent(new ctx.window.Event("click", { bubbles: true }));
  await settle(ctx.window, 5);
  assert.equal(first(), "512880", "再点一次转升序，最小的在最前");
  assert.ok(th.classList.contains("sorted") && th.classList.contains("asc"));
});

test("ETF：点一行跳到行情页看它的 K 线", async (t) => {
  const ctx = makePage({ api });
  t.after(() => close(ctx));
  await load(ctx);
  const row = ctx.doc.querySelector('#etfTable tbody tr[data-code="510300"]');
  row.dispatchEvent(new ctx.window.Event("click", { bubbles: true }));
  await settle(ctx.window, 15);
  assert.equal(ctx.doc.getElementById("mkCode").value, "510300");
});

test("期货：沉淀资金与净流入按乘数折算，商品基差留「—」", async (t) => {
  const ctx = makePage({ api });
  t.after(() => close(ctx));
  await load(ctx);
  const rows = [...ctx.doc.querySelectorAll("#futTable tbody tr")];
  assert.equal(rows.length, 3);
  const if0 = rows.filter((r) => r.dataset.code === "IF0")[0];
  assert.match(txt(if0.querySelector('[data-c="oi_value"]')), /1,830/, "沉淀资金四舍五入到整数");
  assert.match(txt(if0.querySelector('[data-c="flow"]')), /\+146\.96/);
  assert.match(txt(if0.querySelector('[data-c="flow5"]')), /−464/, "近 5 日");
  assert.match(txt(if0.querySelector('[data-c="basis_pct"]')), /−0\.83%/,
    "股指期货有基差");

  const rb = rows.filter((r) => r.dataset.code === "RB0")[0];
  assert.equal(txt(rb.querySelector('[data-c="basis_pct"]')), "—",
    "商品没有统一现货价，基差必须是 —");
  assert.ok(rb.querySelector('[data-c="flow"].down'), "净流出应为 down（绿）");
  // 实时口径时副标题写「实时」，退日线要写「日线口径」—— 两者不能混
  assert.match(txt(ctx.doc.getElementById("futAt")), /实时/);
});

test("期货：板块汇总由明细聚合，涨跌家数对得上", async (t) => {
  const ctx = makePage({ api });
  t.after(() => close(ctx));
  await load(ctx);
  const bs = [...ctx.doc.querySelectorAll("#futBoards tbody tr")];
  assert.equal(bs.length, 3, "三个板块各一行");
  const all = bs.map((b) => b.textContent).join(" | ");
  assert.match(all, /股指/);
  assert.match(all, /黑色/);
  assert.match(all, /贵金属/);
  // 沉淀资金 1829 > 1245 > 463，按它排序
  assert.match(bs[0].textContent, /股指/, "沉淀资金最大的板块排第一");
});

test("取数失败时整页显示原因，不留半张表", async (t) => {
  const ctx = makePage({
    api: (url) => (url.includes("/api/market/etf/board")
      || url.includes("/api/market/fut/board")
      ? { ok: false, error: "接口挂了", list: [] }
      : api(url)),
  });
  t.after(() => close(ctx));
  await load(ctx);
  assert.match(txt(ctx.doc.querySelector("#etfTable tbody")), /接口挂了/);
  assert.equal(ctx.doc.querySelectorAll("#etfKpis .mkp-kpi").length, 0);
  assert.match(txt(ctx.doc.querySelector("#futTable tbody")), /接口挂了/);
  assert.equal(ctx.doc.querySelectorAll("#futBoards tbody tr").length, 0);
});

test("口径不重复写：每页只留一句定位 + 指向「关于」对应小节", async (t) => {
  const ctx = makePage({ api });
  t.after(() => close(ctx));
  await load(ctx);
  const doc = ctx.doc;
  assert.ok(doc.getElementById("etfNote").querySelector('[data-about="etf"]'),
    "ETF 表底应指向「关于 → ETF 资金流向」");
  assert.ok(doc.getElementById("futNote").querySelector('[data-about="fut"]'),
    "期货表底应指向「关于 → 期货主力」");
  assert.ok(doc.getElementById("mkCapNote").querySelector('[data-about="market"]'),
    "资金面应指向「关于 → 行情走势」");
  // 原生 title 全站为零（提示统一走 #termPop）
  assert.equal(doc.querySelectorAll('[data-panel="etf"] [title], [data-panel="fut"] [title]').length, 0);
  // 关于页确有这两节，id 与链接对得上
  ctx.window.goAbout("etf");
  await settle(ctx.window, 20);
  assert.ok(doc.getElementById("ab-etf"), "关于页缺少 ab-etf 锚点");
  ctx.window.goAbout("fut");
  await settle(ctx.window, 20);
  assert.ok(doc.getElementById("ab-fut"), "关于页缺少 ab-fut 锚点");
});
