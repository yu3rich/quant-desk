/**
 * 中枢「归档」卡：名称/ST 快照必须能自己暴露「悄悄停了」。
 *
 * 为什么这条值得单独测：盘后归档跑在一个 daemon 线程里，每个任务都包着
 * `except Exception: pass`。sthist.archive() 每天失败（权限、行情源改名、
 * 字段变动都可能）时，卡片会一直显示「已攒 1 天 · 最新 ST 192 只」——
 * 那个数一天天不动，而它看起来完全正常。丢掉的这几天名称上游不给历史，
 * 永远补不回来。所以「落后 数据日」这件事必须在界面上显形。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { makePage, close } from "./helpers.mjs";

const NEWS = { ok: true, days: 3, rows: 120 };
const MIN = { ok: true, days: 3, points: 31930 };

function stc(over) {
  return Object.assign(
    { ok: true, days: 3, latest: "2026-12-10", earliest: "2026-12-08",
      latest_rows: 5568, latest_st: 192, expect: "2026-12-10",
      missing: [], stale: false,
      note: "已攒 3 天（2026-12-08 ~ 2026-12-10）。已跟上（数据日 2026-12-10）。" },
    over || {}
  );
}

async function render(st) {
  const ctx = makePage({
    api: (url) => {
      if (url.indexOf("/api/market/news/archive") >= 0) return NEWS;
      if (url.indexOf("/api/market/minute") >= 0) return MIN;
      if (url.indexOf("/api/st/coverage") >= 0) return st;
      return { ok: true };
    },
  });
  // 不跑 boot()：init 会串十几次请求，随便桩个 {ok:true} 就够不到这里要测的东西。
  // hubArcLoad 自己只碰 #hubArc / #hubArcNote 与这三个接口。
  await ctx.window.hubArcLoad();
  const box = ctx.doc.getElementById("hubArc");
  const note = ctx.doc.getElementById("hubArcNote");
  return { ctx, box, note };
}

test("归档卡：落后数据日时必须显形，并说清补不回来", async () => {
  const STALE = stc({
    stale: true,
    expect: "2026-12-16",
    missing: ["2026-12-11", "2026-12-12", "2026-12-15"],
    note: "已攒 3 天（2026-12-08 ~ 2026-12-10），但落后数据日：2026-12-10 之后有 3 个交易日"
        + "没落快照（2026-12-11、2026-12-12、2026-12-15）。这几天的名称补不回来 —— "
        + "归档线程每天都失败也不会报警，看到这段就去查调度日志。",
  });
  const { ctx, box, note } = await render(STALE);
  try {
    const t = box.textContent;
    assert.match(t, /名称归档/, "卡片要有名称归档这一行");
    assert.match(t, /落后 3 个交易日/, "落后几天要写在值里，不能只藏在说明");
    assert.match(t, /192/, "ST 只数照常显示，别因为落后就把已知信息抹掉");

    const nt = note.textContent;
    assert.match(nt, /落后数据日/, "说明行要说清落后");
    assert.match(nt, /补不回来/, "要写明这几天永久缺失，否则会被读成「晚点补上就行」");
    assert.match(nt, /查调度日志/, "要给出下一步动作");
    // 说明是 textContent 渲染的，混进 markdown 星号会原样显示出来
    assert.ok(!/\*\*/.test(nt), "说明里不能出现 markdown 星号，实际：" + nt);
    assert.ok(!/NaN|undefined/.test(t + nt), "不能渲染出 NaN/undefined");
  } finally {
    close(ctx);
  }
});

test("归档卡：跟上数据日时不报落后，正常说只攒不评", async () => {
  const { ctx, box, note } = await render(stc());
  try {
    assert.ok(!/落后/.test(box.textContent), "跟上时不能写「落后」吓人");
    assert.match(box.textContent, /名称归档/);
    assert.match(note.textContent, /只攒不评/, "正常态要保留「只攒不评」这句定位");
    assert.ok(!/NaN|undefined/.test(box.textContent + note.textContent));
  } finally {
    close(ctx);
  }
});

test("归档卡：接口读取失败时如实说，不显示 0 天冒充正常", async () => {
  const { ctx, box } = await render({ ok: false, error: "读取失败" });
  try {
    const t = box.textContent;
    assert.ok(!/名称归档 0 天/.test(t), "读不到 ≠ 攒了 0 天，不能写成 0");
    assert.match(t, /读取失败/, "读不到就写读取失败，让人去查接口");
    assert.match(t, /名称归档/, "失败时那一行不能整块消失");
  } finally {
    close(ctx);
  }
});

test("归档卡：stale=null（日历不可用）也要报警，不能当成正常", async () => {
  // 后端三态：true 落后 / false 跟上 / null 算不出。
  // `if (s.stale)` 会把 null 吞掉 —— 而「算不出」恰恰是最该让人去看一眼的情形。
  const UNK = stc({
    stale: null,
    expect: "2026-12-16",
    note: "已攒 3 天（2026-12-08 ~ 2026-12-10），但落后数据日 2026-12-16 且算不出缺了几天"
        + "（交易日历不可用）。别把它当「已跟上」—— 归档线程每天都失败也不会报警，去查调度日志。",
  });
  const { ctx, box, note } = await render(UNK);
  try {
    assert.match(box.textContent, /落后（天数未知）/, "算不出时也要标出来");
    assert.match(note.textContent, /算不出/, "说明要写清算不出几天");
    assert.match(note.textContent, /别把它当「已跟上」/, "要点破最危险的误读");
  } finally {
    close(ctx);
  }
});
