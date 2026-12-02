/**
 * 实盘账户来源卡片：三家平台（东财 / QMT / 同花顺）统一只读快照。
 * 这里只测前端填表与展示，不假装连过券商客户端。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { makePage, close } from "./helpers.mjs";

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
      return { ok: true };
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
    assert.equal(d.querySelector("#acctSource").value, "emt", "默认东财");
    assert.equal(d.querySelector("#acctEmtCard").hidden, false, "默认东财时显示东财账号配置");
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
    assert.equal(d.querySelector("#acctEmtCard").hidden, false);

    w.eval("document.querySelector('#acctSource').value = 'qmt';");
    w.acctPaintFields("qmt");
    assert.equal(d.querySelector("#acctQmt").hidden, false);
    assert.equal(d.querySelector("#acctThs").hidden, true);
    assert.equal(d.querySelector("#acctEmtCard").hidden, true, "QMT 下不显示东财账号配置");
    assert.match(d.querySelector("#acctSourceNote").textContent, /缺少依赖.*xtquant/);

    w.eval("document.querySelector('#acctSource').value = 'ths';");
    w.acctPaintFields("ths");
    assert.equal(d.querySelector("#acctQmt").hidden, true);
    assert.equal(d.querySelector("#acctThs").hidden, false);
    assert.equal(d.querySelector("#acctEmtCard").hidden, true, "同花顺下不显示东财账号配置");
    assert.match(d.querySelector("#acctSourceNote").textContent, /同花顺说明/);

    w.eval("document.querySelector('#acctSource').value = 'emt';");
    w.acctPaintFields("emt");
    assert.equal(d.querySelector("#acctEmtCard").hidden, false, "切回东财重新显示账号配置");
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
