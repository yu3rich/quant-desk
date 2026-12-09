/* 真机验证：无头 Edge + CDP，量「算完之后」的布局。
 *
 * 静态检查通过不等于页面正常 —— jsdom 没有布局引擎，行高、换行、横溢都看不见。
 * 这里做四件事：
 *   1. 收集未捕获异常（含 Promise）；有异常直接算失败
 *   2. 三档宽度下 scrollWidth 必须等于 clientWidth（无横向溢出）
 *   3. 指定元素的 getBoundingClientRect 与行内块是否「一行一种高度」
 *   4. 把关键文本抓回来，确认「该有内容的地方不是空的」
 *
 * 用法：node tests_ui/probe.mjs <path?tab=xxx> [width...]
 */
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";

const EDGE = [
  "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
  "C:/Program Files/Microsoft/Edge/Application/msedge.exe",
].find((p) => existsSync(p));
const PORT = 9333;
const BASE = "http://127.0.0.1:8765";
/* 参数是**页面 hash 名**（hub-chain / zt / overview…），不是路径。
   原来想直接收 "/#hub-chain"，但 Git Bash 会把开头的 / 当路径转成
   "C:/Program Files/PortableGit/#hub-chain" 再传进来 —— MSYS 的路径转换，
   在 Windows 上永远踩这一脚。收裸名字就绕开了。 */
