/**
 * 模拟账户面板：结构与列对齐的回归测试。
 *
 * 这里守的是「前端有没有把后端给的东西画出来」——正是用户提出的那个问题。
 * 表头列数与每行单元格数必须一致，否则状态会错位到「目标权重」那一列，
 * 页面上看起来像数据错乱，但接口返回完全正确，很难从日志发现。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { makePage, close, settle } from "./helpers.mjs";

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
  // 自主运行状态与今日风控出场。后端 overview 里一并返回，页面顶部那条状态条
  // 和「今日风控出场」表卡都靠它，不额外串一个请求。
  auto: {
    ok: true, id: 3, name: "主力账户", enabled: true, auto_mode: "hybrid",
    in_session: true, phase: "am",
    why: "持有期未到：距上次调仓 1 天，还差 13 天（按自然日折算）；盘中仍会按止损/止盈出场",
    due: false, due_why: "持有期未到：距上次调仓 1 天，还差 13 天（按自然日折算）",
    params: { risk_auto: true, stop_loss: 8, take_profit: 20, trail: 6,
              review_daily: true, t0_auto: true, source: "self" },
    llm: { check: false, positions: false, t0: false, deep: true, watch: true },
    today: { orders: 11, risk: 2, t0: 1, risk_items: [] },
  },
  risk: [
    { id: 31, as_of: "2026-11-30", code: "600519", name: "贵州茅台", side: "sell",
      qty: 100, ref_price: 1500, fill_price: 1498.2, status: "filled", source: "risk",
      reason: "风控出场：止损：现价 1498.20 较成本 1650.00 跌 -9.2%（阈值 -8.0%）" },
    { id: 32, as_of: "2026-11-30", code: "000001", name: "平安银行", side: "sell",
      qty: 300, ref_price: 11.0, fill_price: 10.9, status: "filled", source: "risk",
      reason: "风控出场：移动止盈：持仓期最高 12.60（曾 +12.5%），现价回落 -13.5%" },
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
    assert.ok(tables.length >= 3, "模拟账户面板应有持仓/决策/委托三张表");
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

/* ---------------- AI 复核（下单复核 / 持仓复查 / 做T） ---------------- */

test("模拟账户：AI 三个开关能回填，且提交时带嵌套 llm 而不是被拍平", async () => {
  const acc = JSON.parse(JSON.stringify(ACCOUNT));
  acc.params.llm = { check: true, positions: false, t0: true, deep: false };
  const ov = { ...JSON.parse(JSON.stringify(OVERVIEW)), current: acc, accounts: [acc] };
  const ctx = makePage({ api: (u) => (u.includes("/api/sim/overview") ? ov : { ok: true }) });
  try {
    await ctx.window.simLoad(3);
    const d = ctx.window.document;
    assert.equal(d.querySelector("#simLlmCheck").checked, true, "下单复核应回显勾选");
    assert.equal(d.querySelector("#simLlmPos").checked, false, "持仓复查应回显未勾选");
    assert.equal(d.querySelector("#simLlmT0").checked, true, "做T建议应回显勾选");
    assert.equal(d.querySelector("#simLlmDeep").checked, false, "深度体检应回显未勾选");
    // 后端对 params.llm 做二级合并，所以前端必须一直传三个键；
    // 漏传会让「只改一个开关」把另外两个重置成默认（关闭）。
    // 这里逐个取值比较而不是 deepEqual：jsdom 里造出来的对象跟 Node 不是同一个
    // realm，原型不同会让 deepStrictEqual 在值完全相同时也判失败。
    const llm = ctx.window.simFormNums().params.llm;
    assert.equal(typeof llm, "object", "params.llm 必须是嵌套对象，不能被拍平成 params.llm_check");
    assert.deepEqual([llm.check, llm.positions, llm.t0, llm.deep],
      [true, false, true, false], "四个开关要各自带上自己的值");
    // watch（盘中持仓复查）是后加的第五个开关。数量断言存在的意义是防止「拍平成
    // params.llm_check」，不是钉死数量 —— 所以这里连着 watch 一起数。
    assert.equal(Object.keys(llm).length, 5,
      "只该有 check/positions/t0/deep/watch 五个键");
  } finally {
    close(ctx);
  }
});

