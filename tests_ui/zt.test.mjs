/**
 * 涨停板页的渲染回归。
 *
 * 这一页跟候选榜是两套逻辑：候选榜 20~60 日截面，这里 1~3 日情绪。
 * 测试锁的是「页面敢不敢把话说清楚」：
 *  - 六个情绪指标都要有数，缺数据要显示「—」而不是空白；
 *  - 涨停池一列一种结构（连板列只有徽章、板块列只有数字），
 *    缺金额时留空、不写占位字 —— 这是候选榜「表格错乱」踩过的坑；
 *  - 阶段徽章四档配色不串；
 *  - 板块筛选真的会把行数筛下去。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { makePage, close, readSrc } from "./helpers.mjs";

const css = readSrc("web/style.css");
const appjs = readSrc("web/app.js");

const TREND = Array.from({ length: 20 }, (_, i) => ({
  day: "2026-11-" + String(10 + i).padStart(2, "0"),
  zt: 40 + i * 4, zb: 30 - i, dt: 20 - i,
  seal: 60 + i,
}));

// 120 日长曲线：形状不重要，测的是「三条线都画出来了、点数对得上」。
const HIST = {
  days: Array.from({ length: 120 }, (_, i) => "2026-06-" + String(i % 28 + 1).padStart(2, "0")),
  zt: Array.from({ length: 120 }, (_, i) => 40 + (i % 50)),
  dt: Array.from({ length: 120 }, (_, i) => 10 + (i % 20)),
  promote: Array.from({ length: 120 }, (_, i) => (i === 0 ? null : 12 + (i % 25))),
  promote_avg: 19.4,
};

const DATA = {
  ok: true, day: "2026-12-08", prev_day: "2026-12-07", at: "2026-12-09 09:03",
  mood: {
    zt: 123, zb: 32, dt: 13, touch: 155, seal: 79.4, max_board: 4,
    promote: 23.0, prev_zt: 61, promoted: 14, y_avg: 2.79, y_up: 44, y_down: 17,
    phase: "climax", phase_text: "高潮", percentile: 92, seq_n: 250,
  },
  ladder: [{ board: 1, n: 109 }, { board: 2, n: 10 }, { board: 3, n: 3 }, { board: 4, n: 1 }],
  list: [
    // 位置 100（高位加速）、封单 3.2 亿且占流通 0.9%
    { code: "002268", name: "电科网安", industry: "计算机", board: 4, pct: 10.0,
      amount: 3127411019.62, turnover: 19.2554, sector_zt: 5, is_lead: true, is_st: false,
      pos20: 100, amp20: 65.5, seal_amt: 3.2, seal_ratio: 0.9, limit_up: 22.47 },
    // 位置 86（中段）、封单 200 万（小到要用「万」显示）
    { code: "002855", name: "捷荣技术", industry: "电子", board: 3, pct: 9.99,
      amount: 812000000, turnover: 8.1, sector_zt: 12, is_lead: true, is_st: false,
      pos20: 86, amp20: 31.2, seal_amt: 0.02, seal_ratio: null, limit_up: 12.3 },
    // 缺成交额 / 缺换手 / 缺位置 / 缺封单：这一行专门验「没有数字就不写占位」。
    { code: "600162", name: "香江控股", industry: "房地产", board: 1, pct: 9.88,
      amount: null, turnover: null, sector_zt: 1, is_lead: false, is_st: false,
      pos20: null, amp20: null, seal_amt: null, seal_ratio: null, limit_up: null },
  ],
  trend: TREND,
  hist: HIST,
  seal_ok: true,
  broken: [{ code: "688290", name: "景业智能", pct: 18.38, high_pct: 19.75, industry: "机械设备" }],
  sectors: [
    { industry: "机械设备", n: 300, zt: 21, avg_pct: 4.51, hit: 7.0 },
    { industry: "电子", n: 400, zt: 12, avg_pct: 4.36, hit: 3.0 },
  ],
};

/** 把数据塞进 ZT 并画一次（ZT 是顶层 const，只能从全局作用域改） */
function paint(ctx, data) {
  ctx.window.eval("ZT.data = " + JSON.stringify(data || DATA) + "; ZT.sec = '';");
  ctx.window.ztPaint();
}

