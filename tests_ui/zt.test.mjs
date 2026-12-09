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

const DATA = {
  ok: true, day: "2026-12-08", prev_day: "2026-12-07", at: "2026-12-09 09:03",
  mood: {
    zt: 123, zb: 32, dt: 13, touch: 155, seal: 79.4, max_board: 4,
    promote: 23.0, prev_zt: 61, promoted: 14, y_avg: 2.79, y_up: 44, y_down: 17,
    phase: "climax", phase_text: "高潮", percentile: 92, seq_n: 250,
  },
  ladder: [{ board: 1, n: 109 }, { board: 2, n: 10 }, { board: 3, n: 3 }, { board: 4, n: 1 }],
  list: [
    { code: "002268", name: "电科网安", industry: "计算机", board: 4, pct: 10.0,
      amount: 3127411019.62, turnover: 19.2554, sector_zt: 5, is_lead: true, is_st: false },
    { code: "002855", name: "捷荣技术", industry: "电子", board: 3, pct: 9.99,
      amount: 812000000, turnover: 8.1, sector_zt: 12, is_lead: true, is_st: false },
    // 缺成交额 / 缺换手：这一行专门用来验「没有数字就不写占位」。
    { code: "600162", name: "香江控股", industry: "房地产", board: 1, pct: 9.88,
      amount: null, turnover: null, sector_zt: 1, is_lead: false, is_st: false },
  ],
  trend: TREND,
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
    rows.forEach((tr) => assert.equal(tr.children.length, 9, "九列，一列不多一列不少"));

    // 连板列：只有徽章，没有第二段文字
    const bd = rows[0].children[4];
    assert.equal(bd.querySelectorAll(".zt-bd").length, 1);
    assert.equal(bd.textContent.trim(), "4板");
    assert.ok(bd.querySelector(".zt-bd").classList.contains("l4"));

    // 缺成交额/换手的那一行：两个格子必须是**空的**，不能出现「—」「暂无」
    const bare = rows[2].children;
    assert.equal(bare[6].textContent.trim(), "", "没有成交额就留空");
    assert.equal(bare[7].textContent.trim(), "", "没有换手就留空");

    // 板块涨停列只有数字：1 家用灰（独立行情），多家加深
    assert.equal(bare[8].textContent.trim(), "1");
    assert.ok(bare[8].querySelector(".zt-sec-1"), "独立涨停用灰");
    assert.ok(rows[1].children[8].querySelector(".zt-sec-n"), "成板块的加深");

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