test("模拟账户：持仓复查结果画成一行一只，且清仓/减仓有区分", async () => {
  const ctx = makePage({ api: apiFor });
  try {
    ctx.window.simAiRender("positions", {
      ok: true, model: "deepseek-v4-flash",
      items: {
        "600000": { action: "hold", reason: "银行权重 1.1%，低于行业上限，无需动" },
        "000001": { action: "trim", reason: "同行业已占 9.8%，接近上限", trigger: "行业集中度" },
        "300750": { action: "exit", reason: "跌破成本 8%，且模型排名掉出前 20" },
      },
    });
    const d = ctx.window.document;
    const rows = d.querySelectorAll("#simAiSum .sim-ai-row");
    assert.equal(rows.length, 3, "三只票三行");
    const txt = d.querySelector("#simAiSum").textContent;
    assert.match(txt, /持仓复查/, "标题要说明只出建议、不会自动下单");
    assert.match(txt, /持有/, "hold 显示持有");
    assert.match(txt, /减仓/, "trim 显示减仓");
    assert.match(txt, /清掉/, "exit 显示清掉");
    assert.match(txt, /行业集中度/, "触发原因要带上");
  } finally {
    close(ctx);
  }
});

test("模拟账户：做T建议只对 action=t0 的票给价位，且显示可卖股数", async () => {
  const ctx = makePage({ api: apiFor });
  try {
    ctx.window.simAiRender("t0", {
      ok: true,
      items: {
        "600000": { action: "t0", sell_above: 10.86, buy_below: 10.62, avail: 500,
                    reason: "早盘冲高到日内高点附近" },
        "000001": { action: "none", reason: "振幅 1.2%，做T空间不够覆盖成本" },
      },
    });
    const d = ctx.window.document;
    const rows = [...d.querySelectorAll("#simAiSum .sim-ai-row")];
    assert.equal(rows.length, 2);
    assert.match(rows[0].textContent, /可做 T/);
    assert.match(rows[0].textContent, /10\.86/, "卖价");
    assert.match(rows[0].textContent, /10\.62/, "买价");
    assert.match(rows[0].textContent, /500/, "可卖股数（T+1 现算，不是持仓总量）");
    assert.match(rows[1].textContent, /不动/, "不该做T的票不能显示价位");
    assert.doesNotMatch(rows[1].textContent, /卖 ≥/, "不动就不给价位");
  } finally {
    close(ctx);
  }
});

test("模拟账户：决策摘要带上 AI 复核只数与建议不买数", async () => {
  const ov = JSON.parse(JSON.stringify(OVERVIEW));
  const plan = ov.decisions.find((x) => x.kind === "plan");
  plan.payload.llm = {
    ok: true, model: "deepseek-v4-flash",
    items: { "300750": { verdict: "keep", reason: "排名第 1，仓位仅 4%" },
             "600000": { verdict: "drop", reason: "银行行业已占 10%，敞口叠加" } },
  };
  const ctx = makePage({ api: (u) => (u.includes("/api/sim/overview") ? ov : { ok: true }) });
  try {
    await ctx.window.simLoad(3);
    const sum = ctx.window.document.querySelector("#simDecSum").textContent;
    // 不写「通过 2 只」——只判断边界票，说「全部通过」会让人误以为全量复核过
    assert.match(sum, /AI 复核/, "摘要要有 AI 复核结论");
    assert.match(sum, /建议不买/, "要显示被否掉的只数");
    assert.match(sum, /已转待确认/, "否掉不等于删单，要说清去了哪");
  } finally {
    close(ctx);
  }
});

