/**
 * 顶栏 GitHub 仓库胶囊回归。
 *
 * 设计意图（别退化成实现细节断言）：
 *  - 这是「常显入口」：不能被塞进按页面分组显隐的 .chips[data-ctx] 里，
 *    否则切到回测 / 数据中心等分组时链接就消失了；
 *  - 外链必须新标签页打开并带 noopener，不能把本地工作台导航走；
 *  - 提示走统一 #termPop（data-tip），原生 title 全站保持 0；
 *  - 不带任何凭据，token 只用于本机 push，绝不落在前端资源里。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { makePage, close, readSrc } from "./helpers.mjs";

const css = readSrc("web/style.css");
const html = readSrc("web/index.html");
const REPO = "https://github.com/yu3rich/quant-desk";

function page() {
  // 只测静态结构；全部接口回 ok:false，让初始化里的异步加载尽早退出。
  return makePage({ api: () => ({ ok: false }) });
}

test("顶栏仓库胶囊：地址、外链、常显、统一气泡", () => {
  const ctx = page();
  try {
    const d = ctx.doc;
    const el = d.querySelector("#chipGithub");
    assert.ok(el, "顶栏存在 GitHub 仓库标签");
    assert.equal(d.querySelectorAll("#chipGithub").length, 1, "标签 id 不重复");
    assert.equal(el.tagName, "A", "是可点击的链接");
    assert.match(el.className, /\bchip\b/, "沿用胶囊样式");
    assert.equal(el.getAttribute("href"), REPO, "指向本项目仓库");
    assert.equal(el.getAttribute("target"), "_blank", "新标签页打开，不导航走工作台");
    assert.match(el.getAttribute("rel") || "", /noopener/, "外链带 noopener");
    assert.match(el.getAttribute("rel") || "", /noreferrer/, "外链带 noreferrer");
    assert.match(el.getAttribute("aria-label") || "", /GitHub/, "有可访问名称");
    assert.match(el.textContent, /GitHub/, "标签文案是 GitHub");

    // 常显：既不放在 data-ctx 容器里，也不在 CSS 里被按分组隐藏
    assert.equal(el.closest("[data-ctx]"), null, "不随页面分组显隐");
    assert.ok(el.parentElement.classList.contains("topbar"), "是顶栏直接子元素");
    assert.equal(el.parentElement.querySelector("#sysLed") !== null, true,
      "与状态灯同处顶栏，位于右上角标签区");
    assert.ok(!/#chipGithub[^{]*\{[^}]*display\s*:\s*none/.test(css),
      "CSS 不藏这个标签");

    // 悬停说明统一 #termPop，全站不出现原生 title
    assert.match(el.dataset.tip || "", /yu3rich\/quant-desk/, "气泡里给完整仓库地址");
    assert.match(el.dataset.tipName || "", /仓库/, "气泡有标题");
    assert.equal(el.hasAttribute("title"), false, "标签不用原生 title");
    assert.equal(d.querySelectorAll("[title]").length, 0, "全站原生 title 仍为 0");

    // 页面上绝不出现任何 GitHub 凭据
    assert.ok(!/github_pat_|ghp_[A-Za-z0-9]{20,}/.test(html), "HTML 里没有 token");
    assert.ok(!/github_pat_|ghp_[A-Za-z0-9]{20,}/.test(css), "CSS 里没有 token");
  } finally {
    close(ctx);
  }
});

test("仓库胶囊样式：默认与胶囊同款，悬停/键盘焦点有反馈", () => {
  assert.match(css, /a\.chip\.gh\{[^}]*text-decoration:none/, "链接去掉下划线");
  assert.match(css, /a\.chip\.gh::after\{[^}]*content:"↗"/, "外链箭头用伪元素");
  assert.match(css, /a\.chip\.gh:hover\{[^}]*border-color:var\(--blue\)/, "悬停变蓝");
  assert.match(css, /a\.chip\.gh:focus-visible\{[^}]*outline/, "键盘焦点有轮廓");
  // 样式只按 class 写在基础区，不为它新增任何断点覆盖（新增媒体查询禁用 980/860/400）
  assert.ok(!/#chipGithub/.test(css), "没有为它新增按 id 的媒体查询规则");
  assert.match(css, /\.chips\[data-ctx="screen"\],\.chips\[data-ctx="backtest"\]\{display:none\}/,
    "按分组隐藏的仍是原来的两个胶囊容器");
});

test("顶栏 DOM 顺序：胶囊在状态灯之前，两个分组容器之外", () => {
  const ctx = page();
  try {
    const d = ctx.doc;
    const bar = d.querySelector(".topbar");
    const kids = Array.from(bar.children);
    const iGithub = kids.findIndex((x) => x.id === "chipGithub");
    const iLed = kids.findIndex((x) => x.id === "sysLed");
    assert.ok(iGithub >= 0 && iLed > iGithub, "GitHub 标签在状态灯左侧");
    const ctxBoxes = kids.filter((x) => x.hasAttribute("data-ctx"));
    assert.equal(ctxBoxes.length, 2, "分组胶囊容器仍是两个");
    assert.ok(ctxBoxes.every((x) => !x.contains(d.querySelector("#chipGithub"))),
      "链接不在任何分组容器里");
  } finally {
    close(ctx);
  }
});