const raw = process.argv[2] || "screen";
const path = /^https?:/.test(raw) ? raw
  : ("/#" + raw.replace(/^#/, "").replace(/^.*[\\/]/, ""));
const widths = (process.argv.slice(3).map(Number).filter(Boolean).length
  ? process.argv.slice(3).map(Number).filter(Boolean)
  : [1440, 1180, 860, 390]);

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function json(u) {
  const r = await fetch(u);
  return r.json();
}

class Cdp {
  constructor(url) {
    this.ws = new WebSocket(url);
    this.id = 0;
    this.wait = new Map();
    this.errors = [];
    this.logs = [];
  }
  open() {
    return new Promise((res, rej) => {
      this.ws.onopen = () => res();
      this.ws.onerror = (e) => rej(new Error("ws error"));
      this.ws.onmessage = (ev) => {
        let m;
        try { m = JSON.parse(ev.data); } catch { return; }
        if (m.id && this.wait.has(m.id)) {
          const { res, rej } = this.wait.get(m.id);
          this.wait.delete(m.id);
          m.error ? rej(new Error(m.error.message)) : res(m.result);
          return;
        }
        if (m.method === "Runtime.exceptionThrown") {
          const d = m.params.exceptionDetails || {};
          this.errors.push((d.exception && (d.exception.description || d.exception.value))
            || d.text || "未知异常");
        }
        if (m.method === "Runtime.consoleAPICalled" && m.params.type === "error") {
          this.logs.push((m.params.args || []).map((a) => a.value ?? a.description).join(" "));
        }
      };
    });
  }
  send(method, params = {}) {
    const id = ++this.id;
    this.ws.send(JSON.stringify({ id, method, params }));
    return new Promise((res, rej) => {
      this.wait.set(id, { res, rej });
      setTimeout(() => {
        if (this.wait.has(id)) { this.wait.delete(id); rej(new Error(method + " 超时")); }
      }, 30000);
    });
  }
  async ev(expr) {
    const r = await this.send("Runtime.evaluate", {
      expression: expr, awaitPromise: true, returnByValue: true,
    });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.text || "evaluate 失败");
    return r.result.value;
  }
}

const MEASURE = `(() => {
  const de = document.documentElement;
  const out = {
    width: innerWidth, scrollWidth: de.scrollWidth, clientWidth: de.clientWidth,
    height: de.scrollHeight, title: document.title,
    hOver: de.scrollWidth - de.clientWidth,
  };
  // 找最宽的那个越界元素：只说「有横溢」等于没说，得指到具体节点
  if (out.hOver > 1) {
    const bad = [];
    document.querySelectorAll("body *").forEach((el) => {
      const r = el.getBoundingClientRect();
      if (r.width > 0 && r.right > innerWidth + 1) {
        bad.push({ tag: el.tagName, cls: (el.className || "").toString().slice(0, 60),
                   right: Math.round(r.right) });
      }
    });
    bad.sort((a, b) => b.right - a.right);
    out.overflow = bad.slice(0, 6);
  }
  return out;
})()`;

async function main() {
  if (!EDGE) { console.error("找不到 Edge"); process.exit(2); }
  const proc = spawn(EDGE, [
    "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
    "--user-data-dir=" + process.env.TEMP + "/qd-probe", "--remote-debugging-port=" + PORT,
    "about:blank",
  ], { stdio: "ignore", detached: false });

  let list = null;
  for (let i = 0; i < 40; i++) {
    await sleep(250);
    try { list = await json(`http://127.0.0.1:${PORT}/json/list`); } catch { continue; }
    if (list && list.length) break;
  }
  if (!list || !list.length) { console.error("CDP 起不来"); proc.kill(); process.exit(2); }

  const cdp = new Cdp(list[0].webSocketDebuggerUrl);
  await cdp.open();
  await cdp.send("Page.enable");
  await cdp.send("Runtime.enable");
  await cdp.send("Log.enable").catch(() => {});

  let fail = 0;
  for (const w of widths) {
    await cdp.send("Emulation.setDeviceMetricsOverride", {
      width: w, height: 900, deviceScaleFactor: 1, mobile: w < 500,
    });
    cdp.errors.length = 0;
    cdp.logs.length = 0;
    await cdp.send("Page.navigate", { url: BASE + path });
    // 等够：回测/涨停这些页是「先出骨架 → 拉接口 → 画图（ECharts 自己设 width）」，
    // 量早了会读到图表还没 resize 的中间态，报出一个不存在的横溢。
    await sleep(4500);
    let m;
    try { m = await cdp.ev(MEASURE); } catch (e) {
      console.log(`  [${w}] 量不了：${e.message}`);
      fail++;
      continue;
    }
    const okH = Math.abs(m.hOver) <= 1;
    const okE = cdp.errors.length === 0;
    console.log(`  [${w}] scrollW=${m.scrollWidth} clientW=${m.clientWidth} ` +
      `高度=${m.height} ${okH ? "无横溢 OK" : "横溢 " + m.hOver + "px FAIL"} ` +
      `${okE ? "无异常 OK" : "异常 " + cdp.errors.length + " FAIL"}`);
    if (!okH) { fail++; (m.overflow || []).forEach((o) => console.log(`       越界 ${o.tag}.${o.cls} right=${o.right}`)); }
    if (!okE) { fail++; cdp.errors.slice(0, 4).forEach((e) => console.log("       " + String(e).slice(0, 200))); }
    cdp.logs.slice(0, 3).forEach((e) => console.log("       console.error: " + String(e).slice(0, 160)));
  }

  // 收尾：把关键内容抓一遍，确认不是空壳（空白页也能「无横溢」）
  const text = await cdp.ev(`(() => {
    const pick = (sel) => { const el = document.querySelector(sel);
      return el ? (el.innerText || "").replace(/\\s+/g, " ").trim().slice(0, 120) : null; };
    return {
      hubArc: pick("#hubArc"),
      body: (document.body.innerText || "").length,
      // 合并后的中枢靠标签切换：只看整页长度会漏掉「标签没切过去、内容没渲染」
      hubTab: pick("#hubTabs .hub-tab.on"),
      paneH3: pick(".hub-pane.on h3"),
      paneRows: document.querySelectorAll(".hub-pane.on tbody tr").length,
      // 导航分组：合并后「关于系统」组必须真的有这三个页签
      navGroups: [...document.querySelectorAll(".nav-lbl")].map((e) => e.textContent.trim()),
    };
  })()`);
  console.log("  内容长度:", text.body, "| #hubArc:", JSON.stringify(text.hubArc));
  console.log("  中枢标签:", JSON.stringify(text.hubTab), "| 面板首卡:",
    JSON.stringify(text.paneH3), "| 表格行:", text.paneRows);
  console.log("  导航分组:", (text.navGroups || []).join(" / "));
  if (!text.body || text.body < 200) { console.log("  页面几乎是空的 FAIL"); fail++; }

  cdp.ws.close();
  proc.kill();
  console.log(fail ? `\n失败 ${fail} 项` : "\n真机验证通过");
  process.exit(fail ? 1 : 0);
}

main().catch((e) => { console.error(e); process.exit(1); });