test("模拟账户：AI 复核失败时摘要给出原因而不是静默", async () => {
  const ov = JSON.parse(JSON.stringify(OVERVIEW));
  const plan = ov.decisions.find((x) => x.kind === "plan");
  plan.payload.llm = { ok: false, error: "TimeoutError: 90s" };
  const ctx = makePage({ api: (u) => (u.includes("/api/sim/overview") ? ov : { ok: true }) });
  try {
    await ctx.window.simLoad(3);
    const sum = ctx.window.document.querySelector("#simDecSum").textContent;
    assert.match(sum, /AI 复核未完成/, "失败要说出来，否则委托少了会被当成模型没选中");
    assert.match(sum, /TimeoutError/, "带上错误类型方便定位");
  } finally {
    close(ctx);
  }
});


/* ---------------- 盘中执行：做T 配对 / 深度体检 ---------------- */

const T0 = {
  ok: true, date: "2026-12-01", count: 2, closed: 1, open: 0, unpaired: 1, pnl: 46.8,
  items: [
    { id: 2, date: "2026-12-01", code: "600000", name: "浦发银行", qty: 300,
      sell_px: 11.2, buy_px: 11.05, pnl: 41.6, status: "closed",
      note: "现价 11.05 低于卖出价 1%" },
    { id: 1, date: "2026-12-01", code: "000001", name: "平安银行", qty: 200,
      sell_px: 11.5, buy_px: 0, pnl: 0, status: "unpaired",
      note: "收盘仍未买回，等同减仓 200 股" },
  ],
};

const DEEP = {
  at: "2026-12-01 15:40:00",
  items: {
    "600000": { name: "浦发银行", stance: "negative", confidence: 75,
      key_assumption: "净息差企稳", invalidation: "净息差再降 10bp",
      weight: 1.06, report_id: 88 },
    "000001": { name: "平安银行", stance: "negative", confidence: 40,
      key_assumption: "零售不良见顶", invalidation: "不良率上行", weight: 0.67 },
    "300750": { name: "宁德时代", stance: "positive", confidence: 80,
      key_assumption: "储能订单放量", invalidation: "碳酸锂反弹", weight: 2.1 },
  },
  failed: [{ code: "600519", why: "分析超时" }],
};

/* 点按钮的用例必须先跑 init（绑定是在 init 里注册的），而 init 会串好几个
   别的接口：股票池要求 items/count、选股要求 rows。给一个空壳兜底，
   否则 renderPool 拿到 {ok:true} 就 .map 崩掉，报的错跟被测逻辑毫无关系。 */
const BLANK = { ok: true, items: [], rows: [], count: 0, codes: [] };

function ovWith(extra) {
  return { ...JSON.parse(JSON.stringify(OVERVIEW)), ...extra };
}

test("模拟账户：做T 配对表画全 9 列，汇总区分已买回/未买回", async () => {
  const ov = ovWith({ t0: T0 });
  const ctx = makePage({ api: (u) => (u.includes("/api/sim/overview") ? ov : { ok: true }) });
  try {
    await ctx.window.simLoad(3);
    const d = ctx.window.document;
    const rows = [...d.querySelectorAll("#simT0Body tr")];
    assert.equal(rows.length, 2, "两笔做T 各一行");
    const head = d.querySelectorAll('[data-panel="target"] table')
      .length; // 只是确保表存在
    assert.ok(head >= 5, "面板里现在应有 5 张表（含做T 与体检）");
    const t0Table = d.querySelector("#simT0Body").closest("table");
    assert.equal(t0Table.querySelectorAll("thead th").length, 9, "做T 表头 9 列");
    for (const tr of rows) assert.equal(tr.children.length, 9, "做T 每行也 9 个单元格");
    // 已买回的显示盈亏，未买回的不能显示成「0.00%」（会读成「白做一轮」）
    assert.match(rows[0].textContent, /41\.6|\+/, "已买回行显示配对盈亏");
    assert.match(rows[1].textContent, /未买回/, "未买回行状态文案要直说");
    const sum = d.querySelector("#simT0Sum").textContent;
    assert.match(sum, /2/, "汇总显示今日轮数");
    assert.match(sum, /待买回/, "汇总显示待买回数量");
  } finally {
    close(ctx);
  }
});