test("情绪六指标：每个都有数，阶段徽章四档配色不串", () => {
  const ctx = makePage();
  try {
    paint(ctx);
    const stats = [...ctx.doc.querySelectorAll("#ztStats .zt-stat")];
    assert.equal(stats.length, 6, "六个指标一个不少");
    const labels = stats.map((s) => s.querySelector("span").textContent);
    assert.deepEqual(labels, ["涨停", "炸板", "跌停", "封板率", "最高板", "晋级率"]);
    const vals = stats.map((s) => s.querySelector("b").textContent);
    assert.equal(vals[0], "123", "涨停家数");
    assert.equal(vals[3], "79.4%", "封板率带百分号");
    assert.equal(vals[4], "4板", "最高板带单位");
    stats.forEach((s) => assert.ok(s.dataset.tip && s.dataset.tip.length > 8,
      "每个数都带「怎么读」，不给孤立数字"));

    const pill = ctx.doc.getElementById("ztPhase");
    assert.equal(pill.textContent, "高潮");
    assert.equal(pill.className, "pill hot", "高潮是红的（赚钱效应最强）");

    // 四档都试一遍，别串色
    [["ebb", "退潮", "cool"], ["cold", "冰点", "cold"], ["repair", "修复", "mid"]].forEach(([k, t, cls]) => {
      ctx.window.eval("ZT.data.mood.phase = '" + k + "'; ZT.data.mood.phase_text = '" + t + "';");
      ctx.window.ztPaint();
      assert.equal(ctx.doc.getElementById("ztPhase").className, "pill " + cls, t + " 的配色");
    });
  } finally {
    close(ctx);
  }
});

test("近 20 日迷你柱：20 根，柱高按当日涨停数，颜色按涨停是否多于跌停", () => {
  const ctx = makePage();
  try {
    paint(ctx);
    const bars = [...ctx.doc.querySelectorAll("#ztSpark .zt-sp")];
    assert.equal(bars.length, 20);
    bars.forEach((b) => {
      const i = b.querySelector("i");
      assert.ok(i.style.height, "每根柱都有高度");
      assert.ok(i.classList.contains("u") || i.classList.contains("d"), "只有红/绿两种语义");
      assert.match(b.dataset.tip, /涨停 \d+ 家/, "悬停能看到当天明细");
    });
    // 最后一根 zt=116 > dt=1 → 红；第 1 根 zt=40 > dt=20 → 也红
    assert.equal(bars[19].querySelector("i").className, "u");

    // 涨停少于跌停时必须变绿
    const bad = TREND.map((x) => Object.assign({}, x, { zt: 5, dt: 90 }));
    ctx.window.eval("ZT.data.trend = " + JSON.stringify(bad) + ";");
    ctx.window.ztPaint();
    assert.equal(ctx.doc.querySelectorAll("#ztSpark .zt-sp i.d").length, 20,
      "跌停多于涨停时全部转绿");
  } finally {
    close(ctx);
  }
});

test("连板梯队：首板到最高板逐档列出，最高板另给一句说明", () => {
  const ctx = makePage();
  try {
    paint(ctx);
    const lds = [...ctx.doc.querySelectorAll("#ztLadder .zt-ld")];
    assert.equal(lds.length, 4, "1/2/3/4 板各一档");
    assert.deepEqual(lds.map((x) => x.querySelector("b").textContent), ["109", "10", "3", "1"]);
    assert.equal(lds[0].querySelector("span").textContent, "首板", "1 板叫首板，不叫 1 板");
    assert.equal(lds[3].querySelector("span").textContent, "4 板");
    assert.ok(lds[3].classList.contains("l4"), "4 板以上上红");
    assert.ok(lds[1].classList.contains("l2"), "2~3 板上琥珀");
    assert.match(ctx.doc.querySelector(".zt-ld-tip").textContent, /天花板/, "要说清最高板意味着什么");

    // 没有连板时给空态，不是空白
    ctx.window.eval("ZT.data.ladder = [];");
    ctx.window.ztPaint();
    assert.match(ctx.doc.getElementById("ztLadder").textContent, /没有连板/);
  } finally {
    close(ctx);
  }
});

