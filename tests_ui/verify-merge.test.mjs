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
import { makePage, close, boot, readSrc } from "./helpers.mjs";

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

test("两段做成顶部标签 + ③ 仍是折叠区：标题齐、顺序对", () => {
  const ctx = makePage();
  try {
    const { doc } = ctx;
    const panel = doc.querySelector('[data-panel="overview"]');
    assert.ok(panel, "应有策略验证面板");
    // 子代选择器，别用后代：summary 里的 <span>对<b>当前标的</b>扫快慢线…</span>
    // 也含 <b>，用后代选择器会把那个小标签当成第四段标题
    const heads = [...panel.querySelectorAll(".vfy-tab > b, .vfy-fold > summary > b")]
      .map((e) => e.textContent.trim());
    assert.equal(heads.length, 3, "应有三段标题（实际：%s）", heads.join(" / "));
    assert.match(heads[0], /样本内/);
    assert.match(heads[1], /样本外/);
    assert.match(heads[2], /参数敏感度/);
    // 前两个是分页标签，第三个不是 —— ③ 是折叠区，不该被做成第三个标签
    const tabs = [...panel.querySelectorAll("[data-vfytab]")].map((b) => b.dataset.vfytab);
    assert.deepEqual(tabs, ["in", "out"], "标签只有样本内 / 样本外两个");
    assert.equal(panel.querySelectorAll(".vfy-pane").length, 2, "两个面板容器");
  } finally {
    close(ctx);
  }
});

test("两个标签对应两个面板，默认只显示样本内", () => {
  const ctx = makePage();
  try {
    const { doc } = ctx;
    const paneIn = doc.querySelector('[data-vfypane="in"]');
    const paneOut = doc.querySelector('[data-vfypane="out"]');
    assert.ok(paneIn && paneOut, "两个面板容器都要在");
    assert.ok(paneIn.classList.contains("on"), "默认显示样本内");
    assert.equal(paneOut.hidden, true, "样本外默认收起（hidden 管无障碍语义）");
    // 标签与面板要真的对得上（aria-controls 指错就是屏幕阅读器读到另一个面板）
    for (const b of doc.querySelectorAll("[data-vfytab]")) {
      const id = b.getAttribute("aria-controls");
      const pane = doc.getElementById(id);
      assert.ok(pane, "aria-controls 指向不存在的 " + id);
      assert.equal(pane.dataset.vfypane, b.dataset.vfytab, "标签与面板要一一对应");
    }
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
                   "gtWarns", "gtEvid", "gtChart", "gtWin", "gtSurf", "gtSeg", "gtExp"],
      "③ 参数敏感度": ["scanCtx", "scanFast", "scanSlow", "btnScan", "chartScan"],
    };
    for (const [seg, ids] of Object.entries(need)) {
      for (const id of ids) {
        const el = panel.querySelector("#" + id);
        assert.ok(el, seg + " 缺容器 #" + id + "（搬家时掉了？）");
      }
    }
    // 两段的容器不能串门：样本内的容器跑到样本外标签里，切标签就会露出来
    const paneIn = panel.querySelector('[data-vfypane="in"]');
    const paneOut = panel.querySelector('[data-vfypane="out"]');
    for (const id of need["① 样本内"]) {
      assert.ok(paneIn.querySelector("#" + id), "#" + id + " 应在样本内面板里");
    }
    for (const id of need["② 样本外"]) {
      assert.ok(paneOut.querySelector("#" + id), "#" + id + " 应在样本外面板里");
    }
    // 折叠区在两个标签之外：切标签不该把它带走，也不该被复制两份
    const fold = panel.querySelector("#vfySens");
    assert.ok(!paneIn.contains(fold) && !paneOut.contains(fold), "折叠区在标签之外");
    // 全页不能有重复 id（上次多加了一份 #scanCtx 就是这种错）
    const all = [...doc.querySelectorAll("[id]")].map((e) => e.id);
    const dup = all.filter((x, i) => all.indexOf(x) !== i);
    assert.deepEqual([...new Set(dup)], [], "不能有重复 id");
  } finally {
    close(ctx);
  }
});

