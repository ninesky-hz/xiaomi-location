#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
小米云「查找设备」抓包器 —— 纯标准库 CDP 客户端

不依赖 playwright / requests / websocket-client，只用 Python 标准库
(socket / struct / base64 / hashlib / urllib / subprocess) 直连 Chrome DevTools Protocol。

用法:
    python tools/mi_capture.py                 # 抓包（会弹出 Chrome，需要你手动登录小米账号）
    python tools/mi_capture.py --headless      # 无头自检（不登录，只验证 CDP 通路）
    python tools/mi_capture.py --port 9222 --out D:/tmp/cap

工作方式:
    1. 用独立 user-data-dir 启动本机 Chrome，打开 https://i.mi.com/find/
    2. 通过 CDP Network domain 监听页面的**全部**网络请求
    3. 你在窗口里登录、点「定位」、点「响铃」，每一次操作的真实请求与响应体都会被记录
    4. Ctrl+C 或输入 q 结束，写入 <out>/raw.jsonl 与 <out>/summary.md

为什么不用 HAR 导出：手点导出容易漏、且拿不到响应体；CDP 能同时拿到
request payload、status、response body 与 cookie 名，正好够回填后端。
"""

import base64
import hashlib
import json
import os
import random
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.request

# ---------------------------------------------------------------- 配置

DEFAULT_PORT = 9222
TARGET_URL = "https://i.mi.com/find/"
INTERESTING = re.compile(r"/find/|/api/user/login|account\.xiaomi\.com|sts", re.I)

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


# ---------------------------------------------------------------- WebSocket

class WS:
    """最小 WebSocket 客户端（RFC 6455 文本帧），只够说 CDP。"""

    def __init__(self, url, timeout=30.0):
        m = re.match(r"ws://([^:/]+):(\d+)(/.*)$", url)
        if not m:
            raise ValueError("bad ws url: %r" % url)
        host, port, path = m.group(1), int(m.group(2)), m.group(3)
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            "GET %s HTTP/1.1\r\n"
            "Host: %s:%d\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Key: %s\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n"
        ) % (path, host, port, key)
        self.sock.sendall(req.encode())
        # 读握手响应头
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("handshake closed")
            buf += chunk
        if b"101" not in buf.split(b"\r\n")[0]:
            raise ConnectionError("handshake failed: %r" % buf[:200])
        self._rest = buf.split(b"\r\n\r\n", 1)[1]
        self._closed = False

    # -- 低层 ----------------------------------------------------------

    def _recv_exact(self, n):
        out = b""
        if self._rest:
            take = min(n, len(self._rest))
            out, self._rest = self._rest[:take], self._rest[take:]
            n -= take
        while n > 0:
            chunk = self.sock.recv(n)
            if not chunk:
                raise ConnectionError("socket closed")
            out += chunk
            n -= len(chunk)
        return out

    def _send_frame(self, payload, opcode=0x1):
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        header = bytearray([0x80 | opcode])
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", n)
        mask = os.urandom(4)
        header += mask
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def _recv_frame(self):
        """返回 (opcode, payload)，已处理分片。"""
        data = b""
        first_op = None
        while True:
            b1, b2 = self._recv_exact(2)
            fin = b1 & 0x80
            opcode = b1 & 0x0F
            masked = b2 & 0x80
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if masked else None
            payload = self._recv_exact(length) if length else b""
            if mask:
                payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
            if opcode == 0x8:  # close
                self._closed = True
                raise ConnectionError("server closed")
            if opcode == 0x9:  # ping
                self._send_frame(payload, opcode=0xA)
                continue
            if opcode == 0xA:  # pong
                continue
            if opcode == 0x0:  # continuation
                data += payload
                if fin:
                    return first_op, data
                continue
            first_op = opcode
            data = payload
            if fin:
                return first_op, data

    # -- 高层 ----------------------------------------------------------

    def send(self, text):
        self._send_frame(text, opcode=0x1)

    def recv(self):
        op, data = self._recv_frame()
        return data.decode("utf-8", "replace")

    def close(self):
        try:
            self._send_frame(b"", opcode=0x8)
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass


# ---------------------------------------------------------------- CDP

class CDP:
    def __init__(self, ws_url):
        self.ws = WS(ws_url)
        self._id = 0
        self.events = []          # 未消费的事件
        self._lock = threading.Lock()

    def call(self, method, params=None, timeout=30.0):
        """同步调用，期间收到的事件压进 self.events。"""
        self._id += 1
        mid = self._id
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        deadline = time.time() + timeout
        while time.time() < deadline:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError("%s -> %s" % (method, msg["error"]))
                return msg.get("result", {})
            if "method" in msg:
                with self._lock:
                    self.events.append(msg)
        raise TimeoutError("cdp timeout: %s" % method)

    def pump(self, timeout=0.5):
        """非阻塞收一轮事件。"""
        self.ws.sock.settimeout(timeout)
        out = []
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                msg = json.loads(self.ws.recv())
            except (socket.timeout, TimeoutError):
                break
            except ConnectionError:
                break
            if "method" in msg:
                out.append(msg)
        self.ws.sock.settimeout(30.0)
        return out

    def drain(self):
        with self._lock:
            ev, self.events = self.events, []
        return ev


# ---------------------------------------------------------------- 启动 Chrome

def find_browser():
    for p in CHROME_CANDIDATES:
        if os.path.isfile(p):
            return p
    raise FileNotFoundError("没找到 Chrome/Edge，改 CHROME_CANDIDATES")


def launch(browser, port, profile_dir, headless=False, url=TARGET_URL):
    os.makedirs(profile_dir, exist_ok=True)
    args = [
        browser,
        "--remote-debugging-port=%d" % port,
        "--user-data-dir=%s" % os.path.abspath(profile_dir),
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=Translate",
        "--restore-last-session=false",
    ]
    if headless:
        args.append("--headless=new")
    args.append(url)
    creation = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    proc = subprocess.Popen(args, creationflags=creation,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # 等端口就绪
    for _ in range(120):
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/json/version" % port, timeout=1) as r:
                if r.status == 200:
                    return proc
        except Exception:
            time.sleep(0.25)
    raise RuntimeError("Chrome 调试端口没起来（%d）" % port)


def pick_target(port):
    with urllib.request.urlopen("http://127.0.0.1:%d/json" % port, timeout=3) as r:
        targets = json.loads(r.read().decode())
    pages = [t for t in targets if t.get("type") == "page"]
    # 优先 i.mi.com
    for t in pages:
        if "mi.com" in (t.get("url") or ""):
            return t
    if pages:
        return pages[0]
    raise RuntimeError("没有可用 page target")


# ---------------------------------------------------------------- 抓包

def run(port=9222, out_dir=None, headless=False, profile=None):
    out_dir = out_dir or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "capture")
    os.makedirs(out_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    profile = profile or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".chrome-profile")

    browser = find_browser()
    print("[*] 浏览器: %s" % browser)
    print("[*] profile: %s" % os.path.abspath(profile))
    proc = launch(browser, port, profile, headless=headless)
    print("[*] Chrome 已启动，调试端口 %d" % port)

    target = pick_target(port)
    print("[*] target: %s" % target.get("url"))
    cdp = CDP(target["webSocketDebuggerUrl"])
    cdp.call("Network.enable", {"maxTotalBufferSize": 104857600,
                               "maxResourceBufferSize": 20971520})
    cdp.call("Page.enable")

    if not headless:
        print()
        print("=" * 66)
        print("  请在打开的 Chrome 窗口里完成下面几步（脚本自动记录）：")
        print("   1. 登录小米账号（账号/密码/短信验证码都在你手里，脚本不接触）")
        print("   2. 等页面进入「查找设备」列表")
        print("   3. 点一次【定位/刷新】按钮")
        print("   4. 点一次【播放声音】（手机会响，确认后停止）")
        print("   5. 回到这里按 Ctrl+C 结束")
        print("=" * 66)
        print()

    requests = {}        # requestId -> dict
    captured = []
    bodies_pending = []
    stop = threading.Event()

    def collect(evts):
        for ev in evts:
            m = ev.get("method")
            p = ev.get("params", {})
            if m == "Network.requestWillBeSent":
                rid = p.get("requestId")
                req = p.get("request", {})
                url = req.get("url", "")
                if not INTERESTING.search(url):
                    continue
                requests[rid] = {
                    "ts": time.strftime("%H:%M:%S"),
                    "requestId": rid,
                    "method": req.get("method"),
                    "url": url,
                    "postData": req.get("postData"),
                    "headers": {k: v for k, v in (req.get("headers") or {}).items()
                                if k.lower() in ("content-type", "cookie", "x-requested-with",
                                                 "referer", "origin", "authorization")},
                    "type": p.get("type"),
                }
            elif m == "Network.responseReceived":
                rid = p.get("requestId")
                if rid in requests:
                    r = p.get("response", {})
                    requests[rid]["status"] = r.get("status")
                    requests[rid]["mimeType"] = r.get("mimeType")
            elif m == "Network.loadingFinished":
                rid = p.get("requestId")
                if rid in requests:
                    bodies_pending.append(rid)
            elif m == "Network.loadingFailed":
                rid = p.get("requestId")
                if rid in requests:
                    requests[rid]["failed"] = p.get("errorText")

    def flush_bodies():
        while bodies_pending:
            rid = bodies_pending.pop(0)
            info = requests.get(rid)
            if not info:
                continue
            try:
                res = cdp.call("Network.getResponseBody", {"requestId": rid}, timeout=10)
                body = res.get("body", "")
                if res.get("base64Encoded"):
                    try:
                        body = base64.b64decode(body).decode("utf-8", "replace")
                    except Exception:
                        body = "<binary>"
                info["body"] = body[:200000]
            except Exception as exc:
                info["body_error"] = str(exc)
            if not info.get("_saved"):
                info["_saved"] = True
                captured.append(info)
                dump_one(out_dir, stamp, info)

    try:
        last_ping = time.time()
        while True:
            evts = cdp.pump(0.6)
            if evts:
                collect(evts)
                flush_bodies()
            if time.time() - last_ping > 5:
                last_ping = time.time()
                print("    ... 已捕获 %d 条 / 待取 body %d 条" % (len(captured), len(bodies_pending)),
                      flush=True)
    except KeyboardInterrupt:
        print("\n[*] 收工，整理结果 ...")
    finally:
        try:
            flush_bodies()
        except Exception:
            pass
        summary = write_summary(out_dir, stamp, captured)
        print("[+] 原始数据: %s" % os.path.join(out_dir, "raw-%s.jsonl" % stamp))
        print("[+] 端点汇总: %s" % summary)
        print("[+] 共 %d 条命中" % len(captured))
        try:
            cdp.ws.close()
        except Exception:
            pass
    return 0


def dump_one(out_dir, stamp, info):
    path = os.path.join(out_dir, "raw-%s.jsonl" % stamp)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(info, ensure_ascii=False) + "\n")


def write_summary(out_dir, stamp, captured):
    """按端点归并，输出人能看的 summary.md。"""
    groups = {}
    for it in captured:
        key = (it.get("method"), re.sub(r"\?.*$", "", it.get("url", "")))
        groups.setdefault(key, []).append(it)

    lines = ["# 小米云抓包汇总 %s" % stamp, "", "共 %d 条请求 / %d 个端点" % (len(captured), len(groups)), ""]
    for (method, url), items in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        lines.append("## %s %s" % (method, url))
        lines.append("")
        lines.append("- 命中次数: %d" % len(items))
        last = items[-1]
        qs = last["url"].split("?", 1)[1] if "?" in last["url"] else ""
        if qs:
            lines.append("- query: `%s`" % qs)
        if last.get("postData"):
            lines.append("- body: `%s`" % last["postData"][:2000])
        if last.get("headers", {}).get("content-type"):
            lines.append("- content-type: %s" % last["headers"]["content-type"])
        lines.append("- 最近一次状态: %s" % last.get("status"))
        body = last.get("body") or ""
        if body:
            pretty = body
            try:
                pretty = json.dumps(json.loads(body), ensure_ascii=False, indent=2)
            except Exception:
                pass
            lines.append("")
            lines.append("```json")
            lines.append(pretty[:8000])
            lines.append("```")
        lines.append("")
    path = os.path.join(out_dir, "summary-%s.md" % stamp)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return path


# ---------------------------------------------------------------- 自检

def selftest(port=9222):
    """不登录，只验证 CDP 通路与页面内 fetch 能力。"""
    profile = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".chrome-selftest")
    browser = find_browser()
    proc = launch(browser, port, profile, headless=True, url="https://example.com/")
    try:
        target = pick_target(port)
        cdp = CDP(target["webSocketDebuggerUrl"])
        cdp.call("Runtime.enable")
        r = cdp.call("Runtime.evaluate", {"expression": "1+1", "returnByValue": True})
        print("[selftest] 1+1 =", r.get("result", {}).get("value"))
        r = cdp.call("Runtime.evaluate", {
            "expression": "JSON.stringify({ua:navigator.userAgent.slice(0,60), ok:!!window.fetch})",
            "returnByValue": True})
        print("[selftest] page:", r.get("result", {}).get("value"))
        print("[selftest] CDP OK —— 抓包器可用")
    finally:
        try:
            proc.terminate()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--out", default=None)
    ap.add_argument("--profile", default=None)
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        sys.exit(selftest(a.port))
    sys.exit(run(port=a.port, out_dir=a.out, headless=a.headless, profile=a.profile))
