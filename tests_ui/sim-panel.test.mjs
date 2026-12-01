/**
 * 模拟账户面板：结构与列对齐的回归测试。
 *
 * 这里守的是「前端有没有把后端给的东西画出来」——正是用户提出的那个问题。
 * 表头列数与每行单元格数必须一致，否则状态会错位到「目标权重」那一列，
 * 页面上看起来像数据错乱，但接口返回完全正确，很难从日志发现。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { makePage, close } from "./helpers.mjs";

const ACCOUNT = {
  id: 3, name: "主力账户", status: "active", auto_mode: "hybrid",
  initial_capital: 1000000, cash: 132174.59, total: 493683.41,
  params: { mode: "equal", topk: 6, max_w: 0.2, cash_floor: 0.03 },
  style: { cap: "small", pe_band: "low", hold: 5, no_industry: [], prefer_industry: [] },
  guards: { first_build: true, full_exit: true },
};

const OVERVIEW = {
  ok: true,
  as_of: "2026-11-30",
  accounts: [ACCOUNT, { ...ACCOUNT, id: 4, name: "小盘账户", auto_mode: "manual" }],
  current: ACCOUNT,
  positions: [
    { code: "600000", name: "浦发银行", qty: 500, cost: 10.1151, price: 10.5,
      mv: 5250, pnl: 192.45, pnl_pct: 3.8, weight: 1.06 },
    { code: "000001", name: "平安银行", qty: 300, cost: 11.2, price: 11.0,
      mv: 3300, pnl: -60, pnl_pct: -1.8, weight: 0.67 },
  ],
  pending: [
    { id: 11, as_of: "2026-11-30", code: "300750", name: "宁德时代", side: "buy",
      qty: 100, ref_price: 200, status: "pending_confirm", need_human: 1,
      human_reason: "单笔金额占账户 4.1%，低于阈值；空仓首次建仓需要人工确认" },
  ],
  orders: [
    { id: 11, as_of: "2026-11-30", created: "2026-11-30 18:12", code: "300750",
      name: "宁德时代", side: "buy", qty: 100, ref_price: 200,
      status: "pending_confirm", need_human: 1, reason: "模型排名 #1" },
    { id: 10, as_of: "2026-11-27", created: "2026-11-27 18:12", code: "600000",
      name: "浦发银行", side: "buy", qty: 500, ref_price: 10.1, fill_price: 10.1151,
      fee: 5.42, status: "filled", need_human: 0, reason: "模型排名 #3" },
  ],
  fills: [
    { date: "2026-11-28", code: "600000", side: "buy", qty: 500, price: 10.1151,
      amount: 5057.55, fee: 5.42 },
  ],
  nav: [
    { date: "2026-11-24", nav: 1.0, bench_nav: 1.0, total: 1000000, cash: 1000000, mv: 0 },
    { date: "2026-11-27", nav: 1.012, bench_nav: 1.004, total: 1012000, cash: 900000, mv: 112000 },
    { date: "2026-11-30", nav: 0.9874, bench_nav: 1.0196, total: 987400, cash: 132174, mv: 855226 },
  ],
  decisions: [
    { id: 9, as_of: "2026-11-30", kind: "match", at: "2026-11-30 18:20",
      payload: { filled: 2, expired: 1, cash: 132174.59,
                 orders: [{ code: "600000", side: "buy", qty: 500, price: 10.1151 },
                          { code: "000001", side: "buy", qty: 300, price: 11.2 }],
                 skipped: [{ code: "600519", why: "可用现金不足一手" }] } },
    { id: 8, as_of: "2026-11-30", kind: "plan", at: "2026-11-30 18:12",
      payload: {
        picks: [
          { code: "300750", name: "宁德时代", score: 0.1323, rank: 1, w: 9.7, industry: "电力设备" },
          { code: "600000", name: "浦发银行", score: 0.127, rank: 2, w: 8.1, industry: "银行" },
        ],
        orders: [
          { code: "300750", side: "buy", qty: 100, status: "pending_confirm", need_human: 1 },
          { code: "600000", side: "buy", qty: 500, status: "filled", need_human: 0 },
        ],
        target: { capital: 1000000, invested: 925928, cash_left: 73378, turnover: 46.3, fee: 694 },
        style_dropped: { "行业禁配": 12, "市值档": 340 },
        score_gap: 0.0053, auto_mode: "hybrid",
      } },
  ],
  labels: {
    auto_modes: { auto: "全自动", hybrid: "混合（命中阈值抛给人）", manual: "全部人工确认" },
    states: { pending_confirm: "待确认", approved: "已批准", filled: "已成交",
              rejected: "已否决", cancelled: "已撤销", expired: "未成交过期" },
    cap: { all: "不限", small: "小盘（<80亿）" }, pe: { all: "不限", low: "低估值（PE<20）" },
    cap_bands: ["all", "small"], pe_bands: ["all", "low"],
    params: { mode: "equal", topk: 10, max_w: 0.1, cash_floor: 0.03 },
    style: { cap: "all", pe_band: "all", hold: 10 },
    guards: { first_build: true, full_exit: true },
  },
};

function apiFor(url) {
  if (url.includes("/api/sim/overview")) return OVERVIEW;
  return { ok: true };
}

/** 表格每行的单元格数（含 th 表头） */
function cellCounts(table) {
  const head = table.querySelectorAll("thead tr th").length;
  const rows = [...table.querySelectorAll("tbody tr")].map((tr) => tr.children.length);
  return { head, rows };
}

