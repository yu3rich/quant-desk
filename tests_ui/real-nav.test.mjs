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
    // 验证组从 4 页收敛到 2 页：回测总览 + 验收门槛 + 参数扫描三页回答的是同一个
    // 问题「这套打分能不能用」，只是一个 in-sample、一个 out-of-sample、
    // 一个换参数看敏感度，合成「策略验证」分三段。因子体检不并 ——
    // 它评的是单个因子「还能不能用」，与「策略能不能用」是两个决策。
    assert.deepEqual(groups[1].tabs, ["overview", "factors"],
      "策略验证（原总览 + 验收门槛 + 参数扫描）在前，因子体检在后");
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

test("页面地图的页数、页名与实际导航一致", () => {
  const ctx = makePage();
  try {
    const { doc, window } = ctx;
    const tabs = [...new Set([...doc.querySelectorAll("[data-tab]")]
      .map((e) => e.dataset.tab))];
    const titles = window.eval("TAB_TITLES");
    for (const t of tabs) assert.ok(titles[t], "TAB_TITLES 缺 " + t);
    for (const t of tabs) {
      assert.ok(doc.querySelector('.panel[data-panel="' + t + '"]'),
        "页签 " + t + " 没有对应面板");
    }

    // 关于页是「唯一完整说明」，它说几页就得是几页。
    // 这行数字以前靠人肉核对：合并掉 gate/scan 之后正文改了、地图还写着 18 页，
    // 页面照样能跑，只是说明在撒谎。
    const about = window.eval("ABOUT_DOC");
    const map = about.find((x) => x.id === "map");
    assert.ok(map, "关于里应有页面地图");
    assert.equal(map.tag, tabs.length + " 页", "地图标题的页数应与导航一致");
    let listed = 0;
    for (const b of map.blocks) if (b.kv) listed += b.kv.length;
    assert.equal(listed, tabs.length,
      "地图列出的页数应与导航一致（多列一页等于告诉用户有不存在的页面）");
  } finally {
    close(ctx);
  }
});