test("模拟账户：做T 开关状态写在标题上（未开启 / 盘中自动）", async () => {
  const off = ovWith({ t0: T0 });
  const ctx = makePage({ api: (u) => (u.includes("/api/sim/overview") ? off : { ok: true }) });
  try {
    await ctx.window.simLoad(3);
    assert.match(ctx.window.document.querySelector("#simT0Pill").textContent, /未开启/,
      "默认关着时标题要说清楚，否则用户以为它会自己动仓");
  } finally {
    close(ctx);
  }
  const acc = JSON.parse(JSON.stringify(ACCOUNT));
  acc.params.t0_auto = true;
  const on = ovWith({ t0: T0, current: acc, accounts: [acc] });
  const ctx2 = makePage({ api: (u) => (u.includes("/api/sim/overview") ? on : { ok: true }) });
  try {
    await ctx2.window.simLoad(3);
    assert.match(ctx2.window.document.querySelector("#simT0Pill").textContent, /盘中自动/,
      "开启后要变成盘中自动");
  } finally {
    close(ctx2);
  }
});

test("模拟账户：深度体检表画全 8 列，「次日清仓」只给负面且置信度 ≥60 的", async () => {
  const ov = ovWith({ deep: DEEP });
  const ctx = makePage({ api: (u) => (u.includes("/api/sim/overview") ? ov : { ok: true }) });
  try {
    await ctx.window.simLoad(3);
    const d = ctx.window.document;
    const table = d.querySelector("#simDeepBody").closest("table");
    assert.equal(table.querySelectorAll("thead th").length, 8, "体检表头 8 列");
    const rows = [...d.querySelectorAll("#simDeepBody tr")];
    assert.equal(rows.length, 3, "三只票各一行");
    for (const tr of rows) assert.equal(tr.children.length, 8, "体检每行也 8 个单元格");
    // 按代码取行，不能按位置：JS 对象的整数型键会被引擎排到前面，
    // "600000"/"300750" 是整数键而 "000001" 不是，顺序跟后端给的完全不一样。
    const byCode = {};
    for (const tr of rows) byCode[tr.children[0].textContent.trim()] = tr.textContent;
    assert.match(byCode["600000"], /偏空/);
    assert.match(byCode["600000"], /次日清仓/,
      "负面 + 置信度 75 → 次日会补清仓卖单，页面必须提前说出来");
    assert.match(byCode["000001"], /偏空/);
    assert.doesNotMatch(byCode["000001"], /次日清仓/,
      "置信度只有 40 不会清仓，标上「次日清仓」就是骗人");
    assert.match(byCode["300750"], /偏多/);
    assert.doesNotMatch(byCode["300750"], /次日清仓/);
    // 体检时间与失败数都要露出来：静默少检几只，用户会以为全检过了
    assert.match(d.querySelector("#simDeepAt").textContent, /2026-12-01/);
    assert.match(d.querySelector("#simDeepAt").textContent, /1 只失败/);
  } finally {
    close(ctx);
  }
});

