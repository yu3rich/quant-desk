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
