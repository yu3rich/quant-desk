# -*- coding: utf-8 -*-
"""临时探针：用 CDP 在真浏览器里量「模拟账户」面板的横溢。

静态检查和小 jsdom 测试都发现不了「ECharts 把 wrapper 宽度写成固定 px」
这类问题 —— 它只在真实布局里出现。这里用无头 Edge + CDP 实量
documentElement.scrollWidth，并打出所有右边界越界的元素祖先链。

跑法：.venv/Scripts/python.exe tools_probe.py [宽度...]
"""
import base64
import json
import os
import socket
import struct
import subprocess
import sys
import time
import urllib.request

EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
PORT = 9333
PROFILE = os.path.join(os.environ.get("TEMP", "/tmp"), "edge-probe-qd")


class WS:
    """够用的 WebSocket 客户端：只处理文本帧、不分片、不压缩。"""

    def __init__(self, url):
        _, rest = url.split("://", 1)
        hostport, path = rest.split("/", 1)
        host, port = hostport.split(":")
        self.sock = socket.create_connection((host, int(port)), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        req = ("GET /%s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\n"
               "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
               "Sec-WebSocket-Version: 13\r\n\r\n" % (path, hostport, key))
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += self.sock.recv(4096)
        self.buf = buf.split(b"\r\n\r\n", 1)[1]
        self.mid = 0

    def _read(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise IOError("连接已断")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, obj):
        data = json.dumps(obj).encode()
        hdr = b"\x81"
        n = len(data)
        if n < 126:
            hdr += struct.pack("!B", 0x80 | n)
        elif n < 65536:
            hdr += struct.pack("!BH", 0x80 | 126, n)
        else:
            hdr += struct.pack("!BQ", 0x80 | 127, n)
        mask = os.urandom(4)
        self.sock.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def recv(self):
        b1, b2 = self._read(2)
        n = b2 & 0x7F
        if n == 126:
            n = struct.unpack("!H", self._read(2))[0]
        elif n == 127:
            n = struct.unpack("!Q", self._read(8))[0]
        payload = self._read(n)
        op = b1 & 0x0F
        if op == 8:
            raise IOError("服务端关闭")
        return json.loads(payload.decode("utf-8", "replace"))

    def call(self, method, params=None):
        self.mid += 1
        mid = self.mid
        self.send({"id": mid, "method": method, "params": params or {}})
        while True:
            msg = self.recv()
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError("%s -> %s" % (method, msg["error"]))
                return msg.get("result") or {}


def main():
    widths = [int(x) for x in sys.argv[1:]] or [1440, 1180, 980, 760, 560]
    edge = subprocess.Popen([EDGE, "--headless=new", "--disable-gpu",
                             "--remote-debugging-port=%d" % PORT,
                             "--user-data-dir=" + PROFILE, "--no-first-run",
                             "--no-default-browser-check", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ws_url = None
    for _ in range(60):
        time.sleep(0.5)
        try:
            js = json.load(urllib.request.urlopen(
                "http://127.0.0.1:%d/json/list" % PORT, timeout=2))
            for t in js:
                if t.get("type") == "page":
                    ws_url = t["webSocketDebuggerUrl"]
                    break
        except Exception:
            pass
        if ws_url:
            break
    if not ws_url:
        print("连不上 Edge 调试端口")
        return 1

    ws = WS(ws_url)
    ws.call("Page.enable")
    ws.call("Runtime.enable")
    ws.call("Page.navigate", {"url": "http://127.0.0.1:8765/"})
    time.sleep(4)

    def ev(expr):
        r = ws.call("Runtime.evaluate", {"expression": expr, "awaitPromise": True,
                                         "returnByValue": True})
        return (r.get("result") or {}).get("value")

    ev("switchTab('target'); 1")
    time.sleep(2.5)
    # 指定账户：默认账户可能空仓，量出来是「无溢出」的假绿。
    # 必须放在 switchTab 之后 —— init 自己会 simLoad() 一次默认账户，
    # 抢在它前面加载会被覆盖回 7，量到的还是空账户。
    aid = os.environ.get("QD_AID", "")
    if aid:
        ev("simLoad(%s); 1" % aid)
        time.sleep(2.5)

    # 面板里到底有没有内容（没数据时量出来的宽度是假的「无溢出」）
    diag = ev("JSON.stringify({aid: SIM.aid, t0: (SIM.data&&SIM.data.t0&&SIM.data.t0.count), "
              "deep: Object.keys((SIM.data&&SIM.data.deep&&SIM.data.deep.items)||{}).length, "
              "cur: (SIM.data&&SIM.data.current&&SIM.data.current.id)})")
    print("SIM 状态:", diag)
    info = ev("""(() => {
      const d = document, p = d.querySelector('[data-panel="target"]');
      return {shown: !!p && !p.hidden,
              tables: p ? p.querySelectorAll('table').length : 0,
              t0: d.querySelectorAll('#simT0Body tr').length,
              deep: d.querySelectorAll('#simDeepBody tr').length,
              kpis: d.querySelectorAll('#simKpis .kpi').length};
    })()""")
    print("面板状态:", json.dumps(info, ensure_ascii=False))

    # 机制检查：人工确认那一整套（待确认卡 / 模式下拉 / 闸门字段）必须消失，
    # 而自主运行那条状态条与手动下单必须还在 —— 删多了比删少了更难发现，
    # 因为页面照样能加载，只是「想手动补一单」时找不到入口。
    mech = ev("""(() => {
      const d = document;
      const gone = ['#simPendCard', '#simPendBody', '#btnSimApproveAll', '#simMode',
                    '#simGOrder', '#simGTurn', '#simGDd', '#simGGap',
                    '#simGFirst', '#simGExit', '#simGNew'];
      const alive = ['#simAuto', '#simAutoTitle', '#simAutoKpi', '#simMCode', '#simMSide',
                     '#simMQty', '#simStopLoss', '#simTakeProfit', '#simTrail', '#simRiskCard'];
      return {stillThere: gone.filter(s => d.querySelector(s)),
              missing: alive.filter(s => !d.querySelector(s)),
              autoText: (d.querySelector('#simAutoTitle') || {}).textContent || '',
              titles: d.querySelectorAll('[title]').length};
    })()""")
    print("机制检查:", json.dumps(mech, ensure_ascii=False))
    mech_bad = 0
    if mech["stillThere"]:
        mech_bad += 1
        print("  !! 人工确认机制仍有残留:", mech["stillThere"])
    if mech["missing"]:
        mech_bad += 1
        print("  !! 自主运行/手动下单的控件丢了:", mech["missing"])
    if mech["titles"]:
        mech_bad += 1
        print("  !! 还有 %d 个原生 title（应统一用 data-tip）" % mech["titles"])

    # 本轮新功能：板块角标（候选榜 / 选股历史共用）与账户来源卡。
    # 角标判定必须真在浏览器里跑一遍 —— jsdom 测得到函数，测不到「页面上有」。
    feat = ev("""(() => {
      const d = document;
      const tags = typeof boardTag === 'function'
        ? ['688111','600000','300750','000001','430047'].map(c => boardTag(c).tag).join('') : '';
      return {tags: tags,
              acct: {source: !!d.querySelector('#acctSource'),
                     probe: !!d.querySelector('#btnAcctProbe'),
                     snap: !!d.querySelector('#acctSnap'),
                     thsAccount: !!d.querySelector('#acctThsAccount'),
                     thsAuto: !!d.querySelector('#acctThsAuto'),
                     pwType: (d.querySelector('#acctThsPw') || {}).type || ''},
              candRows: d.querySelectorAll('#scrBody tr').length,
              candBadges: d.querySelectorAll('#scrBody .bd').length};
    })()""")
    print("新功能检查:", json.dumps(feat, ensure_ascii=False))
    if feat["tags"] != "科沪创深北":
        mech_bad += 1
        print("  !! 板块判定不对：%s" % feat["tags"])
    if not all(feat["acct"].values()):
        mech_bad += 1
        print("  !! 账户来源卡控件缺失: %s" % feat["acct"])
    if feat["acct"]["pwType"] != "password":
        mech_bad += 1
        print("  !! 交易密码框不是 password 类型（会明文显示）")
    if feat["candRows"] and not feat["candBadges"]:
        mech_bad += 1
        print("  !! 候选榜有 %d 行却没有板块角标" % feat["candRows"])

    # 文案与裁切：这两样静态检查都看不出来 —— 叠字是数据拼出来的，
    # 裁切取决于真实字体宽度。逐条把面板里的可见文字取出来看。
    txt = ev("""(() => {
      const d = document, p = d.querySelector('[data-panel="target"]');
      const bar = d.querySelector('#simAuto');
      const cut = [];
      p.querySelectorAll('td,th,span,h3,p,.hint,.caption,label').forEach(el => {
        if (!el.offsetParent) return;
        const cs = getComputedStyle(el);
        if (cs.overflow === 'hidden' && cs.textOverflow === 'ellipsis') return; // 设计上就截断
        if (el.scrollWidth > el.clientWidth + 2 && el.clientWidth > 0)
          cut.push({t: el.tagName, c: String(el.className||'').slice(0,30),
                    txt: String(el.textContent||'').trim().slice(0,40),
                    sw: el.scrollWidth, cw: el.clientWidth});
      });
      return {bar: bar ? String(bar.textContent||'').replace(/\\s+/g,' ').trim() : '',
              all: String(p.textContent||''),
              cut: cut.slice(0,6), ncut: cut.length};
    })()""")
    print("状态条:", txt["bar"])
    # 只查「机制性」措辞。「已批准」是委托状态的正常标签（委托生成即 approved），
    # 不能一起查 —— 否则这个检查会永远红，等于没有检查。
    for w in ("待确认", "人工确认", "抛给人", "批准并", "否决"):
        if w in txt["all"]:
            mech_bad += 1
            print("  !! 页面里仍有「%s」字样" % w)
    if txt["ncut"]:
        print("  !! %d 处文字被裁切（未走 ellipsis 的硬裁）" % txt["ncut"])
        for c in txt["cut"]:
            print("        %s.%s %r scrollWidth=%d clientWidth=%d"
                  % (c["t"], c["c"], c["txt"], c["sw"], c["cw"]))
        mech_bad += 1
    else:
        print("  文字裁切: 0 处")

    bad = 0
    for w in widths:
        ws.call("Emulation.setDeviceMetricsOverride",
                {"width": w, "height": 1000, "deviceScaleFactor": 1, "mobile": False})
        # 覆写设备尺寸不一定派发 resize，而本站的 ECharts 靠 resize 重算宽度
        ev("window.dispatchEvent(new Event('resize')); 1")
        time.sleep(1.2)
        r = ev("""(() => {
          const d = document, doc = d.documentElement;
          const W = doc.clientWidth;
          const over = doc.scrollWidth - W;
          const bad = [];
          d.querySelectorAll('[data-panel="target"] *').forEach(el => {
            const b = el.getBoundingClientRect();
            if (b.width > 0 && b.right > W + 1) {
              // 落在 .scroll 里的越界是「表格自己横向滚动」，属于设计；
              // 落在别处才是真的把页面撑宽了。
              const inScroll = !!el.closest('.scroll');
              bad.push({t: el.tagName, c: String(el.className || '').slice(0, 40),
                        r: Math.round(b.right), w: Math.round(b.width), s: inScroll});
            }
          });
          return {W, over, bad: bad.slice(0, 8), n: bad.length};
        })()""")
        flag = "OK  " if r["over"] <= 1 else "溢出"
        print("  %s 视口 %4d  scrollWidth 溢出 %+d 越界元素 %d"
              % (flag, r["W"], r["over"], r["n"]))
        loose = [x for x in r["bad"] if not x["s"]]
        if loose:
            bad += 1
            for x in loose:
                print("        %s.%s  right=%d  width=%d" % (x["t"], x["c"], x["r"], x["w"]))
        if r["over"] > 1:
            bad += 1
        if w == widths[-1]:
            shot = ws.call("Page.captureScreenshot", {"format": "png"})
            with open("probe-shot.png", "wb") as f:
                f.write(base64.b64decode(shot["data"]))
            print("  截图: probe-shot.png (%dpx)" % w)

    # 账户来源卡藏在 hub 的「实盘账户」标签里，上面的循环只量了 target 面板。
    # 单独切过去量窄屏：这张卡有三组条件字段，最容易在 400px 下撑宽页面。
    # 口径与能力边界整卡已搬进「关于 → 实盘复盘」，所以这里只剩一张卡，
    # 改成查「卡片还在 + 跳转入口还在」，别再按两张卡断言。
    ev("switchTab('hub'); hubTab('real'); 1")
    time.sleep(2)
    for w in (860, 400):
        ws.call("Emulation.setDeviceMetricsOverride",
                {"width": w, "height": 1000, "deviceScaleFactor": 1, "mobile": False})
        ev("window.dispatchEvent(new Event('resize')); 1")
        time.sleep(1)
        r = ev("""(() => {
          const d = document, de = d.documentElement;
          const p = d.querySelector('.hub-pane[data-hubtab="real"]');
          return {shown: !!p && !!p.offsetParent,
                  cards: p ? p.querySelectorAll('.card').length : 0,
                  link: !!(p && p.querySelector('[data-about="real"]')),
                  old: !!(p && /口径与能力边界/.test(p.textContent)),
                  over: de.scrollWidth - de.clientWidth};
        })()""")
        print("  实盘账户卡 %4d: 显示=%s 卡片=%d 跳转=%s 旧口径卡=%s 溢出=%+d"
              % (w, r["shown"], r["cards"], r["link"], r["old"], r["over"]))
        if not r["shown"] or r["cards"] < 1 or r["over"] > 1:
            mech_bad += 1
        if not r["link"]:
            mech_bad += 1
            print("  !! 卡片上找不到「口径与边界」跳转入口")
        if r["old"]:
            mech_bad += 1
            print("  !! 口径卡还留在页面上（应与关于重复）")

    # 关于页：口径搬过来之后，它是唯一完整说明，窄屏也必须不横溢。
    ev("switchTab('about'); 1")
    time.sleep(1.5)
    for w in (1180, 860, 400):
        ws.call("Emulation.setDeviceMetricsOverride",
                {"width": w, "height": 1000, "deviceScaleFactor": 1, "mobile": False})
        ev("window.dispatchEvent(new Event('resize')); 1")
        time.sleep(1)
        r = ev("""(() => {
          const d = document, de = d.documentElement;
          const doc = d.querySelector('#abDoc');
          const want = ['各段节奏', '买卖点与模拟成交', '因子体检', '选股记录与 A/B',
                        '账户来源与凭据', '自动刷新与收盘日结', '历史数据回流', '收益与费用口径'];
          const txt = String((doc || {}).textContent || '');
          return {secs: d.querySelectorAll('#abDoc .ab-sec').length,
                  miss: want.filter(x => txt.indexOf(x) < 0),
                  over: de.scrollWidth - de.clientWidth};
        })()""")
        print("  关于页 %4d: 章节=%d 缺=%s 溢出=%+d"
              % (w, r["secs"], r["miss"] or "无", r["over"]))
        if r["miss"] or r["over"] > 1 or r["secs"] < 14:
            mech_bad += 1

    # 卡片上的入口必须真的切页并滚到对应章节（口径只写一处，入口不能是死链）。
    ev("switchTab('hub'); hubTab('real'); 1")
    time.sleep(1.2)
    jump = ev("""(() => {
      const a = document.querySelector('.hub-pane[data-hubtab="real"] [data-about="real"]');
      if (!a) return {err: '没有入口'};
      a.click();
      return {tab: document.querySelector('.tab[data-tab="about"]').classList.contains('on'),
              body: document.body.dataset.page};
    })()""")
    print("跳转检查:", json.dumps(jump, ensure_ascii=False))
    if not jump.get("tab") or jump.get("body") != "about":
        mech_bad += 1
        print("  !! 点入口没有切到关于页")
    # smooth 滚动是动画：1.2s 时可能还没滚到位，量到 160px 就把目录高亮误判成上一节。
    time.sleep(2.4)
    pos = ev("""(() => {
      const el = document.querySelector('#ab-real');
      const head = document.querySelector('#abToc a.on');
      return {scrolled: el ? Math.round(el.getBoundingClientRect().top) : null,
              toc: head ? String(head.textContent || '').trim().slice(0, 12) : ''};
    })()""")
    print("滚动位置:", json.dumps(pos, ensure_ascii=False))
    if pos["scrolled"] is None or pos["scrolled"] > 400:
        mech_bad += 1
        print("  !! 没有滚到「实盘复盘」章节（top=%s）" % pos["scrolled"])
    if pos["toc"] != "实盘复盘":
        mech_bad += 1
        print("  !! 目录高亮停在「%s」，没跟上跳转" % pos["toc"])

    # 选股历史的角标走的是另一条渲染函数（pkDetail），jsdom 测过还不够：
    # 真浏览器里再确认一次「有行就有角标」。
    ev("switchTab('picks'); 1")
    time.sleep(2.5)
    pk = ev("""(() => {
      const p = document.querySelector('[data-panel="picks"]');
      return {shown: !!p && !!p.offsetParent,
              rows: p ? p.querySelectorAll('.pk-line').length : 0,
              badges: p ? p.querySelectorAll('.pk-line .bd').length : 0};
    })()""")
    print("选股历史角标:", json.dumps(pk, ensure_ascii=False))
    if pk["rows"] and pk["badges"] != pk["rows"]:
        mech_bad += 1
        print("  !! 选股历史 %d 行，只有 %d 个角标" % (pk["rows"], pk["badges"]))
    try:
        ws.sock.close()
    except Exception:
        pass
    # 只关自己启动的那个：原来 taskkill /IM msedge.exe 会把用户正在用的浏览器
    # 一起杀掉（无头实例和日常浏览器的进程名相同），代价远大于这点清理。
    try:
        edge.kill()
        edge.wait(timeout=10)
    except Exception:
        pass
    return 1 if (bad or mech_bad) else 0


if __name__ == "__main__":
    sys.exit(main())
