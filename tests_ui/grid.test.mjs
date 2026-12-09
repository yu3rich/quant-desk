/**
 * 12 / 4 栅格规范的静态验收。
 *
 * 规范的核心命题是「元素位置由起始列 + 跨列数推导，不是拍一个像素值」。
 * 落到 CSS 上只有三条能静态检查的硬约束：
 *   1. 列数必须是 12 的因数（2 / 3 / 4 / 6 / 12）—— 12 除不尽 5，5 等分的
 *      边界永远压不上列线；auto-fit 更糟，列数交给浏览器决定。
 *   2. 外边距与槽宽必须走 8pt 令牌。规范里的「内容区上限」只加在长文页上：
 *      数据页填满窗口（2560 屏上限 1200 会左右各空 500+px）。
 *   3. 窄屏降成单列时，子元素的 grid-column:span N 必须归零 —— 否则在 1 列
 *      网格里会撑出 N 条隐式列，宽度塌成 1/N。这一条是实际踩过的：改完栅格
 *      后 390 档整页横溢 133px，根因就是 .main 的 margin:auto 在 column 方向
 *      取消了 stretch，加上 span 没归零。
 *
 * 真机上的列线位置由 tests_ui/probe.mjs 测量（scrollWidth === clientWidth）。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { readSrc } from "./helpers.mjs";

const css = readSrc("web/style.css");

/** 12 的无损拆分：所有能整除 12 的列数。 */
const OK_COLS = new Set([2, 3, 4, 6, 12]);

/* 豁免：卡片内部的「项数由数据决定」的网格。
 * 规范第 6 节只约束「卡片外框占 span 列」，卡片内部的网格不在 12 列栅格管辖内。
 * 这些容器的项数在 3~20 之间浮动，固定列数会在项数少时留大片空洞、多时挤成
 * 两行；auto-fit 是唯一正确的解法。豁免必须写明理由 —— 新增的 auto-fit 仍然
 * 会被拦下，不允许默默放行。 */
const AUTO_OK = {
  "scr-fac-groups": "因子小格，项数 20+，固定列数会折成五行",
  "mkx-kv": "键值对，4~8 项由数据决定",
  "attr-wrap": "归因卡，项数由分组数决定",
  "bear-grid": "空头辩护卡，2~4 项",
  "zt-stats": "涨停统计小格，6~8 项",
};

/* 豁免：指标带。gap:1px + 底色连成一条连续带，本质是一张表格而不是 5 张独立卡；
 * 5 项在 12 列里没有等宽拆分（3+3+2+2+2 会破坏「连成一条」的视觉）。 */
const REPEAT_OK = { "pk-kpis": "5 格指标带，gap:1px 连成一条，不是独立卡片的栅格" };

