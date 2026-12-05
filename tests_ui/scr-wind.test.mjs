/**
 * 候选榜「行业风向」列的排版回归。
 *
 * 这一列曾经把整张榜单撑成锯齿状：有 ETF 的行两行内容、行高 39px，
 * 没有的只有一行、29px；列宽在 69↔93 之间跳。根因不是「内容多」，
 * 是**同一列里结构不一致** —— else-if 分支把「份额留档 1/2 天」这种
 * 技术状态渲染成了第二行。
 *
 * 所以这里锁的不是文案，是结构：一个格子永远只有一行内联元素，
 * 缺数字时一个占位字都不写（原因挪进 data-tip）。文案可以改，结构不能退。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { makePage, close, readSrc } from "./helpers.mjs";

const css = readSrc("web/style.css");
const appjs = readSrc("web/app.js");

/** 造一份 /api/screen/wind 的响应 */
function payload(items, extra = {}) {
  return Object.assign(
    { ok: true, industry: { items, share_days: 1, share_need: 2 } },
    extra
  );
}

/** 把 SCR.wind 塞进去（SCR 是顶层 const，只能从全局作用域改） */
function setWind(ctx, w) {
  ctx.window.eval("SCR.wind = " + JSON.stringify(w));
}

/** 渲染一个行业的风向格子，返回 <td> */
function cellOf(ctx, industry) {
  const box = ctx.doc.createElement("tbody");
  box.innerHTML = ctx.window.windCell({ industry });
  // tbody 里塞裸 <td> 会被解析器补一层 <tr>，所以按选择器取，别取 firstChild
  return box.querySelector("td");
}

const WITH_FLOW = {
  银行: { industry: "银行", ret20: 3.42, rank: 5, rank_of: 31, etf: "512800",
    etf_name: "银行ETF", flow: -2.14, label: "流出", note: "" },
};
const ETF_NO_FLOW = {
  银行: { industry: "银行", ret20: 3.42, rank: 5, rank_of: 31, etf: "512800",
    etf_name: "银行ETF", flow: null, label: "待累积", note: "" },
};
const NO_ETF = {
  煤炭: { industry: "煤炭", ret20: -8.11, rank: 28, rank_of: 31, etf: "",
    etf_name: "", flow: null, label: "", note: "无对应行业 ETF，只给行业动量" },
};

test("永远单行：三种形态的格子里都只有内联元素，没有块级/换行", () => {
  const ctx = makePage();
  try {
    // 这三种就是线上全部形态：有 ETF 且有份额、有 ETF 但份额还没攒够、根本没 ETF。
    // 任何一种多出一个块级元素，行高就会跟别的行不一样，整张表立刻锯齿。
    const shapes = [
      ["有 ETF 且有份额", WITH_FLOW, "银行"],
      ["有 ETF 但份额未攒够", ETF_NO_FLOW, "银行"],
      ["没有对应 ETF", NO_ETF, "煤炭"],
    ];
    shapes.forEach(([label, w, ind]) => {
      setWind(ctx, payload(w));
      const td = cellOf(ctx, ind);
      assert.ok(td, label + "：格子存在");
      assert.equal(td.tagName, "TD");
      assert.equal(td.classList.contains("wind-cell"), true, label + "：带 wind-cell");
      assert.equal(td.querySelectorAll("div,p,br,ul,ol,li,section").length, 0,
        label + "：没有块级元素 / <br>，结构上不可能折行");
      // 内联子元素只允许 <b>（涨幅，最多带 pos/neg 上色）和至多一个 <span class="wf">（申赎金额）
      const kids = Array.from(td.children).map((e) => e.tagName + "|" + e.className);
      assert.ok(
        kids.every((k) => /^B\|(pos|neg)?$/.test(k) || k === "SPAN|wf"),
        label + "：只有 b 和 span.wf，实为 " + kids
      );
    });
  } finally {
    close(ctx);
  }
});

test("有 ETF 但份额还没攒够：不写任何占位文案，原因只在 data-tip 里", () => {
  const ctx = makePage();
  try {
    setWind(ctx, payload(ETF_NO_FLOW));
    const td = cellOf(ctx, "银行");
    assert.equal(td.textContent.trim(), "+3.4%", "只有涨幅，一个多余的字都没有");
    // 这几种词都曾经被渲染成第二行：「留档 1/2 天」「待累积」「—」
    ["留档", "天", "待", "累积", "亿"].forEach((w) => {
      assert.ok(!td.textContent.includes(w), "正文里不该出现「" + w + "」");
    });
    const tip = td.getAttribute("data-tip");
    assert.ok(tip, "有悬停说明");
    assert.match(tip, /留档 1\/2 天/, "攒到第几天要说清楚（否则用户以为功能坏了）");
    assert.match(tip, /银行ETF/, "说明是哪个 ETF");
  } finally {
    close(ctx);
  }
});

