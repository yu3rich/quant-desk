/**
 * 左下角待办悬浮球：收起是一个球，悬停/点击展开面板。
 *
 * 锁四件事：
 *  1. 有待办时气泡显示条数，没有时球缩小、气泡收起（两种态必须能一眼分开）；
 *  2. 开合走 .on 类，动画曲线是带过冲的阻尼贝塞尔，不是线性；
 *  3. 内容逐条淡入，延迟按序号递增（--i），不是整块一起出现；
 *  4. 跳转 / Esc / 点外部都要收起，否则面板会一直盖在目标页左下角。
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import { makePage, boot, tick, close, readSrc } from "./helpers.mjs";

const css = readSrc("web/style.css");
const js = readSrc("web/app.js");

/** actions 直接喂给 /api/data/hub 的 freshness.actions，其余接口给最小可用桩 */
function makeApi(actions, opts = {}) {
  return (url) => {
    if (url.includes("/api/data/hub")) {
      if (opts.fail) return { ok: false };
      return { ok: true,
        freshness: { ok: true, actions, run: { running: false }, as_of: "2026-12-04",
          quote_cached: 5641, quote_lag: 0,
          snapshot: { loaded: true, count: 5641, as_of: "2026-12-04", lag: 0 },
          dataset: { loaded: true, rows: 1000, date_max: "2026-12-04", lag: 0,
                     label_mode: "rank" },
          model: { trained: true, engine: "lightgbm", age_days: 1, ic: 0.02,
                   ic_ir: 0.1, retrain_due: false } },
        scheduler: {}, runs: [], bulk_workers: 6, sources: {}, llm: {} };
    }
    if (url.includes("/api/universe")) {
      if (opts.fail) return { ok: false };
      return { ok: true, rows: [], total: 5641, cached: 5641, filtered: 0,
               updated: "2026-12-04", target: "2026-12-04", lag: 0, fresh: true };
    }
    if (url.includes("/api/tasks")) {
      return { ok: true, running: false, tasks: [], overall: null, recent: [] };
    }
    if (url.includes("/api/screen/status")) {
      return { ok: true,
        data: { snapshot: { loaded: true, rows: 5641 }, dataset: { loaded: true, rows: 1000 },
                cached_total: 5641, universe_total: 5641, modules: [] },
        model: { trained: true, engine: "lightgbm", meta: { metrics: {} } },
        llm: { enabled: false, configured: false }, planned: [] };
    }
    if (url.includes("/api/screen/freshness")) {
      return { ok: true, snapshot: {}, dataset: {}, model: {}, actions: [],
               run: { running: false, steps: [] } };
    }
    if (url.includes("/api/watchlist")) return { ok: true, items: [], count: 0 };
    if (url.includes("/api/bulk")) return { ok: true, running: false, cached_total: 5641 };
    if (url.includes("/api/logs")) return { ok: true, logs: [], count: 0, facets: {} };
    return { ok: true, batches: [], items: [], rows: [] };
  };
}

/** 三条普通 warn：auto:false 是为了绕开「两项以上补一条汇总」那条逻辑，条数才可数 */
const THREE = [
  { key: "quote", level: "warn", auto: false, text: "行情落后 1 个交易日" },
  { key: "snapshot", level: "warn", auto: false, text: "快照落后 1 个交易日" },
  { key: "calendar", level: "warn", auto: false, text: "交易日历只到 2026-12-31" },
];