/** 把 @media 块连同块体切出来（支持一层嵌套）。 */
function mediaBlocks(src) {
  const out = [];
  const re = /@media[^{]*\{/g;
  let m;
  while ((m = re.exec(src))) {
    const start = m.index + m[0].length;
    let d = 1;
    let i = start;
    while (i < src.length && d > 0) {
      if (src[i] === "{") d++;
      else if (src[i] === "}") d--;
      i++;
    }
    out.push({ head: m[0].replace(/\{$/, "").trim(), body: src.slice(start, i - 1) });
    re.lastIndex = i;
  }
  return out;
}

/** 去掉所有 @media 块，只剩基础规则（用来找「桌面怎么写」）。 */
function stripMedia(src) {
  let out = "";
  let i = 0;
  const re = /@media[^{]*\{/g;
  let m;
  while ((m = re.exec(src))) {
    out += src.slice(i, m.index);
    let d = 1;
    let j = m.index + m[0].length;
    while (j < src.length && d > 0) {
      if (src[j] === "{") d++;
      else if (src[j] === "}") d--;
      j++;
    }
    i = j;
    re.lastIndex = j;
  }
  return out + src.slice(i);
}

test("列数只能是 12 的因数：2 / 3 / 4 / 6 / 12", () => {
  const bad = [];
  for (const m of css.matchAll(/([^{}]+)\{[^}]*grid-template-columns\s*:\s*repeat\(\s*(\d+)/g)) {
    const sel = m[1].trim().split("\n").pop().trim();
    const n = Number(m[2]);
    if (OK_COLS.has(n)) continue;
    if (Object.keys(REPEAT_OK).some((k) => sel.includes(k))) continue;
    bad.push(n + "（" + sel.slice(0, 40) + "）");
  }
  assert.deepEqual(bad, [],
    "出现 12 除不尽的列数 —— 这一行的元素边界永远压不上列线");
});

test("禁止 auto-fit / auto-fill：列数不能交给浏览器决定", () => {
  const bad = [];
  for (const m of css.matchAll(/([^{}]+)\{[^}]*grid-template-columns\s*:[^;}]*auto-(fit|fill)/g)) {
    const sel = m[1].trim().split("\n").pop().trim();
    if (Object.keys(AUTO_OK).some((k) => sel.includes(k))) continue;
    bad.push(sel.slice(0, 46));
  }
  assert.deepEqual(bad, [],
    "auto-fit/auto-fill 会让列数随窗口漂，等于放弃列线（要豁免请写进 AUTO_OK 并说明理由）");
});

test("槽宽 / 外边距走 8pt 令牌，数据页填满窗口、长文页收窄", () => {
  assert.match(css, /--grid-g:\s*24px/, "桌面槽宽 24（8pt 基准）");
  assert.match(css, /--grid-g-sm:\s*16px/, "手机槽宽 16");
  assert.match(css, /--grid-m:\s*32px/, "桌面外边距 32");
  assert.match(css, /--grid-m-sm:\s*16px/, "手机外边距 16");
  assert.match(css, /\.main\{[^}]*padding:16px var\(--grid-m\)/,
    ".main 的左右外边距要走 --grid-m 令牌");
  // 数据页必须填满：2560 屏上全局 max-width:1200 会左右各空 526 / 535px。
  // 规范里那条上限是给阅读型页面定的，不是给表格的。
  assert.doesNotMatch(css, /\.main\{[^}]*max-width/,
    "数据页不能有内容区上限 —— 表格、候选榜靠横向铺开才看得清");
  assert.match(css, /--read-max:\s*1200px/, "长文页的阅读宽度要作为令牌存在");
  assert.match(css, /\.panel\[data-panel="about"\]\.on[^{]*\{[^}]*max-width:var\(--read-max\)/,
    "关于 / 术语是成段说明，必须有阅读宽度上限，否则一行一百多字");
});

test("手机断点存在，且块内不出现 3 等分 / 6 等分", () => {
  const mob = mediaBlocks(css).filter((b) => /max-width:\s*767px/.test(b.head));
  assert.equal(mob.length, 1, "要有且只有一个 768 以下的手机断点");
  for (const b of mob) {
    const cols = [...b.body.matchAll(/repeat\(\s*(\d+)/g)].map((x) => Number(x[1]));
    const illegal = cols.filter((n) => n !== 2 && n !== 4 && n !== 12);
    assert.deepEqual(illegal, [],
      "手机 4 列体系下只允许 4（整宽）与 2+2 —— 4 除不尽 3");
  }
});

test("单列降级必须同时把 span 归零", () => {
  // 这些容器在基础规则里给子元素写了 grid-column:span N。
  // 一旦某个媒体查询把它们降成单列，同一块里必须出现 grid-column:auto。
  const SPANNED = ["ov-top", "rt-cols", "stk-split", "jn-split", "ab-wrap",
    "mkp-split", "zt-cols", "mkx-row"];
  const blocks = mediaBlocks(css);
  const bad = [];
  for (const cls of SPANNED) {
    const re = new RegExp("\\." + cls + "\\{[^}]*grid-template-columns:\\s*minmax\\(0,\\s*1fr\\)");
    for (const b of blocks) {
      if (!re.test(b.body)) continue;
      if (!/grid-column\s*:\s*auto/.test(b.body)) bad.push(cls + " @ " + b.head);
    }
  }
  assert.deepEqual(bad, [],
    "降成单列却没归零 span：1 列网格里 span 8 会撑出 8 条隐式列，宽度塌成 1/8");
});

test("横向滚动的指数卡也要归零 span", () => {
  // .mk-idx-row 在窄屏改成 auto-flow:column 横向滚动，此时 grid-column:span
  // 与 grid-auto-columns 打架，同样会撑宽。
  const blocks = mediaBlocks(css);
  const hit = blocks.filter((b) => /\.mk-idx-row\{[^}]*grid-auto-flow:column/.test(b.body));
  assert.ok(hit.length >= 1, "指数卡在窄屏要能横向滚动");
  for (const b of hit) {
    assert.match(b.body, /grid-column\s*:\s*auto/,
      b.head + " 里指数卡改成横向滚动，但 span 没归零");
  }
});

test("5 个指数卡走 3+3+2+2+2，不是 5 等分", () => {
  assert.doesNotMatch(css, /\.mk-idx-row\{[^}]*repeat\(5/,
    "12 除不尽 5，5 等分的列线谁也压不上");
  assert.match(css, /\.mk-idx-row\{[^}]*repeat\(12/,
    "改成 12 列模板后按 span 分配");
  const seg = css.slice(css.indexOf(".mk-idx-row{"));
  assert.match(seg, /\.mk-idx-row>\.mk-idx\{grid-column:span 2\}/, "后三个占 2 列");
  assert.match(seg, /\.mk-idx-row>\.mk-idx:nth-child\(1\)/, "前两个占 3 列");
});

test("分段归因的窄表在子块内滚动，不撑破父级", () => {
  assert.match(css, /\.gt-seg>div\{[^}]*overflow-x:auto/,
    "4 列表的 min-content 约 400px，半宽列里必须自己滚");
});

test("基础规则里的 3 等分，手机块必须收掉", () => {
  // 3 等分在桌面是合法拆分（12 = 4+4+4），所以规则留在基础样式里。
  // 但手机 4 列体系下 3 等分是红线（4 除不尽 3），而且每格只剩 ~105px ——
  // 「名称 + 数值 + 门槛」这类窄格的 min-content 在 140~215px，不是挤成一团，
  // 是把父级顶出去：390 档实测 .gt-checks 溢出 31px、.zt-lamps 溢出 16px。
  // 这条测试就是防「基础样式加了 3 等分、忘了在手机块收」—— 探针能抓到，
  // 但那是跑完 15 页 × 4 档才发现，代价高得多。
  const CARD_OK = {
    "scr-layers": "候选榜展开行内部的三层链路，卡片 282px，另有 .drawer 单列覆盖",
    "scr-form": "筛选表单字段，宽高由控件自身约束，不参与页面栅格",
    "scr-plan": "候选榜买入计划的三格提示，卡片内部",
  };
  const base = stripMedia(css);
  const mob = mediaBlocks(css).filter((b) => /max-width:\s*767px/.test(b.head));
  assert.equal(mob.length, 1, "手机块只有一个，否则覆盖关系要重新捋");
  const mobBody = mob[0].body;
  const bad = [];
  for (const m of base.matchAll(/([^{}]+)\{[^}]*grid-template-columns\s*:\s*repeat\(\s*3/g)) {
    const sel = m[1].trim().split("\n").pop().trim();
    if (Object.keys(CARD_OK).some((k) => sel.includes(k))) continue;
    // 手机块里提到这个选择器就算收过（可能是改列数，也可能是整宽堆叠）
    const cls = (sel.match(/\.[\w-]+/) || [""])[0];
    if (cls && !mobBody.includes(cls)) bad.push(sel.slice(0, 46));
  }
  assert.deepEqual(bad, [],
    "这些容器在桌面是 3 等分，手机块里没有覆盖 —— 窄屏每格约 105px，会被内容顶破");
});