test("流入金额一律中性灰，不上红绿；符号与量级正确", () => {
  const ctx = makePage();
  try {
    setWind(ctx, payload(WITH_FLOW));
    const td = cellOf(ctx, "银行");
    const wf = td.querySelector(".wf");
    assert.ok(wf, "有份额数字时显示申赎金额");
    assert.equal(wf.className, "wf", "不带 pos/neg —— 给它上红绿等于替用户下判断");
    assert.match(wf.textContent, /申赎 −2\.1亿/, "流出用负号（U+2212）而不是连字符");

    // 涨幅仍然按红涨绿跌上色
    assert.ok(td.querySelector("b").classList.contains("pos"), "正涨幅上红色");

    setWind(ctx, payload({ 银行: Object.assign({}, WITH_FLOW.银行, { ret20: -8.11, flow: 2.5 }) }));
    const td2 = cellOf(ctx, "银行");
    assert.ok(td2.querySelector("b").classList.contains("neg"), "负涨幅上绿色");
    assert.equal(td2.querySelector(".wf").className, "wf", "份额流入也不上红");
    assert.match(td2.querySelector(".wf").textContent, /申赎 \+2\.5亿/);
  } finally {
    close(ctx);
  }
});

test("方向口径写进提示：份额增加是拥挤度在升，不等于行业变好", () => {
  const ctx = makePage();
  try {
    // 这一句是整列最容易用反的地方：直觉会读成「资金流入=看好」，
    // 而实证里多头组合是份额**减少**较多的行业。所以两个方向都要说。
    setWind(ctx, payload({ 银行: Object.assign({}, WITH_FLOW.银行, { flow: 2.5 }) }));
    const up = cellOf(ctx, "银行").getAttribute("data-tip");
    assert.match(up, /拥挤度在升/, "流入要说拥挤度");
    assert.match(up, /不等于行业变好/, "明确否掉「流入=看好」的直觉");

    setWind(ctx, payload(WITH_FLOW));
    const down = cellOf(ctx, "银行").getAttribute("data-tip");
    assert.match(down, /拥挤度在回落/, "流出说拥挤度回落");
    assert.match(down, /反而更容易走强/, "把反向结论说透");
  } finally {
    close(ctx);
  }
});

test("没有对应 ETF 的行业只给动量，提示里说明原因", () => {
  const ctx = makePage();
  try {
    setWind(ctx, payload(NO_ETF));
    const td = cellOf(ctx, "煤炭");
    assert.equal(td.textContent.trim(), "-8.1%");
    assert.equal(td.querySelectorAll(".wf").length, 0, "没有 ETF 就不该有申赎段");
    assert.match(td.getAttribute("data-tip"), /没有对应的行业 ETF/, "把「为什么是空的」说出来");
  } finally {
    close(ctx);
  }
});

test("行业不在数据里时给破折号，不留空白格；全列无原生 title", () => {
  const ctx = makePage();
  try {
    setWind(ctx, payload(WITH_FLOW));
    const td = cellOf(ctx, "不存在的行业");
    assert.equal(td.textContent.trim(), "—", "没有数据也要有占位，空白格看起来像表格塌了");
    assert.equal(td.hasAttribute("title"), false, "全站 0 个原生 title，提示只走 data-tip");

    // 有数据的格子同样不能带 title
    const td2 = cellOf(ctx, "银行");
    assert.equal(td2.hasAttribute("title"), false);
    assert.ok(td2.getAttribute("data-tip").length > 10, "提示有实质内容");
  } finally {
    close(ctx);
  }
});

test("补格子只换风向列，不重绘整表（展开态不能丢）", () => {
  const ctx = makePage();
  try {
    const body = ctx.doc.getElementById("scrBody");
    body.innerHTML =
      '<tr data-code="600016"><td class="keep">代码</td><td class="wind-cell"><span class="scr-dim">—</span></td></tr>' +
      '<tr data-code="600000"><td class="keep">代码</td><td class="wind-cell"><span class="scr-dim">—</span></td></tr>';
    ctx.window.eval('SCR.candidates = [{code:"600016",industry:"银行"},{code:"600000",industry:"煤炭"}]');
    setWind(ctx, payload(Object.assign({}, WITH_FLOW, NO_ETF)));

    const before = Array.from(body.querySelectorAll("td.keep"));
    ctx.window.scrWindPaint();

    // 非风向格必须还是原来那些节点：整表 innerHTML 重绘会把展开行和滚动位置一起清掉
    const after = Array.from(body.querySelectorAll("td.keep"));
    assert.equal(after.length, 2);
    after.forEach((td, i) => assert.equal(td, before[i], "其他格子是原节点，没有重绘"));
    assert.match(body.querySelectorAll(".wind-cell")[0].textContent, /\+3\.4%/,
      "第一行按 code 对上银行");
    assert.match(body.querySelectorAll(".wind-cell")[1].textContent, /-8\.1%/,
      "第二行按 code 对上煤炭");
  } finally {
    close(ctx);
  }
});

test("样式锁：风向列强制 nowrap，金额用中性灰", () => {
  // 结构上已经保证只有内联元素，但 CSS 这层是最后一道保险：
  // 万一以后有人往格子里加了长文案，nowrap 至少不会让行高再分叉。
  assert.match(css, /#scrTable \.wind-cell\{[^}]*white-space:nowrap/,
    "风向格强制单行");
  assert.match(css, /#scrTable \.wind-cell \.wf\{[^}]*color:var\(--ink3\)/,
    "申赎金额用中性灰，不上红绿");
  // 市场状态条已整体删除，样式不该留着
  assert.doesNotMatch(css, /\.scr-windbar/, "市场状态条样式已清除");
  assert.doesNotMatch(appjs, /scrWindBar/, "市场状态条渲染已清除");
  assert.doesNotMatch(appjs, /function windBarHtml/, "市场状态条构建函数已清除");
});
