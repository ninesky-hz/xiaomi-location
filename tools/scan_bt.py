#!/usr/bin/env python3
"""扫局域网里的宝塔面板（默认 8888，也看 888/8443 和常见面板端口）。

只做 TCP 连通 + HTTP 指纹，不发任何登录请求。
"""
from __future__ import annotations

import concurrent.futures as cf
import re
import socket
import sys
import urllib.error
import urllib.request

PORTS = [8888, 888, 8443, 7800, 8889, 9999, 2087, 9200]
MARKERS = [
    ("宝塔", ["bt.cn", "宝塔面板", "BT-Panel", "btpanel", "panel_bt"]),
    ("1Panel", ["1panel", "1Panel"]),
    ("aaPanel", ["aapanel", "AApanel"]),
    ("宝塔Nginx", ["btwaf"]),
]


def probe(host: str, port: int, timeout: float = 0.6) -> str | None:
    s = socket.socket()
    s.settimeout(timeout)
    try:
        if s.connect_ex((host, port)) != 0:
            return None
        try:
            s.sendall(f"HEAD / HTTP/1.0\r\nHost: {host}\r\n\r\n".encode())
            data = s.recv(2048).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            return f"{host}:{port} 开放（非 HTTP）"
        return f"{host}:{port} 开放 | {data.splitlines()[0] if data else '无响应'}"
    finally:
        s.close()


def fingerprint(host: str, port: int) -> str:
    for scheme in ("http", "https"):
        url = f"{scheme}://{host}:{port}/"
        try:
            ctx = None
            if scheme == "https":
                import ssl

                ctx = ssl._create_unverified_context()  # noqa: S323
            with urllib.request.urlopen(url, timeout=3, context=ctx) as r:  # noqa: S310
                body = r.read(20000).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            body = e.read(20000).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            continue
        m = re.search(r"<title>(.*?)</title>", body, re.S | re.I)
        title = m.group(1).strip()[:60] if m else ""
        hits = [name for name, words in MARKERS if any(w in body for w in words)]
        return f"  title={title!r} 识别={hits or '未知'}"
    return "  （无 HTTP 响应）"


def main() -> None:
    prefix = sys.argv[1] if len(sys.argv) > 1 else "192.168.1."
    hosts = [f"{prefix}{i}" for i in range(1, 255)]
    jobs = [(h, p) for h in hosts for p in PORTS]
    print(f"扫 {prefix}0/24 的 {PORTS} …", flush=True)
    found = []
    with cf.ThreadPoolExecutor(max_workers=200) as ex:
        futs = {ex.submit(probe, h, p): (h, p) for h, p in jobs}
        for f in cf.as_completed(futs):
            r = f.result()
            if r:
                found.append(r)
    for line in sorted(found):
        print(line, flush=True)
    # 对看起来像面板的端口做指纹
    print("\n--- 指纹 ---", flush=True)
    for line in sorted(found):
        host, port = line.split(" ")[0].split(":")
        if port in {"8888", "888", "8443", "8889", "9999", "2087", "9200", "7800"}:
            print(f"{host}:{port}{fingerprint(host, int(port))}", flush=True)


if __name__ == "__main__":
    main()