test("模拟账户：面板能加载并画出 KPI / 持仓 / 委托 / 决策", async () => {
  const ctx = makePage({ api: apiFor });
  try {
    await ctx.window.simLoad(3);
    const d = ctx.window.document;
    assert.equal(d.querySelectorAll("#simKpis .kpi").length, 4, "四张 KPI 卡");
    assert.equal(d.querySelectorAll("#simPosBody tr").length, 2, "持仓 2 行");
    assert.equal(d.querySelectorAll("#simOrdBody tr").length, 2, "委托 2 行");
    assert.ok(d.querySelectorAll("#simDecBody tr").length >= 2, "决策至少画出候选");
    // 账户下拉要有两个账户，且当前选中 3
    const sel = d.querySelector("#simAcc");
    assert.equal(sel.querySelectorAll("option").length, 2, "账户下拉 2 个选项");
    assert.equal(sel.value, "3", "默认选中传入的账户");
  } finally {
    close(ctx);
  }
});

test("模拟账户：决策表每行单元格数必须等于表头列数", async () => {
  const ctx = makePage({ api: apiFor });
  try {
    await ctx.window.simLoad(3);
    const d = ctx.window.document;
    const tables = [...d.querySelectorAll('[data-panel="target"] table')];
    assert.ok(tables.length >= 3, "目标持仓面板应有持仓/决策/委托三张表");
    for (const t of tables) {
      const { head, rows } = cellCounts(t);
      for (const n of rows) {
        assert.equal(n, head,
          "表格 " + (t.querySelector("thead tr").textContent.trim().slice(0, 20)) +
          " 有 " + head + " 列，但某行只有 " + n + " 个单元格");
      }
    }
  } finally {
    close(ctx);
  }
});

test("模拟账户：有选股决策时摘要带目标权重与撮合回报", async () => {
  const ctx = makePage({ api: apiFor });
  try {
    await ctx.window.simLoad(3);
    const d = ctx.window.document;
    const sum = d.querySelector("#simDecSum").textContent;
    assert.match(sum, /信号日/, "摘要应显示信号日");
    assert.match(sum, /46\.3/, "摘要应显示换手率");
    assert.match(sum, /成交/, "摘要应带上撮合回报（否则刚点完撮合看不到结果）");
    const first = d.querySelector("#simDecBody tr");
    assert.match(first.textContent, /9\.7%/, "目标权重列应显示 9.7%");
  } finally {
    close(ctx);
  }
});

test("模拟账户：待确认卡片在 hybrid 模式且有挂起单时可见", async () => {
  const ctx = makePage({ api: apiFor });
  try {
    await ctx.window.simLoad(3);
    const d = ctx.window.document;
    const card = d.querySelector("#simPendCard");
    assert.ok(card, "待确认卡片存在");
    assert.notEqual(card.style.display, "none", "有 pending 时不应隐藏");
    assert.equal(d.querySelectorAll("#simPendBody tr").length, 1, "待确认 1 行");
    // 理由要全展开（闸门可能命中多条，截断会让人只看第一条就批准）
    assert.match(d.querySelector("#simPendBody").textContent, /空仓首次建仓/);
  } finally {
    close(ctx);
  }
});
