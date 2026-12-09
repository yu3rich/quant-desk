/**
 * 实盘复盘与导航分组：
 *  - 资金曲线两条线要有图例（总资产 / 回撤右轴）
 *  - 行为体检除了「检查」还要有「应对」
 *  - 导航分组与 TAB_GROUPS 一致：选股 / 验证 / 行情与数据 / 实盘 / 其他
 */
import test from "node:test";
import assert from "node:assert/strict";
import { makePage, close, readSrc } from "./helpers.mjs";

const js = readSrc("web/app.js");

test("资金曲线有图例：总资产 / 回撤（右轴）", () => {
  assert.match(js, /legend: \{ data: \["总资产", "回撤（右轴）"\]/,
    "两条线必须有图例，否则看不出绿虚线是回撤");
  assert.match(js, /name: "回撤（右轴）"/, "series 名称要与图例一致");
});

test("行为体检渲染「应对」，且与「检查」分开", () => {
  const ctx = makePage();
  try {
    const { doc, window } = ctx;
    window.rtDiagList([{
      level: "risk", title: "单票集中",
      evidence: "航天彩虹占总资产 45%，高于 40% 押注线",
      advice: "把单票上限设为 35%，分 2-3 次调整",
      check: "核对单票占比是否仍高于 40%"
    }], "ai");
    const out = doc.getElementById("rtDiag").innerHTML;
    assert.match(out, /<i>应对<\/i>/, "要有应对策略标签");
    assert.match(out, /把单票上限设为 35%/, "要显示具体策略");
    assert.match(out, /<i>检查<\/i>/, "检查项仍然保留");
  } finally {
    close(ctx);
  }
});

test("导航分组：选股 / 验证 / 行情与数据 / 实盘 / 关于系统", () => {
  const ctx = makePage();
  try {
    const { doc, window } = ctx;
    // TAB_GROUPS 是顶层 const，不挂 window，用 eval 取
    const tabGroups = window.eval("TAB_GROUPS");
    const groups = [...doc.querySelectorAll(".nav-group")].map((g) => ({
      label: g.querySelector(".nav-lbl").textContent.trim(),
      tabs: [...g.querySelectorAll("[data-tab]")].map((b) => b.dataset.tab)
    }));
    assert.deepEqual(groups.map((g) => g.label),
      ["选股", "验证", "行情与数据", "实盘", "关于系统"]);
    assert.deepEqual(groups[0].tabs, ["screen", "stock", "picks"]);
    assert.deepEqual(groups[1].tabs, ["gate", "overview", "scan", "factors"],
      "验收门槛属于验证组，且排在最前：它是后面所有验证的前置开关");
    assert.deepEqual(groups[2].tabs, ["kline", "etf", "fut", "zt", "ind"],
      "看盘/ETF/期货/涨停/行业归一组；股票池与数据中枢已合并并移出本组");
    // 合并后的「数据与系统」是系统自身的数据与运行状态，不是选股工具，
    // 所以跟术语表、关于放在同一组，组名也从「其他」改成「关于系统」
    assert.deepEqual(groups[4].tabs, ["hub", "terms", "about"],
      "数据与系统（原数据中枢 + 股票池）归「关于系统」组");
    for (const g of groups) {
      for (const t of g.tabs) {
        assert.equal(tabGroups[t], g.label,
          "TAB_GROUPS[" + t + "] 应与 DOM 分组一致");
      }
    }
  } finally {
    close(ctx);
  }
});