test("涨停池：一列一种结构，缺数字时留空不写占位字", () => {
  const ctx = makePage();
  try {
    paint(ctx);
    const rows = [...ctx.doc.querySelectorAll("#ztBody > tr")];
    assert.equal(rows.length, 3);
    rows.forEach((tr) => assert.equal(tr.children.length, 11, "十一列，一列不多一列不少"));

    // 连板列：只有徽章，没有第二段文字
    const bd = rows[0].children[4];
    assert.equal(bd.querySelectorAll(".zt-bd").length, 1);
    assert.equal(bd.textContent.trim(), "4板");
    assert.ok(bd.querySelector(".zt-bd").classList.contains("l4"));

    // 位置列：高位用琥珀标，**不用红** —— 红在这套系统里等于「涨」，
    // 标在「高位加速」上会被读成看涨，而它恰恰是风险提示。
    const p0 = rows[0].children[6];
    assert.equal(p0.textContent.trim(), "100");
    assert.ok(p0.querySelector(".zt-pos").classList.contains("hi"), "≥90 标高位");
    const p1 = rows[1].children[6];
    assert.equal(p1.textContent.trim(), "86");
    assert.equal(p1.querySelector(".zt-pos").classList.contains("hi"), false,
      "86 分位不上色，只有 ≥90 才标");

    // 封单列：小于 0.1 亿要换成「万」，否则「0.02 亿」这种写法等于没给
    assert.equal(rows[0].children[7].textContent.trim(), "3.20亿");
    assert.equal(rows[1].children[7].textContent.trim(), "200万");

    // 次新股那一行的「位置」「封单」都缺：必须整格空着。
    // 位置来自 20 日历史、封单来自当日快照，两种缺失原因不同但表现必须一致 —— 
    // 一个占位字都不写，原因去 data-tip 里说。
    const bare = rows[2].children;
    assert.equal(bare[6].textContent.trim(), "", "没有位置就留空");
    assert.equal(bare[7].textContent.trim(), "", "没有封单就留空");
    assert.equal(bare[8].textContent.trim(), "", "没有成交额就留空");
    assert.equal(bare[9].textContent.trim(), "", "没有换手就留空");

    // 板块涨停列只有数字：1 家用灰（独立行情），多家加深
    assert.equal(bare[10].textContent.trim(), "1");
    assert.ok(bare[10].querySelector(".zt-sec-1"), "独立涨停用灰");
    assert.ok(rows[1].children[10].querySelector(".zt-sec-n"), "成板块的加深");

    // 龙头标记只出现在被标的那几只上
    assert.equal(ctx.doc.querySelectorAll("#ztBody .zt-lead").length, 2);

    // 板块角标照旧走 boardName（沪/深/科/创）
    assert.ok(ctx.doc.querySelector("#ztBody .bd"), "名称前有板块角标");
  } finally {
    close(ctx);
  }
});

test("板块效应可点：点一行只看该行业，再点恢复全部", () => {
  const ctx = makePage();
  try {
    paint(ctx);
    assert.equal(ctx.doc.querySelectorAll("#ztBody > tr").length, 3);

    const secRows = [...ctx.doc.querySelectorAll("#ztSecBody tr")];
    assert.equal(secRows.length, 2);
    // 行上必须带 data-sec，否则点击处理器拿不到行业名
    assert.deepEqual(secRows.map((r) => r.dataset.sec), ["机械设备", "电子"]);
    // 直接调处理器：makePage 不跑 init，事件监听是 init 里绑的
    ctx.window.ztPickSec("电子");
    assert.equal(ctx.window.eval("ZT.sec"), "电子");
    assert.equal(ctx.doc.querySelectorAll("#ztBody > tr").length, 1, "只剩电子那一只");
    assert.match(ctx.doc.getElementById("ztListHint").textContent, /电子/);
    assert.equal(ctx.doc.getElementById("btnZtAll").hidden, false, "出现「全部行业」按钮");
    assert.equal(ctx.doc.querySelectorAll("#ztSecBody tr.on").length, 1, "选中行有标记");

    ctx.window.ztPickSec("电子");
    assert.equal(ctx.window.eval("ZT.sec"), "", "再点一次取消筛选");
    assert.equal(ctx.doc.querySelectorAll("#ztBody > tr").length, 3);
    assert.equal(ctx.doc.getElementById("btnZtAll").hidden, true);
  } finally {
    close(ctx);
  }
});

test("空数据与炸板列表：不炸版面，空态有话说", () => {
  const ctx = makePage();
  try {
    ctx.window.eval(`ZT.data = ${JSON.stringify(Object.assign({}, DATA, {
      list: [], sectors: [], broken: [], ladder: [],
      mood: Object.assign({}, DATA.mood, { zt: 0, zb: 0, promote: null, prev_zt: 0 }),
    }))}; ZT.sec = '';`);
    ctx.window.ztPaint();
    assert.equal(ctx.doc.querySelectorAll("#ztBody > tr").length, 0);
    assert.equal(ctx.doc.getElementById("ztEmpty").hidden, false, "空态要显示");
    assert.equal(ctx.doc.getElementById("ztSecEmpty").hidden, false);
    assert.equal(ctx.doc.getElementById("ztBrokenEmpty").hidden, false);
    // 晋级率没有分母时显示「—」，不能显示 0%（会被读成「一只都没晋级」）
    const promote = [...ctx.doc.querySelectorAll("#ztStats .zt-stat")][5].querySelector("b").textContent;
    assert.equal(promote, "—%", "没有昨日数据时晋级率是破折号，不是 0%");
  } finally {
    close(ctx);
  }
});

