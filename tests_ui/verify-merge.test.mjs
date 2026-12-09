/**
 * 验证组四页 → 两页的结构锁（方案 A）。
 *
 * 为什么值得单锁一份：这三页原本各自独立，合并靠的是「同一页里分三段」，
 * 而分段一旦被后人拆回去、或者某张卡在搬的时候掉了，功能测试不会报错 ——
 * 页面照样能跑，只是又变回「样本内的漂亮净值」和「样本外的坏消息」分居两地，
 * 那正是这次要修的问题。所以这里锁四件事：
 *   1. gate / scan 两个面板确实没了，只剩一个 overview
 *   2. 三段标题齐、顺序对
 *   3. 三段的关键容器都在同一个面板里（搬丢了就查不到）
 *   4. 折叠区默认收起，图表在里面（收起时宽度是 0，必须有 toggle 补 resize）
 */
import test from "node:test";
import assert from "node:assert/strict";
import { makePage, close, readSrc } from "./helpers.mjs";

const html = readSrc("web/index.html");
const js = readSrc("web/app.js");

test("只剩一个 overview 面板，gate 与 scan 已合并进来", () => {
  const ctx = makePage();
  try {
    const { doc } = ctx;
    const ids = [...doc.querySelectorAll(".panel")].map((p) => p.dataset.panel);
    assert.ok(ids.includes("overview"), "应有策略验证面板");
    assert.ok(!ids.includes("gate"), "验收门槛不应再是独立面板");
    assert.ok(!ids.includes("scan"), "参数扫描不应再是独立面板");
    assert.equal(ids.filter((x) => x === "overview").length, 1, "不能有两个 overview");
    // 因子体检必须还在（方案 A 明确不并它）
    assert.ok(ids.includes("factors"), "因子体检保持独立");
  } finally {
    close(ctx);
  }
});

test("三段标题齐、顺序对：① 样本内 → ② 样本外 → ③ 参数敏感度", () => {
  const ctx = makePage();
  try {
    const { doc } = ctx;
    const panel = doc.querySelector('[data-panel="overview"]');
    assert.ok(panel, "应有策略验证面板");
    // 子代选择器，别用后代：summary 里的 <span>对<b>当前标的</b>扫快慢线…</span>
    // 也含 <b>，用后代选择器会把那个小标签当成第四段标题
    const heads = [...panel.querySelectorAll(".vfy-sec > b, .vfy-fold > summary > b")]
      .map((e) => e.textContent.trim());
    assert.equal(heads.length, 3, "应有三段标题（实际：%s）", heads.join(" / "));
    assert.match(heads[0], /样本内/);
    assert.match(heads[1], /样本外/);
    assert.match(heads[2], /参数敏感度/);
  } finally {
    close(ctx);
  }
});

test("三段的关键容器都在同一个面板里（搬家时掉了会在这里报）", () => {
  const ctx = makePage();
  try {
    const { doc } = ctx;
    const panel = doc.querySelector('[data-panel="overview"]');
    const need = {
      "① 样本内": ["ovSide", "kpis", "chartSpark", "chartDD", "chartMonthly",
                   "chartK", "tradesBody"],
      "② 样本外": ["gtPill", "gtParams", "gtVerdict", "gtKpis", "gtChecks",
                   "gtWarns", "gtChart", "gtWin", "gtSurf", "gtSeg", "gtExp"],
      "③ 参数敏感度": ["scanCtx", "scanFast", "scanSlow", "btnScan", "chartScan"],
    };
    for (const [seg, ids] of Object.entries(need)) {
      for (const id of ids) {
        const el = panel.querySelector("#" + id);
        assert.ok(el, seg + " 缺容器 #" + id + "（搬家时掉了？）");
      }
    }
    // 全页不能有重复 id（上次多加了一份 #scanCtx 就是这种错）
    const all = [...doc.querySelectorAll("[id]")].map((e) => e.id);
    const dup = all.filter((x, i) => all.indexOf(x) !== i);
    assert.deepEqual([...new Set(dup)], [], "不能有重复 id");
  } finally {
    close(ctx);
  }
});

test("参数敏感度是折叠区，默认收起，展开时补一次图表 resize", () => {
  const ctx = makePage();
  try {
    const { doc } = ctx;
    const fold = doc.getElementById("vfySens");
    assert.ok(fold, "应有折叠容器 #vfySens");
    assert.equal(fold.tagName.toLowerCase(), "details");
    assert.equal(fold.open, false, "默认收起：它跟模型打分无关，不该抢主线的视线");
    assert.ok(fold.querySelector("#chartScan"), "双均线热力图在折叠区里");
    assert.ok(fold.querySelector("#btnScan"), "扫描按钮在折叠区里");
    // 收起时 #chartScan 宽度为 0，ECharts 会画成一条线 —— 必须有 toggle 补 resize
    assert.match(js, /vfySens[\s\S]{0,400}toggle/, "折叠区要监听 toggle");
    assert.match(js, /chartScan[\s\S]{0,120}resize|resize\(\)[\s\S]{0,200}chartScan/,
      "展开后必须补 resize，否则热力图是空白");
  } finally {
    close(ctx);
  }
});

test("页签表里没有 gate / scan；overview 叫「策略验证」", () => {
  const ctx = makePage();
  try {
    const { window } = ctx;
    const titles = window.eval("TAB_TITLES");
    const groups = window.eval("TAB_GROUPS");
    const keys = window.eval("TAB_GROUP_KEY");
    assert.equal(titles.overview, "策略验证");
    assert.ok(!("gate" in titles), "TAB_TITLES 不应再有 gate");
    assert.ok(!("scan" in titles), "TAB_TITLES 不应再有 scan");
    assert.equal(groups.overview, "验证");
    assert.ok(!("gate" in groups) && !("scan" in groups));
    assert.equal(keys.overview, "verify", "样本内那一段需要回测参数条");
    assert.ok(!("gate" in keys), "gate 键随面板一起消失");
  } finally {
    close(ctx);
  }
});

test("老书签 #gate / #scan 接到策略验证页，不让链接失效", () => {
  assert.match(js, /hashTab === "gate" \|\| hashTab === "scan"/,
    "老书签必须显式接过来");
  assert.match(js, /hashTab === "scan"[\s\S]{0,200}fold\.open = true/,
    "#scan 要顺手展开参数敏感度，否则跳到页首不知道看哪");
});

test("扫描页不再靠切页回填：同页了就该滚到参数条", () => {
  assert.doesNotMatch(js, /switchTab\("scan"\)/, "scan 已不是页签");
  assert.doesNotMatch(js, /switchTab\("gate"\)/, "gate 已不是页签");
  assert.match(js, /ovSide[\s\S]{0,80}scrollIntoView/,
    "点热力图格子回填参数后，应把视线带回同页的参数条");
});

test("折叠区的文案必须说清「与模型打分无关」", () => {
  assert.match(html, /与上面的模型打分无关/,
    "参数曲面（模型 TopN×持有期）和双均线网格是两个东西，不写明会被当成重复");
  assert.match(js, /固定用双均线（快 \/ 慢线），与上面的模型打分无关/,
    "运行时的标的说明也要带这句");
});