test("模拟账户：候选来源与做T 参数能回填，保存时带进 params", async () => {
  const acc = JSON.parse(JSON.stringify(ACCOUNT));
  acc.params = { ...acc.params, source: "rank", t0_auto: true, t0_ratio: 0.5,
    t0_rounds: 2, t0_min_range: 2.5, t0_gain: 1.2 };
  const ov = ovWith({ current: acc, accounts: [acc] });
  const ctx = makePage({ api: (u) => (u.includes("/api/sim/overview") ? ov : { ok: true }) });
  try {
    await ctx.window.simLoad(3);
    const d = ctx.window.document;
    assert.equal(d.querySelector("#simSource").value, "rank", "候选来源回填");
    assert.equal(d.querySelector("#simT0Auto").checked, true, "自动做T 回填");
    assert.equal(d.querySelector("#simT0Ratio").value, "50", "比例按百分数回填");
    assert.equal(d.querySelector("#simT0Rounds").value, "2");
    assert.equal(d.querySelector("#simT0Range").value, "2.5");
    assert.equal(d.querySelector("#simT0Gain").value, "1.2");
    const p = ctx.window.simFormNums().params;
    assert.equal(p.source, "rank", "source 要提交");
    assert.equal(p.t0_auto, true, "t0_auto 要提交");
    assert.equal(p.t0_ratio, 0.5, "百分数要换算回小数");
    assert.equal(p.t0_rounds, 2);
    // 前端夹取必须与后端 _clamp_params 一致：页面能被绕过，接口不能
    d.querySelector("#simT0Ratio").value = "90";
    assert.equal(ctx.window.simFormNums().params.t0_ratio, 0.5, "比例上限夹到 50%");
    d.querySelector("#simT0Rounds").value = "9";
    assert.equal(ctx.window.simFormNums().params.t0_rounds, 3, "轮数上限夹到 3");
  } finally {
    close(ctx);
  }
});
test("模拟账户：「跑一轮盘中」打到 /api/sim/intraday，并把三件事分别报出来", async () => {
  const ov = ovWith({});
  const ctx = makePage({
    api: (u) => {
      if (u.includes("/api/sim/intraday")) {
        return { ok: true, matched: 1, sold: [{ code: "600000", qty: 300 }],
                 bought: [{ code: "600000", qty: 300 }], note: "" };
      }
      if (u.includes("/api/sim/overview")) return ov;
      return BLANK;
    },
  });
  try {
    // 不跑 init：init 会串股票池/选股状态/选股复核等一串接口，
    // 每个都要求特定的返回形状，桩件稍不全就在无关的地方崩。
    // 这里直调按钮的 handler，测的是「点它会发生什么」本身。
    await ctx.window.simLoad(3);
    const btn = ctx.window.document.querySelector("#btnSimIntraday");
    assert.ok(btn, "面板头部必须有「跑一轮盘中」按钮");
    await ctx.window.simIntraday(btn);
    const hit = ctx.calls.filter((c) => c.url.includes("/api/sim/intraday"));
    assert.equal(hit.length, 1, "必须调一次盘中执行接口");
    assert.match(hit[0].body, /"id":3/, "要带上账户 id，不能空跑全部账户");
    // 报「跑了」等于没报：撮合/卖出/买回要分开说，用户才知道有没有动他的仓
    const t = ctx.window.document.querySelector("#toast");
    const txt = t ? t.textContent : "";
    assert.match(txt, /撮合/, "要报撮合笔数");
    assert.match(txt, /做T卖出/, "要报做T 卖出笔数");
    assert.match(txt, /买回/, "要报买回笔数");
  } finally {
    close(ctx);
  }
});

test("模拟账户：非交易时段点「跑一轮盘中」如实说跳过，不假装成交", async () => {
  const ov = ovWith({});
  const ctx = makePage({
    api: (u) => {
      if (u.includes("/api/sim/intraday")) {
        return { ok: true, skipped: true, note: "非交易时段（post）" };
      }
      if (u.includes("/api/sim/overview")) return ov;
      return BLANK;
    },
  });
  try {
    await ctx.window.simLoad(3);
    await ctx.window.simIntraday(ctx.window.document.querySelector("#btnSimIntraday"));
    const t = ctx.window.document.querySelector("#toast");
    assert.match(t ? t.textContent : "", /非交易时段/,
      "非交易时段必须说清楚，否则用户以为「今天没机会做T」");
  } finally {
    close(ctx);
  }
});

