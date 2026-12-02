/**
 * 辅助文案清理回归。
 *
 * 设计意图（别退化成实现细节断言）：
 *  - 人工确认闸门 / 三档模式已经从模拟盘彻底删除，前端任何位置都不能再描述它，
 *    尤其是会真实显示在决策摘要里的「已转待确认」；
 *  - 「? 气泡 + caption 复述同一句」只删 caption，权威说明必须留在 data-tip 里，
 *    不能为了减字把解释一起删掉；
 *  - 隐私声明、长任务耗时、空态占位是有决策价值的可见文字，必须保留；
 *  - 全站原生 title 仍为 0，气泡统一走 #termPop。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { makePage, close, readSrc } from "./helpers.mjs";

const html = readSrc("web/index.html");
const js = readSrc("web/app.js");

// 这些句子原先是 caption，与同卡 data-tip 的结论重合、零新增信息
const DROPPED_CAPTIONS = [
  "delta 为负就该停用空头辩护",
  "delta 为负就说明重排在帮倒忙",
  "标注实际成交价，非信号日收盘价",
  "逐因子历史检验 · 看谁在拖后腿、谁在重复计数",
  "单调才说明排序有效",
  "看趋势，不看均值",
  "视为重复计数",
  "行情每日 · 快照每日 · 训练集按月 · 模型手动",
  "逐个尝试，第一个日期达标且覆盖够的源胜出",
  "可选 · 凭据仅存本机",
  "20 日等权涨幅 · 随行情自动重算",
  "一天一篇 Markdown，按日存档",
  "失败按 15/45/60 分钟退避 · 复用同一登录会话",
];

// 结论必须仍然能在悬停气泡里找到
const KEPT_TIPS = [
  "应当停用空头辩护",
  "长期为负就该停用重排",
  "单调才说明这个因子在排序上有效",
  "趋势才说明",
  "重复计数同一个信号",
  "第一个「日期达标且覆盖够」",
  "凭据仅存本机",
  "强度随行情更新自动重算",
  "一天一篇，按日期存成 Markdown",
  "15/45/60 分钟退避",
];

// 有决策价值的可见文字，不许顺手删掉
const KEPT_VISIBLE = [
  "只发送账本聚合数据，不含账号/密码/流水",
  "首次全量约 1 小时 · 日常增量约 8 分钟",
  "需要先开启空头辩护并跑过至少一次选股。",
  "生成即按行情价成交；另有撤销 / 未成交过期",
];

function page() {
  // 只测静态结构；接口全部失败，让 init 里的异步加载尽早退出
  return makePage({ api: () => ({ ok: false }) });
}

test("已删的模拟盘机制：前端不再出现三档模式 / 人工确认 / 已转待确认", () => {
  const banned = ["三档模式", "命中阈值才确认", "全部人工确认", "待确认」队列",
    "已转待确认", "生成即已批准", "已批准 →"];
  for (const w of banned) {
    assert.ok(!html.includes(w) && !js.includes(w), "不该再出现「" + w + "」");
  }
  assert.match(js, /只有全自动一档/, "关于页地图改成单档全自动");
  assert.match(js, /撤单留痕，无需确认/, "AI 复核摘要说清 drop 去了哪");
  assert.match(html, /生成即按行情价成交/, "委托卡不再带人工闸门语义");
});

test("纯复述 caption 已删，但权威解释仍在 data-tip 里", () => {
  const ctx = page();
  try {
    const d = ctx.doc;
    const caps = Array.from(d.querySelectorAll(".caption")).map((n) => n.textContent);
    for (const w of DROPPED_CAPTIONS) {
      assert.ok(!caps.some((t) => t.includes(w)), "caption 不该再复述「" + w + "」");
    }
    const tips = Array.from(d.querySelectorAll("[data-tip]"))
      .map((n) => n.getAttribute("data-tip") || "").join("\n");
    for (const w of KEPT_TIPS) {
      assert.ok(tips.includes(w), "气泡里仍要能查到「" + w + "」");
    }
    assert.equal(d.querySelectorAll("[title]").length, 0, "全站原生 title 仍为 0");
  } finally {
    close(ctx);
  }
});

test("东财自动刷新说明：气泡挪进标题后依然可达，不再占一整行 caption", () => {
  const ctx = page();
  try {
    const d = ctx.doc;
    const title = Array.from(d.querySelectorAll(".src-title"))
      .find((n) => n.textContent.includes("自动刷新与收盘日结"));
    assert.ok(title, "自动刷新与收盘日结仍是直接展开的标题");
    const q = title.querySelector(".q[data-tip]");
    assert.ok(q, "标题上带说明图标，气泡没被一起删掉");
    assert.match(q.getAttribute("data-tip") || "", /15\/45\/60/, "退避口径留在气泡里");
    assert.ok(!Array.from(d.querySelectorAll(".caption"))
      .some((n) => n.textContent.includes("复用同一登录会话")), "不再有一行重复 caption");
    assert.equal(title.closest("details"), null, "没有退回折叠容器");
  } finally {
    close(ctx);
  }
});

test("有决策价值的可见文字保留：隐私声明 / 长任务耗时 / 空态占位", () => {
  const ctx = page();
  try {
    const text = ctx.doc.body.textContent;
    for (const w of KEPT_VISIBLE) {
      assert.ok(text.includes(w), "「" + w + "」必须仍然可见");
    }
  } finally {
    close(ctx);
  }
});

test("删 caption 没破坏 HTML 结构：div 配对、卡片数量不塌", () => {
  const open = (html.match(/<div\b/g) || []).length;
  const closeTags = (html.match(/<\/div>/g) || []).length;
  assert.equal(open, closeTags, "div 开合标签数量一致");
  const ctx = page();
  try {
    assert.ok(ctx.doc.querySelectorAll(".card").length > 80, "卡片没有被误删");
    assert.ok(ctx.doc.querySelectorAll(".q[data-tip]").length >= 30, "说明图标没有被误删");
  } finally {
    close(ctx);
  }
});

/* 口径只写一处：关于是唯一完整说明，页面卡片只留一句定位 + 跳转入口。
   守的是「同一条规则不在两张卡上各讲一遍」，不是删字。 */