test("样式锁：阶段徽章四档、连板徽章三档、两栏 flex-wrap 自适应", () => {
  ["hot", "cool", "mid", "cold"].forEach((k) => {
    assert.match(css, new RegExp("\\.pill\\." + k + "\\{"),
      "要有 .pill." + k + "（情绪阶段四档）");
  });
  ["l1", "l2", "l4"].forEach((k) => {
    assert.match(css, new RegExp("\\.zt-bd\\." + k + "\\{"), "连板徽章 " + k + " 档");
  });
  // 两栏必须 flex-wrap 自适应：新增 @media 会踩到「禁用 980/860/400」那条铁律
  assert.match(css, /\.zt-cols\{[^}]*display:flex[^}]*flex-wrap:wrap/, "两栏窄屏自动折，不靠媒体查询");
  assert.match(css, /\.zt-main\{[^}]*flex:1\.6 1/, "主表拿大头，8 列才放得下");
  assert.match(css, /\.zt-main\s*\{[^}]*flex:1\.6 1/, "主表拿大头（选择器不带空格也要能匹配）") ||
    assert.match(css, /\.zt-main\{[^}]*flex:1\.6 1/);
  // 数字统一等宽
  assert.match(css, /\.zt-stat b\{[^}]*tabular-nums/, "情绪数字等宽");
  assert.match(css, /\.zt-cl\{[^}]*tabular-nums/, "代码列等宽");

  // 这一页不产出买入建议 —— 文案里不能出现「买入」「推荐」这种口吻
  const ztSection = appjs.slice(appjs.indexOf("function ztStatsHtml"), appjs.indexOf("async function ftpLoad"));
  assert.doesNotMatch(ztSection, /建议买入|推荐买入|可以买|买入信号/, "页面文案不能给买入建议");
});

// 散户三盏灯的样例：三个 key 与后端 retail() 对齐。
const RETAIL = {
  ok: true, day: "2026-12-08",
  lamps: [
    { key: "turnover", label: "换手温度", value: 2.97, unit: "%", pct: 28,
      base: 3.42, base_label: "近 120 日均值 3.42%", lead: "全市场平均换手",
      note: "换手越高说明筹码换得越快，得配合位置看" },
    { key: "cheap", label: "低价股超额", value: 1.35, unit: "%", pct: null,
      base: 0, base_label: "零轴＝与全市场同步", lead: "便宜的那 20% 减全市场平均",
      note: "正数说明钱在往便宜票里跑" },
    { key: "zt_cheap", label: "涨停里的便宜票", value: 16.3, unit: "%", pct: null,
      base: 20, base_label: "全市场便宜票本来就占 20%", lead: "涨停池里最低 20% 价位的占比",
      note: "占比高说明这轮是靠低价小票在带" },
  ],
  note: "三项都是代理指标",
};

test("情绪周期：三条线都画出来，null 的点不补成 0", () => {
  const ctx = makePage();
  try {
    paint(ctx);
    const svg = ctx.doc.querySelector("#ztHist svg.zt-hist-svg");
    assert.ok(svg, "曲线必须是 SVG —— ECharts 在隐藏 tab 里量成 0×0 会画不出来");
    const lines = [...svg.querySelectorAll("polyline")];
    assert.equal(lines.length, 3, "涨停 / 跌停 / 晋级率三条");
    assert.ok(lines[0].classList.contains("l-up"), "涨停红线");
    assert.ok(lines[1].classList.contains("l-down"), "跌停绿线");
    assert.ok(lines[2].classList.contains("l-pr"), "晋级率虚线");

    const ztPts = lines[0].getAttribute("points").trim().split(/\s+/);
    assert.equal(ztPts.length, 120, "点数要等于交易日数");
    const prPts = lines[2].getAttribute("points").trim().split(/\s+/);
    assert.equal(prPts.length, 119, "首日晋级率是 null：不画，也不能补成 0（补 0 会被读成「一只都没晋级」）");
    // 曲线不能被横向拉成粗糊线
    assert.match(css, /\.zt-hist-svg \.l-up\{[^}]*vector-effect:non-scaling-stroke/,
      "preserveAspectRatio=none 会把描边一起拉伸，必须 non-scaling-stroke");
  } finally {
    close(ctx);
  }
});