test("模拟账户：「立刻体检」打到 /api/sim/deep，并报出体检只数", async () => {
  const ov = ovWith({});
  const ctx = makePage({
    api: (u) => {
      if (u.includes("/api/sim/deep")) return { ok: true, started: true, n: 2 };
      if (u.includes("/api/sim/overview")) return ov;
      return BLANK;
    },
  });
  try {
    await ctx.window.simLoad(3);
    const btn = ctx.window.document.querySelector("#btnSimDeep");
    assert.ok(btn, "深度体检卡片必须有「立刻体检」按钮");
    await ctx.window.simDeepRun(btn);
    const hit = ctx.calls.filter((c) => c.url.includes("/api/sim/deep"));
    assert.equal(hit.length, 1, "必须调一次深度体检接口");
    const t = ctx.window.document.querySelector("#toast");
    assert.match(t ? t.textContent : "", /2/, "要说体检了几只，只报「已开始」用户不知道该等多久");
  } finally {
    close(ctx);
  }
});

test("模拟账户：空仓时点「立刻体检」不启动后台线程", async () => {
  const ov = ovWith({});
  const ctx = makePage({
    api: (u) => {
      if (u.includes("/api/sim/deep")) {
        return { ok: true, started: false, n: 0, note: "没有持仓，无需体检" };
      }
      if (u.includes("/api/sim/overview")) return ov;
      return BLANK;
    },
  });
  try {
    await ctx.window.simLoad(3);
    await ctx.window.simDeepRun(ctx.window.document.querySelector("#btnSimDeep"));
    const t = ctx.window.document.querySelector("#toast");
    assert.match(t ? t.textContent : "", /没有持仓/, "空仓要直说，不能显示「已开始体检 0 只」");
  } finally {
    close(ctx);
  }
});

/* ---------------- 自主运行（状态条 / 风控 / 手动下单） ---------------- */

test("模拟账户：状态条要同时给出「在跑 / 今天做了什么 / 为什么不动」", async () => {
  const ctx = makePage({ api: apiFor });
  try {
    await ctx.window.simLoad(3);
    const d = ctx.window.document;
    assert.equal(d.querySelector("#simAutoTitle").textContent, "自主运行", "标题是自主运行");
    // 只有绿点是不够的：持仓没变时用户必须能读到原因，否则会以为程序坏了
    assert.match(d.querySelector("#simAutoWhy").textContent, /持有期未到/,
      "原因文字必须常显，不能只有一颗状态灯");
    assert.match(d.querySelector("#simAutoKpi").textContent, /今日委托/,
      "要报今天做了什么");
    assert.match(d.querySelector("#simAutoKpi").textContent, /止损 -8/,
      "要把当前风控阈值摆出来，否则用户不知道它在按什么标准卖");
    assert.ok(d.querySelector("#simAutoDot").classList.contains("on"),
      "盘中且在跑 → 绿灯");
    assert.equal(d.querySelector("#btnSimPause").textContent, "暂停自动", "按钮文案是暂停");
  } finally {
    close(ctx);
  }
});

test("模拟账户：暂停后状态条变灰、按钮变恢复，点一下打 /api/sim/pause", async () => {
  const acc = { ...JSON.parse(JSON.stringify(ACCOUNT)), status: "paused" };
  const ov = { ...JSON.parse(JSON.stringify(OVERVIEW)), current: acc, accounts: [acc] };
  ov.auto = { ...ov.auto, enabled: false, why: "账户已暂停（手动操作仍可用）" };
  const ctx = makePage({
    api: (u) => {
      if (u.includes("/api/sim/pause")) return { ok: true, status: "active", note: "已恢复自动运行" };
      if (u.includes("/api/sim/overview")) return ov;
      return BLANK;
    },
  });
  try {
    await ctx.window.simLoad(3);
    const d = ctx.window.document;
    assert.equal(d.querySelector("#simAutoTitle").textContent, "已暂停");
    assert.ok(d.querySelector("#simAutoDot").classList.contains("off"), "暂停时是灰灯");
    const btn = d.querySelector("#btnSimPause");
    assert.equal(btn.textContent, "恢复自动", "暂停后按钮应变成恢复");
    await ctx.window.simPause(btn);
    const hit = ctx.calls.filter((c) => c.url.includes("/api/sim/pause"));
    assert.equal(hit.length, 1, "必须调一次暂停接口");
    assert.match(String(hit[0].body), /"paused":false/, "已暂停时点击应该是恢复，不是再暂停一次");
  } finally {
    close(ctx);
  }
});

