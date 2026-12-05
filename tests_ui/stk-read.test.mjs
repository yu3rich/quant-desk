/**
 * 单股报告的「双读法」回归。
 *
 * 起因：报告原本只有全文平铺一种读法 —— 五节、每节几百字。普通投资者滚两屏就放弃，
 * 而他要的答案（现在什么位置 / 凭什么 / 什么时候算看错）第一节就写完了。
 *
 * 现在两种读法共用一份 markdown：
 *   简明 = 结论摘要留前三块，其余每节只留第一句实质内容，跳过「支持它的地方：」这类引导句；
 *   看细节 = 原样全文。
 * 这里锁住三件容易退回去的事：
 *   ① 简明版不能把整节并成一段（空行必须断开段落）；
 *   ② 引导句、免责声明这类零信息块不能占掉简明版那一句；
 *   ③ 截断不能把 **加粗** 切开留下裸星号。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { makePage, close, readSrc } from "./helpers.mjs";

const html = readSrc("web/index.html");
const css = readSrc("web/style.css");

const REPORT = [
  "## 结论摘要",
  "贵州茅台（600519），属于食品饮料。模型打分在全市场 **3000 只**里排第 **12**，也就是前 **0.4%**。",
  "",
  "最强的一项是**近一个月涨幅**：比全市场 **92%** 的股票更有利。",
  "",
  "最弱的一项是**量价配合**：只比全市场 **8%** 的股票更有利。",
  "",
  "改看法的条件：最强那一项掉到中位数以下。",
  "",
  "## 这票在做什么生意",
  "贵州茅台（600519），做的是食品饮料的生意。总市值 **18000 亿元**，在 A 股里算大盘股。",
  "",
  "第二段不该出现在简明版里。",
  "",
  "## 支持与反对",
  "支持它的地方：",
  "- 短期冷热，比全市场 92% 的股票更有利",
  "- 近一个月涨幅，比全市场 88% 的股票更有利",
  "",
  "## 要盯什么",
  "- 每天上下平均 **2.10%**；跌破 1580 算明显转弱。",
  "",
  "## 细节与口径",
  "- 最有利三项：近一个月涨幅（92%）。",
  "",
  "> 本地模板，只复述横截面数据，不含买卖判断。",
].join("\n");

function render(brief) {
  const ctx = makePage();
  try {
    return ctx.window.stkReportHtml(REPORT, brief);
  } finally {
    close(ctx);
  }
}

test("index.html：报告卡有简明 / 看细节两档，默认简明", () => {
  assert.match(html, /id="stkReadMode"/);
  assert.match(html, /data-read="brief"/);
  assert.match(html, /data-read="full"/);
  // 默认落在简明上：绝大多数人第一次打开要的是结论
  const m = /<div class="rt-seg stk-readseg" id="stkReadMode"[\s\S]*?<\/div>/.exec(html);
  assert.ok(m, "能定位到分段控件");
  assert.match(m[0], /data-read="brief"[^>]*class="on"/, "简明是默认档");
});

test("简明版：五节标题都在，但每节只留一句", () => {
  const s = render(true);
  for (const h of ["结论摘要", "这票在做什么生意", "支持与反对", "要盯什么", "细节与口径"]) {
    assert.ok(s.includes(h), "含小节 " + h);
  }
  assert.equal((s.match(/<section class="stk-sec">/g) || []).length, 5, "正好五节");
  // 结论摘要留三块且整块保留：按句切会把「贵州茅台，属于食品饮料。」当结论
  assert.ok(s.includes("全市场 <strong>3000 只</strong>"), "结论摘要第一块整块保留");
  assert.ok(s.includes("最强的一项是"), "结论摘要第二块在");
  assert.ok(s.includes("最弱的一项是"), "结论摘要第三块在");
  assert.ok(!s.includes("改看法的条件"), "结论摘要第四块被截掉");
  // 其余节只留第一句：第二段必须消失
  assert.ok(!s.includes("第二段不该出现在简明版里"), "后面的段落不进简明版");
  assert.ok(s.includes("另有 1 条"), "被截掉的内容有计数提示");
});

test("简明版：引导句和免责声明不占掉那一句", () => {
  const s = render(true);
  assert.ok(!s.includes("支持它的地方"), "「支持它的地方：」这种引导句跳过");
  assert.ok(s.includes("短期冷热"), "取到的是第一条实质依据");
  assert.ok(!s.includes("只复述横截面数据"), "blockquote 免责声明不进简明版");
});

test("看细节：全文一字不少", () => {
  const s = render(false);
  assert.ok(s.includes("改看法的条件"), "结论摘要完整");
  assert.ok(s.includes("第二段不该出现在简明版里"), "后续段落保留");
  assert.ok(s.includes("支持它的地方"), "引导句保留");
  assert.ok(s.includes("只复述横截面数据"), "免责声明保留");
  assert.ok(s.includes("近一个月涨幅，比全市场 88% 的股票更有利"), "列表全部保留");
  assert.equal((s.match(/<section class="stk-sec">/g) || []).length, 5, "正好五节");
});

test("截断不切开加粗：渲染后不留裸星号", () => {
  const ctx = makePage();
  try {
    // 必须真的超过 88 字才会触发截断，且加粗要横跨在截断点上
    const long = "这一段特别长，为了触发截断所以一直写下去一直写下去，" +
      "**而加粗正好横跨在这个很长很长的句子中间位置并且继续往后延伸**" +
      "然后继续写很多字才结束，写到这里总长度肯定已经超过限制了不会再短了吧。";
    assert.ok(long.length > 88, "样本足够长：" + long.length);
    const one = ctx.window.stkFirstSentence(long);
    assert.ok(one.length <= 92, "长句被截断：" + one.length);
    assert.ok(one.includes("…"), "截断有省略号");
    assert.equal((one.match(/\*\*/g) || []).length % 2, 0, "加粗标记成对");
    // 真正的判据是渲染结果：页面上不该出现字面的两个星号
    const html = ctx.window.mdInline(one);
    assert.ok(!html.includes("**"), "渲染后没有裸星号：" + html.slice(0, 60));
    assert.ok(html.includes("<strong>"), "加粗仍然生效");
  } finally {
    close(ctx);
  }
});

test("没有 ## 的报告（纯段落）不会渲染成空白", () => {
  const ctx = makePage();
  try {
    const s = ctx.window.stkReportHtml("只有一段话，没有小节标题。", true);
    assert.ok(s.includes("只有一段话"), "退化为普通渲染，不吞内容");
  } finally {
    close(ctx);
  }
});

test("样式：节之间用分隔线，提示压到 fs-1", () => {
  assert.match(css, /\.stk-sec \+ \.stk-sec\{[^}]*border-top:1px solid var\(--line\)/);
  assert.match(css, /\.stk-sec-more\{[^}]*font-size:var\(--fs-1\)/);
  assert.match(css, /\.stk-readbar\{[^}]*display:flex/);
});