test("关于页承接了从卡片搬走的机制说明", () => {
  const sections = ["各段节奏", "买卖点与模拟成交", "因子体检", "选股记录与 A/B",
    "账户来源与凭据", "自动刷新与收盘日结", "历史数据回流", "收益与费用口径",
    "板块角标", "界面通用操作"];
  for (const w of sections) {
    assert.ok(js.includes(w), "关于页缺「" + w + "」这一节");
  }
  // 搬走之后页面不能再留一份
  for (const w of ["训练集按月补齐", "资金曲线两个收益口径", "目标日 T = 应到交易日",
    "每个账户是一套独立策略，可以建多个并行跑"]) {
    assert.ok(!html.includes(w), "页面上不该再有第二份「" + w + "」");
  }
  // 结论没跟着 caption 一起消失
  for (const w of ["不是信号日收盘价", "15 / 45 / 60 分钟退避", "按月补齐"]) {
    assert.ok(js.includes(w), "关于页要接住「" + w + "」");
  }
});

test("卡片上的「口径与边界」入口真的能切到关于页对应章节", () => {
  const ctx = page();
  try {
    const d = ctx.doc, w = ctx.window;
    const links = Array.from(d.querySelectorAll("[data-about]"));
    assert.ok(links.length >= 2, "至少两处卡片给出跳转入口");
    assert.ok(links.every((n) => n.dataset.about), "每个入口都指明章节");
    assert.equal(typeof w.goAbout, "function", "goAbout 可从卡片调用");

    w.goAbout("real");
    assert.ok(d.querySelector('.tab[data-tab="about"]').classList.contains("on"),
      "切到了关于页");
    assert.match(d.querySelector("#abDoc").textContent, /实盘复盘/,
      "关于页渲染出了对应内容");
    assert.equal(d.querySelectorAll("[title]").length, 0, "跳转入口没引入原生 title");
  } finally {
    close(ctx);
  }
});

test("关于页留着搜索词时，入口会清筛选并落到目标章节", async () => {
  const ctx = page();
  try {
    const d = ctx.doc, w = ctx.window;
    w.switchTab("about");
    d.querySelector("#abQ").value = "估值";
    w.aboutRender("估值");
    assert.equal(d.querySelector("#ab-real"), null, "筛选后目标章节本来不在 DOM 里");

    w.goAbout("real");
    await new Promise((r) => setTimeout(r, 80));
    assert.ok(d.querySelector("#ab-real"), "清掉筛选后目标章节回来了");
    assert.equal(d.querySelector("#abQ").value, "", "搜索框被清空，不是只切了个页");
  } finally {
    close(ctx);
  }
});