test("有待办：气泡显示条数，球是常态大小", async (t) => {
  const ctx = makePage({ api: makeApi(THREE) });
  t.after(() => close(ctx));
  await boot(ctx);
  const { window, doc } = ctx;
  await tick(window, 4);

  const fab = doc.getElementById("todoFab");
  const badge = doc.getElementById("sfTodoCount");
  assert.ok(fab && badge, "应有悬浮球与数量气泡");
  assert.equal(fab.dataset.empty, "0", "有待办时球不该处于空态");
  assert.equal(badge.textContent, "3", `气泡应显示 3，实际 ${badge.textContent}`);
  assert.match(badge.className, /tfab-badge/);
  assert.match(badge.className, /warn/, "有 warn 级待办时气泡走警示色");

  // 条目按序号写 --i，动画延迟靠它递增
  const items = [...doc.querySelectorAll("#sfTodoList .sf-item")];
  assert.equal(items.length, 3);
  items.forEach((el, i) => {
    assert.equal(el.style.getPropertyValue("--i"), String(i), `第 ${i} 条的 --i 应为 ${i}`);
  });
});

test("没有待办：球略缩小、气泡收起", async (t) => {
  const ctx = makePage({ api: makeApi([]) });
  t.after(() => close(ctx));
  await boot(ctx);
  const { window, doc } = ctx;
  await tick(window, 4);

  const fab = doc.getElementById("todoFab");
  const badge = doc.getElementById("sfTodoCount");
  assert.equal(fab.dataset.empty, "1", "无待办时应进入空态（球缩到 86%）");
  assert.equal(badge.textContent, "0");
  assert.match(badge.className, /good/, "无待办用绿色而不是警示色");
  assert.match(doc.getElementById("sfTodoList").textContent, /暂无待办/);
});

test("开合：点击展开、Esc 收起、点外部收起", async (t) => {
  const ctx = makePage({ api: makeApi(THREE) });
  t.after(() => close(ctx));
  await boot(ctx);
  const { window, doc } = ctx;
  await tick(window, 4);

  const fab = doc.getElementById("todoFab"), btn = doc.getElementById("todoFabBtn");
  assert.ok(!fab.classList.contains("on"), "默认收起");
  assert.equal(btn.getAttribute("aria-expanded"), "false");

  btn.click();
  await tick(window, 2);
  assert.ok(fab.classList.contains("on"), "点击应展开");
  assert.equal(btn.getAttribute("aria-expanded"), "true", "展开后 aria-expanded 要跟上");

  doc.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  await tick(window, 2);
  assert.ok(!fab.classList.contains("on"), "Esc 应收起");

  btn.click();
  await tick(window, 2);
  assert.ok(fab.classList.contains("on"), "再次点击应重新展开");
  doc.body.click();
  await tick(window, 2);
  assert.ok(!fab.classList.contains("on"), "点面板外部应收起");
});

test("点待办跳转后收起，不挡目标页", async (t) => {
  const ctx = makePage({ api: makeApi(THREE) });
  t.after(() => close(ctx));
  await boot(ctx);
  const { window, doc } = ctx;
  await tick(window, 4);

  const fab = doc.getElementById("todoFab");
  doc.getElementById("todoFabBtn").click();
  await tick(window, 2);
  assert.ok(fab.classList.contains("on"));

  const item = doc.querySelector("#sfTodoList .sf-item");
  assert.ok(item, "应有待办条目");
  item.click();
  await tick(window, 4);
  assert.ok(!fab.classList.contains("on"), "跳转后必须收起，否则盖住目标页左下角");
});

test("状态读不到：气泡给「!」而不是 0", async (t) => {
  const ctx = makePage({ api: makeApi([], { fail: true }) });
  t.after(() => close(ctx));
  await boot(ctx);
  const { window, doc } = ctx;
  await tick(window, 4);

  const badge = doc.getElementById("sfTodoCount");
  assert.equal(badge.textContent, "!", "读不到状态不等于「今天没事」，不能显示 0");
  assert.match(badge.className, /warn/);
  assert.match(doc.getElementById("sfTodoList").textContent, /读取失败/);
});