test("切标签：显示对调、地址栏跟着走、样本外图表补 resize", async () => {
  const ctx = makePage();
  try {
    const { window, doc } = ctx;
    const paneIn = doc.querySelector('[data-vfypane="in"]');
    const paneOut = doc.querySelector('[data-vfypane="out"]');
    window.vfyTab("out");
    assert.equal(paneIn.hidden, true, "切到样本外后样本内要收起");
    assert.equal(paneOut.hidden, false, "样本外要显示出来");
    assert.equal(window.eval("VFY.tab"), "out");
    assert.equal(doc.getElementById("vfyTabOut").getAttribute("aria-selected"), "true");
    // 地址栏写成 #gate：分享出去的链接要能落在样本外那一段
    assert.equal(window.location.hash, "#gate");
    window.vfyTab("in");
    assert.equal(paneIn.hidden, false);
    assert.equal(paneOut.hidden, true);
    assert.equal(window.location.hash, "#overview");
    // 隐藏容器里初始化的 ECharts 宽度是 0 —— 切回来必须补 resize
    assert.match(readSrc("web/app.js"),
      /resizeIn\('\[data-vfypane="' \+ w \+ '"\]'\)/,
      "切标签后要给新显示的面板补 resize");
  } finally {
    close(ctx);
  }
});

test("回测参数条挂在样本内的左列，切走再回来还在原位", async () => {
  // 这里必须真的跑一遍 init：参数条的挂载发生在 switchTab 里，
  // 不 init 它就还在页顶的 #btSlot，测不出「挂错地方」。
  // 桩件给最小可用响应：股票池没兜底会在 renderPool 里用 undefined.map 崩掉。
  const ctx = makePage({
    api: (url) => {
      if (url.includes("/api/watchlist")) {
        return { ok: true, items: [], count: 0, default: "", updated: "—" };
      }
      if (url.includes("/api/screen/freshness")) {
        return { ok: true, snapshot: {}, dataset: { label_mode: "rank" }, model: {},
          actions: [], run: { running: false, steps: [] } };
      }
      if (url.includes("/api/screen/status")) {
        return { ok: true, data: { snapshot: { loaded: true, rows: 0 },
          dataset: { loaded: true, rows: 0 }, cached_total: 0, universe_total: 0,
          modules: [] }, model: { trained: false, meta: {} }, llm: { enabled: false },
          planned: [] };
      }
      return { ok: true, items: [], rows: [], count: 0 };
    },
  });
  try {
    const { window, doc } = ctx;
    await boot(ctx);
    // 首页默认是选股工作台，参数条还在页顶的 #btSlot；进策略验证才挂到左列。
    // 先把「上一次回测结果」塞成与当前参数同指纹，免得 switchTab 顺手发起一次
    // 真回测 —— 那个 promise 会在用例结束后才 reject，变成 flaky 的假失败。
    window.eval("S.last = {}; S.fp = btFingerprint();");
    window.switchTab("overview");
    const bar = doc.getElementById("btBar");
    assert.ok(bar, "参数条节点必须只有一个");
    assert.ok(doc.getElementById("ovSide").contains(bar), "参数条挂在样本内的左列");
    assert.equal(doc.querySelectorAll("#btBar").length, 1, "不能复制出第二份参数条");
    // 切到样本外再切回来：节点跟着面板一起隐藏/显示，不能被甩回页顶的 #btSlot
    window.vfyTab("out");
    assert.ok(doc.getElementById("ovSide").contains(bar), "切标签不该搬动参数条");
    window.vfyTab("in");
    assert.ok(doc.getElementById("ovSide").contains(bar), "切回来仍在原位");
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
  // #gate 原来是「验收门槛」那一页，现在必须落到「② 样本外」标签上，
  // 而不是落到页首让人自己找 —— 那和链接失效没区别
  assert.match(js, /hashTab === "gate"\) vfyTab\("out"/,
    "#gate 要切到样本外标签");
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