test("模拟账户：今日风控出场单独一张表，理由要全展开", async () => {
  const ctx = makePage({ api: apiFor });
  try {
    await ctx.window.simLoad(3);
    const d = ctx.window.document;
    const card = d.querySelector("#simRiskCard");
    assert.ok(card, "风控出场卡片存在");
    assert.notEqual(card.hidden, true, "有风控卖出时不应隐藏");
    assert.equal(d.querySelectorAll("#simRiskBody tr").length, 2, "两笔风控卖出");
    const txt = d.querySelector("#simRiskBody").textContent;
    assert.match(txt, /止损/, "理由要保留「止损」字样");
    assert.match(txt, /移动止盈/, "理由要保留「移动止盈」字样");
    // 风控是「真的减仓」，不能混进做T 那张表里
    assert.equal(d.querySelectorAll("#simT0Body tr").length, 0,
      "风控卖出不能出现在做T 配对表里");
  } finally {
    close(ctx);
  }
});

test("模拟账户：没有风控卖出时整张卡片隐藏，不留空表", async () => {
  const ov = ovWith({ risk: [] });
  const ctx = makePage({ api: (u) => (u.includes("/api/sim/overview") ? ov : BLANK) });
  try {
    await ctx.window.simLoad(3);
    assert.equal(ctx.window.document.querySelector("#simRiskCard").hidden, true,
      "空表要整张隐藏");
  } finally {
    close(ctx);
  }
});

test("模拟账户：风控参数能回填，保存时带进 params", async () => {
  const acc = JSON.parse(JSON.stringify(ACCOUNT));
  acc.params.risk_auto = true;
  acc.params.review_daily = false;
  acc.params.stop_loss = 6.5;
  acc.params.take_profit = 25;
  acc.params.trail = 4;
  const ov = { ...JSON.parse(JSON.stringify(OVERVIEW)), current: acc, accounts: [acc] };
  const ctx = makePage({ api: (u) => (u.includes("/api/sim/overview") ? ov : { ok: true }) });
  try {
    await ctx.window.simLoad(3);
    const d = ctx.window.document;
    assert.equal(d.querySelector("#simRiskAuto").checked, true, "风控开关回显");
    assert.equal(d.querySelector("#simReviewDaily").checked, false, "复查开关回显");
    assert.equal(Number(d.querySelector("#simStopLoss").value), 6.5, "止损回显");
    assert.equal(Number(d.querySelector("#simTakeProfit").value), 25, "止盈回显");
    assert.equal(Number(d.querySelector("#simTrail").value), 4, "回落回显");
    const p = ctx.window.simFormNums().params;
    assert.deepEqual([p.risk_auto, p.review_daily], [true, false], "两个开关要带上自己的值");
    assert.deepEqual([p.stop_loss, p.take_profit, p.trail], [6.5, 25, 4], "三个阈值要带上自己的值");
  } finally {
    close(ctx);
  }
});

test("模拟账户：老账户没有风控参数时，按「默认开启」回显而不是未勾选", async () => {
  // 后端合并 PARAM_DEFAULT 后 risk_auto 实际是开的；页面若渲染成未勾选，
  // 用户会以为止损没开，点一下保存反而把它关掉。
  const acc = JSON.parse(JSON.stringify(ACCOUNT));   // params 里没有 risk_auto
  const ov = { ...JSON.parse(JSON.stringify(OVERVIEW)), current: acc, accounts: [acc] };
  const ctx = makePage({ api: (u) => (u.includes("/api/sim/overview") ? ov : { ok: true }) });
  try {
    await ctx.window.simLoad(3);
    const d = ctx.window.document;
    assert.equal(d.querySelector("#simRiskAuto").checked, true, "缺键时按开启回显");
    assert.equal(d.querySelector("#simReviewDaily").checked, true, "缺键时按开启回显");
    assert.equal(d.querySelector("#simLlmWatch").checked, true, "盘中持仓复查缺键时按开启回显");
    assert.equal(Number(d.querySelector("#simStopLoss").value), 8, "止损缺键时回显默认 8");
  } finally {
    close(ctx);
  }
});

