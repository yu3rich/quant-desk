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

/* 每档加一个查询串，强制**真正重载**。
 * 原来四档都导航到同一个 "/#overview"：hash 一样，浏览器按同文档导航处理，
 * 页面不重载，ECharts 的 canvas 停在上一档（1440/1180）的像素宽度上，
 * 于是 860 档报出 48px 横溢、390 档报 441px —— 而单独跑 860 是 0。
 * 假失败比漏报更伤：跑一次就说页面坏了，人就不信探针了。
 * 加了 _w 之后每档都是「用户在这个宽度首次打开」，这才是要验的场景。 */
function bust(p, w) {
  const q = (p.includes("?") ? "&" : "?") + "_w=" + w;
  return p.includes("#") ? p.replace("#", q + "#") : p + q;
}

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
        // 卡片类节点只报 tag+class 指不到人（一页十几张 .card），
        // 补 id / 所属面板 / 正文首句，才能一眼认出是哪块
        const pan = el.closest("[data-panel]");
        bad.push({
          tag: el.tagName, cls: (el.className || "").toString().slice(0, 60),
          id: el.id || "", panel: pan ? pan.dataset.panel : "",
          text: (el.innerText || "").replace(/\\s+/g, " ").trim().slice(0, 40),
          w: Math.round(r.width), right: Math.round(r.right),
        });
      }
    });
    bad.sort((a, b) => b.right - a.right);
    out.overflow = bad.slice(0, 8);
  }
  // 中枢两张卡：并排时必须等高（KV 行数不同，align-items:start 会长短不齐）。
  // 放进每档测量里而不是末尾那次：末尾只量最后一个宽度，宽屏是否等高就漏掉了。
  const duo = document.querySelector(".hub-duo");
  if (duo) {
    const cs = getComputedStyle(duo);
    const cards = [...duo.querySelectorAll(":scope > .card")];
    out.duo = {
      cols: cs.gridTemplateColumns.split(" ").filter(Boolean).length,
      align: cs.alignItems,
      h: cards.map((c) => Math.round(c.getBoundingClientRect().height)),
    };
  }
  // 候选榜「行业风向」列：同一列的左右边界必须完全一致。
  // 曾经因为把裸 <td> 塞进临时 tbody 的 innerHTML（解析器会补一层 <tr>），
  // 每行都长出一个「嵌在外层行里的独立 <tr>」—— 列宽逐行 46/52/118/111 四种，
  // 行的下边框在那格断开，行子节点数却仍是 12，数格子完全看不出来。
  const tb = document.getElementById("scrBody");
  if (tb) {
    const trs = [...tb.querySelectorAll(":scope > tr[data-code]")];
    const geo = new Set();
    const broken = [];
    trs.forEach((tr) => {
      const td = [...tr.children].find(
        (c) => c.tagName === "TD" && c.classList.contains("wind-cell"));
      if (!td) { broken.push(tr.dataset.code); return; }
      const r = td.getBoundingClientRect();
      geo.add(Math.round(r.left) + "-" + Math.round(r.right));
    });
    out.wind = {
      rows: trs.length, geos: [...geo], broken: broken.slice(0, 5),
      nestedRows: trs.filter((t) => t.querySelector("tr")).length,
    };
  }
  return out;
})()`;

/* 等布局稳定，而不是固定睡 N 秒。
 *
 * 原来固定 4500ms，在合并后的「策略验证」页上不够：那页要拉 /api/review 跑回测
 * （单次 20 秒量级），4.5s 时页面还停在骨架态，量到的是「图表没画完」的中间宽度 ——
 * 860 档报 48px、390 档报 441px 假横溢，等 6s 再量全是 0。这种假失败比漏报更糟：
 * 跑一次就说页面坏了，人就开始不信探针。
 * 反过来无脑睡 25s 又让每次验证慢到没人愿意跑。所以判据改成「连续两次测量一致」。 */
async function settle(cdp, maxMs = 25000) {
  const snap = () => cdp.ev(`(() => { const de = document.documentElement;
    return [de.scrollWidth, de.clientWidth, de.scrollHeight,
            (document.body.innerText || "").length].join(","); })()`);
  await sleep(1200);
  let prev = await snap(), same = 0;
  const t0 = Date.now();
  while (Date.now() - t0 < maxMs) {
    await sleep(600);
    const cur = await snap();
    if (cur === prev) { if (++same >= 2) return true; } else { same = 0; prev = cur; }
  }
  return false; // 超时：页面还在动（定时刷新之类），用最后的值量，但要说一声
}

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
  // 必须筛 type==="page"：装过扩展的 profile 里 /json/list 首项可能是后台页，
  // 连上去后 body.innerText 是空的、所有元素都查不到，四档会全 FAIL
  const page = list.filter((t) => t.type === "page")[0] || list[0];

  const cdp = new Cdp(page.webSocketDebuggerUrl);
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
    await cdp.send("Page.navigate", { url: bust(BASE + path, w) });
    const stable = await settle(cdp);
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
      `${okE ? "无异常 OK" : "异常 " + cdp.errors.length + " FAIL"}` +
      (stable ? "" : " [页面仍在动，按当前值判定]"));
    if (!okH) { fail++; (m.overflow || []).forEach((o) => console.log(
      `       越界 ${o.tag}${o.id ? "#" + o.id : ""}.${o.cls} ` +
      `w=${o.w} right=${o.right} [面板 ${o.panel || "-"}] "${o.text}"`)); }
    if (!okE) { fail++; cdp.errors.slice(0, 4).forEach((e) => console.log("       " + String(e).slice(0, 200))); }
    cdp.logs.slice(0, 3).forEach((e) => console.log("       console.error: " + String(e).slice(0, 160)));

    // 中枢两卡等高（只在这个宽度上并排时才有意义）
    if (m.duo && m.duo.h.some((h) => h > 0) && m.duo.cols > 1) {
      const spread = Math.max(...m.duo.h) - Math.min(...m.duo.h);
      console.log(`       并列两卡 ${JSON.stringify(m.duo.h)} align=${m.duo.align} ` +
        `差=${spread}px ${spread > 1 ? "FAIL" : "OK"}`);
      if (spread > 1) fail++;
    }
    // 风向列几何一致（隐藏面板里 rect 全是 0，跳过）
    if (m.wind && m.wind.geos.some((g) => g !== "0-0")) {
      const g = m.wind;
      const ok = g.geos.length === 1 && !g.broken.length && !g.nestedRows;
      console.log(`       风向列 ${JSON.stringify(g.geos)} 行=${g.rows} ` +
        `坏行=${g.broken.length} 嵌套tr=${g.nestedRows} ${ok ? "OK" : "FAIL"}`);
      if (!ok) fail++;
    }
  }

  // 收尾：把关键内容抓一遍，确认不是空壳（空白页也能「无横溢」）。
  // 按当前激活的面板自适应 —— 原来这里硬编码中枢页的检查，探别的页时全是噪声，
  // 真正该看的东西（比如合并后的三段）反而没人看。
  const text = await cdp.ev(`(() => {
    const pick = (sel) => { const el = document.querySelector(sel);
      return el ? (el.innerText || "").replace(/\\s+/g, " ").trim().slice(0, 120) : null; };
    const on = document.querySelector(".panel.on");
    const ov = document.querySelector('[data-panel="overview"]');
    const fold = document.getElementById("vfySens");
    const box = (id) => { const e = document.getElementById(id);
      return e ? Math.round(e.getBoundingClientRect().height) : null; };
    return {
      panel: on ? on.dataset.panel : "",
      body: (document.body.innerText || "").length,
      // 两段分页标签 + 折叠区标题。用子代选择器：折叠区 summary 的 <span> 里
      // 也嵌了 <b>（「当前标的」），后代选择器会把那个小标签当成第四段
      vfyHeads: ov ? [...ov.querySelectorAll(".vfy-tab > b, .vfy-fold > summary > b")]
        .map((e) => e.textContent.trim()) : [],
      vfyTabs: [...document.querySelectorAll("[data-vfytab]")].map((b) => b.dataset.vfytab),
      paneInHidden: (() => { const p = document.querySelector('[data-vfypane="in"]');
        return p ? p.hidden : null; })(),
      paneOutHidden: (() => { const p = document.querySelector('[data-vfypane="out"]');
        return p ? p.hidden : null; })(),
      foldOpen: fold ? fold.open : null,
      btBarH: box("btBar"),
      gtVerdict: pick("#gtVerdict"),
      hubArc: pick("#hubArc"),
      // 合并后的中枢靠标签切换：只看整页长度会漏掉「标签没切过去、内容没渲染」
      hubTab: pick("#hubTabs .hub-tab.on"),
      paneH3: pick(".hub-pane.on h3"),
      paneRows: document.querySelectorAll(".hub-pane.on tbody tr").length,
      navGroups: [...document.querySelectorAll(".nav-lbl")].map((e) => e.textContent.trim()),
    };
  })()`);
  console.log("  当前面板:", text.panel, "| 内容长度:", text.body,
    "| 导航分组:", (text.navGroups || []).join(" / "));
  if (text.panel === "hub") {
    console.log("  中枢标签:", JSON.stringify(text.hubTab), "| 面板首卡:",
      JSON.stringify(text.paneH3), "| 表格行:", text.paneRows, "| #hubArc:",
      JSON.stringify(text.hubArc));
  }
  if (!text.body || text.body < 200) { console.log("  页面几乎是空的 FAIL"); fail++; }

  if (text.panel === "overview") {
    console.log("  标题:", JSON.stringify(text.vfyHeads), "| 标签:", JSON.stringify(text.vfyTabs),
      "| 折叠区:", text.foldOpen === false ? "默认收起 OK" : "应默认收起 FAIL",
      "| 参数条高度:", text.btBarH);
    if (text.vfyHeads.length !== 3) { console.log("  应有 3 个标题（2 标签 + 1 折叠区）FAIL"); fail++; }
    if (JSON.stringify(text.vfyTabs) !== '["in","out"]') {
      console.log("  标签应只有样本内 / 样本外两个 FAIL"); fail++;
    }
    if (text.paneInHidden !== false || text.paneOutHidden !== true) {
      console.log("  默认应只显示样本内 FAIL"); fail++;
    }
    if (text.foldOpen !== false) fail++;
    // 参数条（#btBar）是单例节点，靠 mountBtBar 挂到 #ovSide；挂丢了整段都动不了
    if (!text.btBarH) { console.log("  回测参数条没挂上 FAIL"); fail++; }
    console.log("  样本外结论:", JSON.stringify(text.gtVerdict));
    if (!text.gtVerdict) { console.log("  样本外结论为空（没跑出来？）FAIL"); fail++; }

    // 展开折叠区：收起时容器宽度为 0，ECharts 会画成一条线 —— 必须有 toggle 补 resize
    const after = await cdp.ev(`(async () => {
      const fold = document.getElementById("vfySens");
      const c = document.getElementById("chartScan");
      const before = c ? Math.round(c.clientWidth) : null;
      fold.open = true;
      fold.dispatchEvent(new Event("toggle"));
      await new Promise((r) => setTimeout(r, 900));
      let instW = null;
      try { if (typeof S !== "undefined" && S.charts && S.charts.chartScan)
              instW = Math.round(S.charts.chartScan.getWidth()); } catch (e) {}
      return { before, after: c ? Math.round(c.clientWidth) : null, instW };
    })()`);
    console.log("  #chartScan 宽度:", after.before, "→", after.after,
      "| ECharts 实例宽:", after.instW);
    if (!after.after || after.after < 200) {
      console.log("  折叠区展开后图表容器仍没宽度 FAIL"); fail++;
    }
    // 实例宽和容器宽差太多说明 toggle 里那次 resize 没生效（图会窄一半）
    if (after.instW && Math.abs(after.instW - after.after) > 8) {
      console.log("  ECharts 实例宽度与容器不一致，resize 没补上 FAIL"); fail++;
    }

    // 切到「② 样本外」：这一段现在藏在隐藏面板里，而隐藏容器里初始化的 ECharts
    // 宽度是 0 —— 切过来不补 resize 就会画成贴左边的一条竖线。这种错在 DOM 上
    // 完全正常（容器有高度、有 canvas），只能量实例宽度。
    const tabOut = await cdp.ev(`(async () => {
      const btn = document.querySelector('[data-vfytab="out"]');
      if (btn) btn.click();
      await new Promise((r) => setTimeout(r, 1000));
      const pane = document.querySelector('[data-vfypane="out"]');
      const paneIn = document.querySelector('[data-vfypane="in"]');
      const c = document.getElementById("gtChart");
      let instW = null;
      try { if (S.charts && S.charts.gtChart) instW = Math.round(S.charts.gtChart.getWidth()); } catch (e) {}
      const de = document.documentElement;
      return { inHidden: paneIn ? paneIn.hidden : null,
               outHidden: pane ? pane.hidden : null,
               chartW: c ? Math.round(c.clientWidth) : null, instW,
               hOver: de.scrollWidth - de.clientWidth, hash: location.hash };
    })()`);
    console.log("  切到样本外:", JSON.stringify(tabOut));
    if (tabOut.inHidden !== true || tabOut.outHidden !== false) {
      console.log("  切标签后面板没对调 FAIL"); fail++;
    }
    if (tabOut.hash !== "#gate") { console.log("  切到样本外应写 #gate FAIL"); fail++; }
    if (tabOut.hOver > 1) { console.log("  样本外横溢 " + tabOut.hOver + "px FAIL"); fail++; }
    if (!tabOut.chartW || tabOut.chartW < 200) {
      console.log("  样本外净值图容器没有宽度 FAIL"); fail++;
    }
    if (tabOut.instW && tabOut.chartW && Math.abs(tabOut.instW - tabOut.chartW) > 8) {
      console.log("  样本外图实例宽 " + tabOut.instW + " ≠ 容器宽 " + tabOut.chartW + " FAIL"); fail++;
    }
  }

  cdp.ws.close();
  proc.kill();
  console.log(fail ? `\n失败 ${fail} 项` : "\n真机验证通过");
  process.exit(fail ? 1 : 0);
}

main().catch((e) => { console.error(e); process.exit(1); });
