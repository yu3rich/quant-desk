/**
 * 板块角标回归：候选榜与选股历史的股票名称前，统一挂单字板块标识。
 *
 * 以前两处各自 esc(name)，加了角标后必须保证：
 *  - 口径跟 universe.market_of() 一致（科 / 沪 / 创 / 深 / 北）；
 *  - 选股历史的旧存档没有 market 字段，仍要按代码前缀判，不能整列空白；
 *  - 全称走 data-tip + #termPop，原生 title 全站保持 0。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { makePage, close, readSrc } from "./helpers.mjs";

const css = readSrc("web/style.css");

function newPage() {
  // 本文件只测同步渲染。全部接口回 ok:false，让分时 / 辩护 / 档案这些
  // 异步加载尽早退出，避免测试结束后还在跑（会产生一条 unhandledRejection）。
  return makePage({ api: () => ({ ok: false }) });
}

test("板块判定：五个板块 + 后端 market 优先 + 旧存档按代码兜底", () => {
  const ctx = newPage();
  try {
    const w = ctx.window;
    const cases = [
      ["688111", "", "科", "科创板"],
      ["689009", "", "科", "科创板"],
      ["600000", "", "沪", "沪市主板"],
      ["000001", "", "深", "深市主板"],
      ["002594", "", "深", "深市主板"],
      ["300750", "", "创", "创业板"],
      ["301127", "", "创", "创业板"],
      ["430047", "", "北", "北交所"],
      ["830799", "", "北", "北交所"],
      ["920819", "", "北", "北交所"],
      ["900901", "", "", ""],       // B 股：不属于 A 股板块
      ["", "", "", ""],
    ];
    for (const [code, market, tag, full] of cases) {
      const got = w.eval("boardTag")(code, market);
      assert.equal(got.tag, tag, `${code} 的角标`);
      assert.equal(got.full, full, `${code} 的全称`);
    }
    // 后端字段优先：代码前缀和字段冲突时信字段（数据更权威）
    const hit = w.eval("boardTag")("688111", "沪市主板");
    // 跨 jsdom realm 的对象不能直接 deepEqual（原型不同），逐字段比。
    assert.equal(hit.tag, "沪", "market 字段优先于代码前缀");
    assert.equal(hit.full, "沪市主板");
  } finally {
    close(ctx);
  }
});

test("名称前挂角标：全称进 data-tip，不写原生 title", () => {
  const ctx = newPage();
  try {
    const w = ctx.window;
    const tpl = ctx.doc.createElement("div");
    tpl.innerHTML = w.eval("boardName")("688111", "金山办公", "科创板");
    const bd = tpl.querySelector(".bd");
    assert.ok(bd, "有角标元素");
    assert.equal(bd.textContent, "科");
    assert.equal(bd.getAttribute("data-tip"), "科创板");
    assert.equal(tpl.textContent, "科金山办公", "角标在名称前面");
    assert.equal(tpl.querySelectorAll("[title]").length, 0, "不用原生 title");

    tpl.innerHTML = w.eval("boardName")("900901", "B 股票", "");
    assert.equal(tpl.querySelector(".bd"), null, "非 A 股板块不加角标");
    assert.equal(tpl.textContent, "B 股票");

    // 样式确实存在：只加类名不写样式等于没加
    assert.match(css, /\.bd\{[^}]*background:var\(--blue-soft\)/);
    assert.match(css, /\.bd\{[^}]*color:var\(--blue\)/);
  } finally {
    close(ctx);
  }
});

test("候选榜：名称列带板块角标", () => {
  const ctx = newPage();
  try {
    const w = ctx.window;
    w.eval("SCR.candidates = " + JSON.stringify([
      { code: "688111", name: "金山办公", market: "科创板", rank: 1, close: 300 },
      { code: "300750", name: "宁德时代", market: "创业板", rank: 2, close: 200 },
      { code: "600000", name: "浦发银行", rank: 3, close: 10 },
    ]) + "; SCR.llmRows = null; SCR.llmMode = \"\"; SCR.detail = new Set();");
    w.renderScrRows();
    const trs = ctx.doc.querySelectorAll("#scrBody tr");
    assert.equal(trs.length, 3);
    const tags = Array.from(trs).map((tr) => {
      const td = tr.querySelectorAll("td")[2];
      const b = td.querySelector(".bd");
      return b ? b.textContent : "";
    });
    assert.deepEqual(tags, ["科", "创", "沪"], "候选榜三行依次是科 / 创 / 沪");
    assert.match(trs[2].querySelectorAll("td")[2].textContent, /浦发银行/);
  } finally {
    close(ctx);
  }
});

test("选股历史：明细行与展开行都带板块角标（旧存档缺 market 也能判）", () => {
  const ctx = newPage();
  try {
    const w = ctx.window;
    const batch = {
      as_of: "2026-12-01", recorded_at: "2026-12-01 16:00:00", last_date: "2026-12-02",
      count: 3, avg_chg: 1.2, win: 2, scored: 3,
      horizons: { 5: { ret: 1.2, excess: 0.4 } },
      picks: [
        { code: "688111", name: "金山办公", rank: 1, chg: 1.2, h: { 5: 1.2 },
          industry: "软件", score: 0.8, rec_close: 300, last_close: 303 },
        { code: "300750", name: "宁德时代", rank: 2, chg: 0.6, h: { 5: 0.6 },
          industry: "电力设备", score: 0.7, rec_close: 200, last_close: 201 },
        // 旧存档：没有 market 字段，只能按代码前缀判
        { code: "600000", name: "浦发银行", rank: 3, chg: -0.2, h: { 5: -0.2 },
          industry: "银行", score: 0.5, rec_close: 10, last_close: 10 },
      ],
    };
    w.eval("PK.sort = \"rank\"; PK.open = \"688111\"; PK.bear = null; PK.sel = \"\";");
    w.renderPicks({ batches: [batch], total_batches: 1, total_rows: 3, shown: 1 });

    const rows = ctx.doc.querySelectorAll("#pkDetail .pk-tbl tbody tr.pk-line");
    assert.equal(rows.length, 3);
    const tags = Array.from(rows).map((tr) => {
      const b = tr.querySelectorAll("td")[2].querySelector(".bd");
      return b ? b.textContent : "";
    });
    assert.deepEqual(tags, ["科", "创", "沪"], "旧存档那行靠代码前缀也能显示沪");

    const head = ctx.doc.querySelector("#pkDetail .pk-ch-h b");
    assert.ok(head, "展开行标题存在");
    assert.equal(head.querySelector(".bd").textContent, "科", "展开标题也有角标");
    assert.equal(head.querySelector(".bd").getAttribute("data-tip"), "科创板");
  } finally {
    close(ctx);
  }
});