test("动画是阻尼回弹 + 内容交错淡入（别被改成线性）", () => {
  const panel = css.match(/\.tfab-panel\{[^}]*\}/);
  assert.ok(panel, "应有 .tfab-panel 规则");
  assert.match(panel[0], /cubic-bezier\(\.34,1\.56,\.64,1\)/, "展开/收起要带过冲的阻尼曲线");
  assert.match(panel[0], /border-radius:14px/, "通知卡的圆角");
  assert.match(panel[0], /box-shadow:0 24px 56px/, "浮在内容之上要够重的投影");

  // 四条方向组合各有一个弹出原点：球在左下就往右上长，拖到右上就往左下长
  for (const px of ["r", "l"]) {
    for (const py of ["up", "down"]) {
      const re = new RegExp('\\.tfab\\[data-px="' + px + '"\\]\\[data-py="' + py +
        '"\\] \\.tfab-panel\\{transform-origin');
      assert.match(css, re, `缺方向组合：px=${px} py=${py}`);
    }
  }
  assert.match(css, /\.tfab\[data-px="r"\] \.tfab-panel\{left:0/, "球在左，面板向右展开");
  assert.match(css, /\.tfab\[data-px="l"\] \.tfab-panel\{right:0/, "球在右，面板向左展开");
  assert.match(css, /\.tfab\[data-py="up"\] \.tfab-panel\{bottom:calc\(100% \+ 12px\)/, "球在下，面板向上弹");
  assert.match(css, /\.tfab\[data-py="down"\] \.tfab-panel\{top:calc\(100% \+ 12px\)/, "球在上，面板向下弹");

  const item = css.match(/\.tfab\.on \.sf-item\{[^}]*\}/);
  assert.ok(item, "应有逐条入场动画");
  assert.match(item[0], /animation-delay:calc\(var\(--i,0\) \* 42ms\)/, "延迟要按序号递增");
  assert.match(item[0], /cubic-bezier/, "入场也要缓动，不能用默认 linear");

  // 只要求「这条规则里出现了 --s:.86」：规则后面还跟着 color，不能钉死成 --s:.86}
  assert.match(css, /\.tfab\[data-empty="1"\] \.tfab-btn\{[^}]*--s:\.86/,
    "无待办时球要略缩小");
  assert.match(css, /\.tfab\[data-empty="1"\] \.tfab-badge\{[^}]*opacity:0/,
    "无待办时气泡要收起");
});

test("空态收缩进侧边：悬停/聚焦/展开/拖动都要放行", () => {
  // 判断全落在球自己身上：容器是 pointer-events:none，靠容器的 :hover / :has 不可靠
  assert.match(css, /\.tfab\[data-empty="1"\]:not\(\.on\):not\(\.drag\) \.tfab-btn\{--tuck:1\}/,
    "空态（且未展开、未拖动）要收进侧边");
  assert.match(css, /\.tfab\[data-empty="1"\]:not\(\.on\):not\(\.drag\) \.tfab-btn:hover\{--tuck:0\}/,
    "悬停要滑出来");
  assert.match(css, /\.tfab\[data-empty="1"\]:not\(\.on\):not\(\.drag\) \.tfab-btn:focus-visible\{--tuck:0\}/,
    "键盘聚焦要滑出来");
  assert.doesNotMatch(css, /\.tfab-btn:focus\{--tuck:0\}/,
    "不能用 :focus —— 鼠标点一下按钮就永久不收缩了");
  assert.doesNotMatch(css, /:not\(:has\(/, "别依赖 :has 判容器状态，实测不触发");
  assert.match(css, /\.tfab\{[^}]*pointer-events:none/,
    "容器要让位，否则球缩走后原地留一块看不见的挡板");
  assert.match(css, /\.tfab-btn\{[^}]*pointer-events:auto/, "球自己得接住事件");
  assert.match(css, /\.tfab\[data-empty="1"\]:not\(\.on\):not\(\.drag\)\.hot \.tfab-btn\{--tuck:0\}/,
    "边缘热区要能把球叫出来（不能只靠 :hover，球滑出后 hover 会丢）");
  assert.match(js, /addEventListener\("pointermove"/, "热区靠 pointermove 算，不靠 :hover");
  assert.match(js, /const TFAB_HOT = 28/, "热区宽度是个常量，别散落魔数");
  assert.match(js, /if \(!was\) open\(\)/, "只在刚进入热区时叫一次，否则延迟被不断重置、面板永远弹不出来");

  const btn = css.match(/\.tfab-btn\{[^}]*\}/)[0];
  assert.match(btn, /--tuck:0/, "默认不收缩");
  assert.match(btn, /translateX\(calc\(var\(--tuck\) \* var\(--tk\)\)\)/,
    "收缩位移要和缩放落在同一条 transform 上，否则互相覆盖");
  assert.match(btn, /scale\(var\(--s\)\)/);

  assert.match(css, /\.tfab\{[^}]*--tk:-34px/, "默认往左边收");
  assert.match(css, /\.tfab\[data-side="right"\]\{--tk:34px\}/, "贴右边时反向收");
  // 触屏没有 hover，收多了就点不到
  assert.match(css, /@media \(hover:none\)\{[\s\S]*?--tk:-24px/);
});

test("拖动：拖走、吸附到最近的边、位置记进 localStorage", async (t) => {
  const ctx = makePage({ api: makeApi(THREE) });
  t.after(() => close(ctx));
  await boot(ctx);
  const { window, doc } = ctx;
  await tick(window, 4);

  const fab = doc.getElementById("todoFab"), btn = doc.getElementById("todoFabBtn");
  assert.equal(fab.dataset.side, "left", "没有记录时默认贴左边");
  assert.ok(fab.style.left && fab.style.top, "位置由 JS 写成 inline style");

  // jsdom 没有 PointerEvent 构造器，手搓一个带坐标的 Event 就够用了
  const ptr = (type, x, y) => {
    const e = new window.Event(type, { bubbles: true, cancelable: true });
    e.clientX = x; e.clientY = y; e.pointerType = "mouse"; e.button = 0; e.pointerId = 1;
    btn.dispatchEvent(e);
  };
  ptr("pointerdown", 100, 700);
  ptr("pointermove", 800, 400);   // 拖到右半边
  ptr("pointerup", 800, 400);
  await tick(window, 2);

  assert.equal(fab.dataset.side, "right", "拖到右半边松手要吸附到右边");
  assert.equal(parseInt(fab.style.left, 10), 1024 - 48 - 12, "贴右边留 12px");
  assert.equal(fab.dataset.px, "l", "球在右边，面板要往左展开");
  assert.equal(fab.dataset.py, "up", "球在下半屏，面板要往上弹");

  const st = JSON.parse(window.localStorage.getItem("qd_todo_fab"));
  assert.equal(st.side, "right", "位置要落盘，下次打开还在原处");
  assert.ok(typeof st.ry === "number" && st.ry >= 0 && st.ry <= 1, "竖直位置按比例存，换屏宽也不会跑出视口");
});

test("拖动不会顺手把面板开一次", async (t) => {
  const ctx = makePage({ api: makeApi(THREE) });
  t.after(() => close(ctx));
  await boot(ctx);
  const { window, doc } = ctx;
  await tick(window, 4);

  const fab = doc.getElementById("todoFab"), btn = doc.getElementById("todoFabBtn");
  const ptr = (type, x, y) => {
    const e = new window.Event(type, { bubbles: true, cancelable: true });
    e.clientX = x; e.clientY = y; e.pointerType = "mouse"; e.button = 0; e.pointerId = 1;
    btn.dispatchEvent(e);
  };
  ptr("pointerdown", 100, 700);
  ptr("pointermove", 300, 500);
  ptr("pointerup", 300, 500);
  await tick(window, 2);

  btn.click();    // 浏览器在 pointerup 后会补一个 click，这里模拟它
  await tick(window, 2);
  assert.ok(!fab.classList.contains("on"), "松手后那一下 click 不能把面板打开");
});