test("模拟账户：手动下单打 /api/sim/manual，参数按填的原样传", async () => {
  const ctx = makePage({
    api: (u) => {
      if (u.includes("/api/sim/manual")) {
        return { ok: true, filled: true, note: "已按现价 10.500 成交",
                 order: { id: 77, code: "600000", side: "buy", qty: 200 } };
      }
      if (u.includes("/api/sim/overview")) return OVERVIEW;
      return BLANK;
    },
  });
  try {
    await ctx.window.simLoad(3);
    const d = ctx.window.document;
    d.querySelector("#simMCode").value = "600000";
    d.querySelector("#simMSide").value = "buy";
    d.querySelector("#simMQty").value = "200";
    await ctx.window.simManual(d.querySelector("#btnSimManual"));
    const hit = ctx.calls.filter((c) => c.url.includes("/api/sim/manual"));
    assert.equal(hit.length, 1, "必须调一次手动下单接口");
    const body = JSON.parse(String(hit[0].body));
    assert.deepEqual([body.code, body.side, body.qty], ["600000", "buy", 200],
      "代码/方向/股数要原样传，不能被前端改写");
    assert.match(d.querySelector("#toast").textContent, /成交/, "成交要回显");
  } finally {
    close(ctx);
  }
});

test("模拟账户：手动下单在前端就挡住非 6 位代码与非整手，不发请求", async () => {
  const ctx = makePage({ api: apiFor });
  try {
    await ctx.window.simLoad(3);
    const d = ctx.window.document;
    d.querySelector("#simMCode").value = "60005";     // 5 位，补零后会变成 060005
    d.querySelector("#simMQty").value = "100";
    await ctx.window.simManual(d.querySelector("#btnSimManual"));
    assert.equal(ctx.calls.filter((c) => c.url.includes("/api/sim/manual")).length, 0,
      "5 位代码不该发请求");
    assert.match(d.querySelector("#toast").textContent, /6 位/, "要说清楚是位数问题");
    d.querySelector("#simMCode").value = "600000";
    d.querySelector("#simMQty").value = "150";
    await ctx.window.simManual(d.querySelector("#btnSimManual"));
    assert.equal(ctx.calls.filter((c) => c.url.includes("/api/sim/manual")).length, 0,
      "非整手不该发请求");
  } finally {
    close(ctx);
  }
});

test("模拟账户：手动下单被后端拒绝时，原因要显示出来而不是只弹一句失败", async () => {
  const ctx = makePage({
    api: (u) => {
      if (u.includes("/api/sim/manual")) {
        return { ok: false, error: "可卖只有 0 股（当日买入的部分不可卖）" };
      }
      if (u.includes("/api/sim/overview")) return OVERVIEW;
      return BLANK;
    },
  });
  try {
    await ctx.window.simLoad(3);
    const d = ctx.window.document;
    d.querySelector("#simMCode").value = "600000";
    d.querySelector("#simMSide").value = "sell";
    d.querySelector("#simMQty").value = "100";
    await ctx.window.simManual(d.querySelector("#btnSimManual"));
    assert.match(d.querySelector("#toast").textContent, /可卖只有 0 股/,
      "拒绝原因要原样透出");
    assert.match(d.querySelector("#simManualNote").textContent, /可卖/,
      "卡片里也要留一份，不能只靠 toast 一闪而过");
  } finally {
    close(ctx);
  }
});