test("散户三盏灯：各自给原值与参照基准，不合成单一分数", () => {
  const ctx = makePage();
  try {
    const box = ctx.doc.createElement("div");
    box.innerHTML = ctx.window.ztLampsHtml(RETAIL);
    const lamps = [...box.querySelectorAll(".zt-lamp")];
    assert.equal(lamps.length, 3, "三盏灯，不是一个大分数");

    // 每盏都要有基准线（没有基准，「2.97%」就只是个孤立数字）
    const us = [...box.querySelectorAll(".zt-lamp-bar u")];
    assert.equal(us.length, 3, "每盏一条基准线");
    // 换手 0~8 刻度，基准 3.42 → 42.75% ≈ 43%
    assert.match(us[0].getAttribute("style"), /left:43%/, "基准线画在历史均值的位置");
    // 涨停里的便宜票：基准天然是 20%（0~60 刻度）
    assert.match(us[2].getAttribute("style"), /left:33%/, "20/60 ≈ 33%");

    assert.doesNotMatch(box.textContent, /韭菜指数|总分|综合分/,
      "不能合成单一分数 —— 合成了会被当信号用，而它只是三个近似值");
    lamps.forEach((l) => {
      const sub = l.querySelector(".zt-lamp-sub");
      assert.ok(sub && sub.textContent.length > 6, "每盏都要写清「跟什么比」");
    });
  } finally {
    close(ctx);
  }
});

test("为什么涨停：点行就地展开，三段式齐全，证据可核对", () => {
  const WHY = {
    ok: true, day: "2026-12-08", code: "002268", name: "电科网安",
    one: "行业 5 家涨停，它是龙头", why: "连板 4 板、换手 19.3%",
    // 模型被截断时「看错」常常是空的：这里故意留空，验不会让整块消失
    wrong: "", mode: "llm", parsed: true,
    evidence: {
      连板数: 4, 行业: "计算机", 本行业今日涨停家数: 5, 是否板块龙头: true,
      换手率: 19.2554, 成交额_亿: 31.27, 封单额_亿: null, 封单占流通市值: null,
      昨日在20日区间分位: 100, 前20日振幅: 65.5,
    },
  };
  let asked = 0;
  const ctx = makePage({
    api: (url) => {
      if (String(url).indexOf("/api/ztboard/why") >= 0) { asked += 1; return WHY; }
      return DATA;
    },
  });
  try {
    paint(ctx);
    // 先注进缓存再展开：模拟「这只票已经解读过」——
    // 顺带锁住「展开过的再点不重复请求」这个行为（重复请求 = 重复烧 token）。
    ctx.window.eval("ZT.why['002268'] = " + JSON.stringify(WHY) + ";");
    ctx.window.ztToggleWhy("002268");

    const row = ctx.doc.querySelector("#ztBody .zt-why-row[data-code='002268']");
    assert.ok(row, "展开行插在原行的下面");
    assert.equal(row.querySelector("td").getAttribute("colspan"), "11", "colspan 要跟着列数走");

    const dts = [...row.querySelectorAll(".scr-reason-dl dt")].map((d) => d.textContent);
    assert.deepEqual(dts, ["一句话", "凭什么", "看错"], "三段式，与候选榜同一套读法");
    assert.ok(row.textContent.indexOf("行业 5 家涨停") >= 0, "一句话要原样显示");

    // 四层证据都在，缺的写「无数据」而不是编一个数
    const ev = row.querySelector(".zt-ev").textContent;
    ["身位", "板块", "资金", "位置"].forEach((k) => assert.ok(ev.indexOf(k) >= 0, "缺 " + k + " 层"));
    assert.ok(ev.indexOf("封单无数据") >= 0, "没有封单就说没有，不能空着让人以为 0");
    assert.ok(row.textContent.indexOf("没有资讯源") >= 0, "必须写明这是盘面反推，不是消息面");

    // 再点一次收起
    ctx.window.ztToggleWhy("002268");
    assert.equal(ctx.doc.querySelectorAll("#ztBody .zt-why-row").length, 0, "再点收起");
    assert.equal(asked, 0, "命中缓存时一次网络请求都不该发");
  } finally {
    close(ctx);
  }
});
