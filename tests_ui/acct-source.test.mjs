/**
 * 实盘账户来源卡片：三家平台（东财 / QMT / 同花顺）统一只读快照。
 * 这里只测前端填表与展示，不假装连过券商客户端。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { makePage, close, tick, readSrc } from "./helpers.mjs";

const js = readSrc("web/app.js");
const html = readSrc("web/index.html");

const SOURCES = {
  ok: true,
  cfg: { source: "emt", qmt: { path: "", account: "" },
         ths: { client: "universal_client", exe_path: "", account: "123456",
                auto_login: false, has_password: true, has_comm: false } },
  ths_clients: { universal_client: "通用同花顺客户端", ths: "同花顺客户端",
                 yh_client: "银河双子星（同花顺版）" },
  sources: [
    { key: "emt", name: "东方财富证券", short: "东财", note: "东财说明", available: true,
      configured: true, deps: [], selected: true },
    { key: "qmt", name: "迅投 QMT / MiniQMT", short: "QMT", note: "QMT 说明", available: false,
      configured: false, deps: ["xtquant"], selected: false },
    { key: "ths", name: "同花顺客户端（含券商定制版）", short: "同花顺", note: "同花顺说明",
      available: true, configured: false, deps: ["easytrader"], selected: false },
  ],
};

const SNAP = {
  ok: true, source: "qmt", source_label: "迅投 QMT / MiniQMT",
  at: "2026-12-02 14:00:00",
  overview: { total: 30000, cash: 10000, mv: 20000, day_pnl: 120, exposure: 66.67 },
  positions: [{ code: "600000", name: "浦发银行", qty: 1000, price: 12, mv: 12000, pnl: 2000 }],
  orders: [], trades: [], note: "QMT 只提供当日明细",
};

function pageWith(snap = SNAP) {
  return makePage({
    api: (url) => {
      if (url.startsWith("/api/acct/sources")) return SOURCES;
      if (url.startsWith("/api/acct/config")) return SOURCES;
      if (url.startsWith("/api/acct/snapshot")) return snap;
      if (url.includes("/api/screen/freshness")) {
        return { ok: true, snapshot: {}, dataset: { label_mode: "rank" }, model: {},
          actions: [], run: { running: false, steps: [] } };
      }
      if (url.includes("/api/screen/status")) {
        return { ok: true, data: { snapshot: { loaded: true, rows: 0 },
          dataset: { loaded: true, rows: 0 }, cached_total: 0, universe_total: 0, modules: [] },
          model: { trained: false, meta: {} }, llm: { enabled: false }, planned: [] };
      }
      // 注入 app.js 会触发 init，股票池没兜底会在 renderPool 里用 undefined.map 崩掉。
      return { ok: true, items: [], rows: [], count: 0 };
    },
  });
}

test("来源下拉：三家都在，缺依赖 / 未配置在选项里标明", async () => {
  const ctx = pageWith();
  try {
    await ctx.window.acctLoad();
    const d = ctx.doc;
    const opts = Array.from(d.querySelectorAll("#acctSource option"));
    assert.equal(opts.length, 3);
    assert.match(opts[0].textContent, /东方财富证券/);
    assert.match(opts[1].textContent, /缺依赖/, "QMT 缺 xtquant 要看得到");
    assert.match(opts[2].textContent, /未配置/, "同花顺未配置要看得到");
    const card = d.querySelector("#acctSource").closest(".card");
    assert.equal(d.querySelector("#acctEmt").closest(".card"), card, "三家配置都在账户来源这一张卡里");
    assert.equal(d.querySelector("#acctQmt").closest(".card"), card);
    assert.equal(d.querySelector("#acctThs").closest(".card"), card);
    assert.equal(d.querySelector("#acctSource").value, "emt", "默认东财");
    assert.equal(d.querySelector("#acctEmt").hidden, false, "默认东财时显示东财账号配置");
    assert.ok(d.querySelector("#acctEmt #rtUser"), "东财资金账号字段已并进账户来源卡");
    assert.match(d.querySelector("#acctSourceNote").textContent, /东财说明/);
    assert.equal(d.querySelector("#acctThsClient").options.length, 3, "券商定制版类型都列出");
  } finally {
    close(ctx);
  }
});

test("切换来源只显示对应表单，东财账号卡只在东财来源下出现", async () => {
  const ctx = pageWith();
  try {
    const w = ctx.window, d = ctx.doc;
    await w.acctLoad();
    assert.equal(d.querySelector("#acctQmt").hidden, true);
    assert.equal(d.querySelector("#acctThs").hidden, true);
    assert.equal(d.querySelector("#acctEmt").hidden, false);

    w.eval("document.querySelector('#acctSource').value = 'qmt';");
    w.acctPaintFields("qmt");
    assert.equal(d.querySelector("#acctQmt").hidden, false);
    assert.equal(d.querySelector("#acctThs").hidden, true);
    assert.equal(d.querySelector("#acctEmt").hidden, true, "QMT 下不显示东财账号配置");
    assert.match(d.querySelector("#acctSourceNote").textContent, /缺少依赖.*xtquant/);

    w.eval("document.querySelector('#acctSource').value = 'ths';");
    w.acctPaintFields("ths");
    assert.equal(d.querySelector("#acctQmt").hidden, true);
    assert.equal(d.querySelector("#acctThs").hidden, false);
    assert.equal(d.querySelector("#acctEmt").hidden, true, "同花顺下不显示东财账号配置");
    assert.match(d.querySelector("#acctSourceNote").textContent, /同花顺说明/);

    w.eval("document.querySelector('#acctSource').value = 'emt';");
    w.acctPaintFields("emt");
    assert.equal(d.querySelector("#acctEmt").hidden, false, "切回东财重新显示账号配置");
  } finally {
    close(ctx);
  }
});

test("保存来源按钮绑到自己：点一下写配置，不误触东财自选股保存", async () => {
  const ctx = pageWith();
  try {
    const w = ctx.window, d = ctx.doc;
    await w.acctLoad();
    await tick(w, 15);   // 事件绑定在 async init 里，等它落地再点
    assert.equal(d.querySelectorAll("#btnAcctSave").length, 1, "两个保存按钮不再重名");
    d.querySelector("#btnAcctSourceSave").click();
    await tick(w, 8);
    const cfgCalls = ctx.calls.filter((c) => c.url.startsWith("/api/acct/config"));
    assert.equal(cfgCalls.length, 1, "点保存来源真的写账户来源配置");
    assert.match(d.querySelector("#acctMsg").textContent, /已保存/);
  } finally {
    close(ctx);
  }
});

test("同花顺账号密码自动登录：密码框不回填，读快照不重发明文", async () => {
  const ctx = pageWith();
  try {
    const w = ctx.window, d = ctx.doc;
    await w.acctLoad();
    w.eval("document.querySelector('#acctSource').value = 'ths';");
    w.acctPaintFields("ths");

    assert.equal(d.querySelector("#acctThsPw").type, "password", "密码框不可用明文显示");
    assert.equal(d.querySelector("#acctThsPw").value, "", "密文不出后端，也不回填输入框");
    assert.equal(d.querySelector("#acctThsComm").value, "", "通讯密码同样不回填");
    assert.equal(d.querySelector("#acctThsAccount").value, "123456", "资金账号可回填");
    assert.equal(d.querySelector("#acctThsAuto").checked, false, "自动登录默认关");

    d.querySelector("#acctThsPw").value = "secret";
    d.querySelector("#acctThsComm").value = "comm";
    d.querySelector("#acctThsAuto").checked = true;
    await w.acctSourceSave();
    const savedCall = ctx.calls.filter((c) => c.url.startsWith("/api/acct/config")).pop();
    const saved = JSON.parse(savedCall.body);
    assert.equal(saved.ths.password, "secret", "填了密码才发往后端加密");
    assert.equal(saved.ths.comm_password, "comm");
    assert.equal(saved.ths.auto_login, true);
    assert.match(d.querySelector("#acctMsg").textContent, /本机密钥加密/, "说明改成加密保存");

    await w.acctProbe();
    const probeCall = ctx.calls.filter((c) => c.url.startsWith("/api/acct/snapshot")).pop();
    const probe = JSON.parse(probeCall.body);
    assert.equal(probe.ths.password, undefined, "读快照不再发明文密码");
    assert.equal(probe.ths.comm_password, undefined);
  } finally {
    close(ctx);
  }
});

test("读取快照：资金 + 持仓直接摆出来，不写账本", async () => {
  const ctx = pageWith();
  try {
    const w = ctx.window, d = ctx.doc;
    await w.acctLoad();
    w.eval("document.querySelector('#acctSource').value = 'qmt';");
    await w.acctProbe();
    const box = d.querySelector("#acctSnap");
    assert.match(box.textContent, /总资产/);
    assert.match(box.textContent, /¥30,000\.00/, "总资产用统一金额格式");
    const rows = box.querySelectorAll("tbody tr");
    assert.equal(rows.length, 1);
    assert.match(rows[0].textContent, /600000.*浦发银行.*12000/);
    assert.match(d.querySelector("#acctMsg").textContent, /未写入账本/);
    assert.equal(d.querySelectorAll("#acctSnap [title]").length, 0, "原生 title 保持 0");
  } finally {
    close(ctx);
  }
});

const THS_MISSING = {
  ok: true, cfg: { source: "emt" },
  ths_clients: { universal_client: "通用同花顺客户端", ths: "同花顺客户端" },
  sources: [
    { key: "emt", name: "东方财富证券", note: "东财说明", available: true,
      configured: true, deps: [] },
    { key: "qmt", name: "迅投 QMT / MiniQMT", note: "QMT 说明", available: true,
      configured: true, deps: ["xtquant"] },
    { key: "ths", name: "同花顺客户端", note: "同花顺说明", available: false,
      configured: false, deps: ["easytrader"] },
  ],
};

function pageWithDeps(installResult, statusResult) {
  return makePage({
    api: (url, body) => {
      if (url.startsWith("/api/acct/sources")) {
        if (installResult.installed) {
          const out = JSON.parse(JSON.stringify(THS_MISSING));
          out.sources[2].available = true;
          return out;
        }
        return THS_MISSING;
      }
      if (url.startsWith("/api/acct/deps/install")) {
        installResult.calls.push(JSON.parse(body));
        return { ok: true, results: { easytrader: { status: "running" } } };
      }
      if (url.startsWith("/api/acct/deps/status")) return statusResult();
      if (url.startsWith("/api/acct/config")) return THS_MISSING;
      if (url.includes("/api/screen/freshness")) {
        return { ok: true, snapshot: {}, dataset: { label_mode: "rank" }, model: {},
          actions: [], run: { running: false, steps: [] } };
      }
      if (url.includes("/api/screen/status")) {
        return { ok: true, data: { snapshot: { loaded: true, rows: 0 },
          dataset: { loaded: true, rows: 0 }, cached_total: 0, universe_total: 0, modules: [] },
          model: { trained: false, meta: {} }, llm: { enabled: false }, planned: [] };
      }
      // 注入 app.js 会触发 init，没兜底会在 renderPool 里用 undefined.map 崩掉。
      return { ok: true, items: [], rows: [], count: 0 };
    },
  });
}

async function pickThs(ctx) {
  const w = ctx.window, d = ctx.doc;
  await w.acctLoad();
  w.eval("document.querySelector('#acctSource').value = 'ths';");
  w.acctPaintFields("ths");
  await tick(w, 4);
  return { w, d };
}

test("同花顺缺 easytrader：选中即后台安装，装好后下拉去掉缺依赖标记", async () => {
  const install = { installed: false, calls: [] };
  const ctx = pageWithDeps(install, () => {
    install.installed = true;   // 后端装好后，来源清单里的 available 才会变 true
    return { ok: true,
      state: { status: "done", message: "已从国内镜像安装 easytrader", at: "14:50:00" } };
  });
  try {
    const { w, d } = await pickThs(ctx);
    assert.equal(install.calls.length, 1, "选中同花顺就触发一次安装");
    assert.deepEqual(install.calls[0].deps, ["easytrader"]);
    assert.match(d.querySelector("#acctDepsMsg").textContent, /国内镜像/);
    await new Promise((r) => setTimeout(r, 2150));   // 轮询间隔 2s
    await tick(w, 4);
    assert.equal(install.installed, true, "装好后重新拉来源清单");
    assert.match(d.querySelector("#acctDepsMsg").textContent, /已装好/);
    assert.doesNotMatch(d.querySelector("#acctSource option[value='ths']").textContent, /缺依赖/);
    // 装好前就连点几次，也不该重复打安装接口
    w.acctPaintFields("ths");
    assert.equal(install.calls.length, 1);
  } finally {
    close(ctx);
  }
});

test("安装失败：错误原文显示并给出重试入口，点重试真的再发一次", async () => {
  const install = { installed: false, calls: [] };
  const ctx = pageWithDeps(install, () => ({ ok: true,
    state: { status: "failed", message: "ERROR: no matching distribution", at: "" } }));
  try {
    const { w, d } = await pickThs(ctx);
    await new Promise((r) => setTimeout(r, 2150));
    await tick(w, 4);
    assert.match(d.querySelector("#acctDepsMsg").textContent, /ERROR: no matching distribution/,
      "pip 错误原文要摆出来");
    assert.equal(d.querySelector("#btnAcctDeps").hidden, false, "失败后露出重试按钮");
    d.querySelector("#btnAcctDeps").click();
    await tick(w, 4);
    assert.equal(install.calls.length, 2, "重试真的再发一次安装请求");
    assert.equal(d.querySelector("#btnAcctDeps").hidden, true, "重试时先收起按钮");
  } finally {
    close(ctx);
  }
});

test("读取失败：错误原文显示，不伪装成成功", async () => {
  const ctx = pageWith({ ok: false, error: "连不上 QMT 客户端：确认客户端已登录" });
  try {
    const w = ctx.window, d = ctx.doc;
    await w.acctLoad();
    await w.acctProbe();
    assert.match(d.querySelector("#acctSnap").textContent,
      /连不上 QMT 客户端：确认客户端已登录/);
    assert.equal(d.querySelectorAll("#acctSnap tbody tr").length, 0);
  } finally {
    close(ctx);
  }
});

test("自动刷新 / 历史回流直接展开；口径说明只留在「关于 → 实盘复盘」", () => {
  const ctx = pageWith();
  try {
    const d = ctx.doc;
    const titles = Array.from(d.querySelectorAll(".src-title"));
    const has = (re) => titles.some((el) => re.test(el.textContent));
    assert.ok(has(/自动刷新与收盘日结/), "自动刷新标题存在");
    assert.ok(has(/历史数据回流/), "历史回流标题存在");
    assert.equal(titles.filter((el) => el.closest(".src-block")).length, 0,
      "两块标题都不在折叠块里");
    assert.equal(d.querySelector("#acctEmt").querySelectorAll("details").length, 0,
      "东财配置内不再有 details");

    // 口径卡整体搬进关于：页面上不再有第二份收益 / 费用 / 换手口径
    assert.ok(!has(/口径与能力边界/), "口径边界卡不再占一张卡");
    assert.ok(!html.includes("资金曲线两个收益口径"), "页面不再重复口径正文");
    assert.match(js, /收益与费用口径/, "关于页有独立小节承接");
    assert.match(js, /资金曲线两个收益口径|总资产涨跌/, "关于页保留了完整口径");

    // 页面上留一个入口，指向关于的那一节
    const link = d.querySelector('[data-about="real"]');
    assert.ok(link, "卡片上有跳关于的入口");
    assert.match(link.textContent, /口径与边界/, "入口文案说清去哪看");

    // 内容不用点开就在 DOM 里摆着
    assert.ok(d.querySelector("#rtAutoRefresh"), "自动刷新开关直接可见");
    assert.ok(d.querySelector("#btnRtPull"), "历史回流按钮直接可见");
  } finally {
    close(ctx);
  }
});
