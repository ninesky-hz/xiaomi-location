#!/usr/bin/env python3
"""对局域网在线主机扫常见面板端口，靠 HTTP 指纹认宝塔。

宝塔默认 8888，但随便就能改端口，所以范围放宽到 1-10000 的常用段。
只做 TCP connect + 一次 GET /，不发登录请求。
"""
from __future__ import annotations

import concurrent.futures as cf
import re
import socket
import ssl
import sys
import urllib.error
import urllib.request

# 常见面板 / 管理后台端口，而不是真的扫 1-65535
PORTS = sorted({
    80, 443, 8080, 8443, 888, 8888, 8889, 8890, 9999, 2087, 2082, 2083,
    7800, 7860, 9090, 9443, 10000, 18080, 2586,
    3000, 3128, 5000, 5001, 5601, 6080, 7001, 7002, 8000, 8006, 8069,
    8123, 8181, 8288, 8388, 8443, 8987, 9000, 9001, 9002, 9080, 9200, 9210,
    9100, 16601, 17000, 18000, 19000, 20000, 21000,
})

MARKERS = {
    "宝塔": ["bt.cn", "宝塔面板", "BT-Panel", "btpanel", "btwaf"],
    "1Panel": ["1panel", "1Panel"],
    "aaPanel": ["aapanel"],
    "宝塔防火墙": ["btwaf", "宝塔防火墙"],
}


def probe(host: str, port: int, timeout: float = 0.5) -> int | None:
    s = socket.socket()
    s.settimeout(timeout)
    try:
        return port if s.connect_ex((host, port)) == 0 else None
    finally:
        s.close()


def http_fp(host: str, port: int) -> tuple[str, list[str]] | None:
    for scheme in ("http", "https"):
        url = f"{scheme}://{host}:{port}/"
        ctx = ssl._create_unverified_context() if scheme == "https" else None  # noqa: S323
        try:
            with urllib.request.urlopen(url, timeout=3, context=ctx) as r:  # noqa: S310
                body = r.read(30000).decode("utf-8", "replace")
                hdr = dict(r.headers)
        except urllib.error.HTTPError as e:
            body = e.read(30000).decode("utf-8", "replace")
            hdr = dict(e.headers)
        except Exception:  # noqa: BLE001
            continue
        m = re.search(r"<title>(.*?)</title>", body, re.S | re.I)
        title = (m.group(1).strip()[:50] if m else "")
        hits = [k for k, words in MARKERS.items() if any(w in body for w in words)]
        server = hdr.get("Server", "")
        hint = f"{title!r} {server}".strip()
        return hint, hits
    return None


def main() -> None:
    hosts = sys.argv[1:] or [f"192.168.1.{i}" for i in (1, 5, 6, 7, 8, 9, 10, 119,
                                                         135, 192, 218, 224, 230, 240, 242, 254)]
    jobs = [(h, p) for h in hosts for p in PORTS]
    print(f"扫 {len(hosts)} 台主机 × {len(PORTS)} 端口 …", flush=True)
    open_ports: dict[str, list[int]] = {}
    with cf.ThreadPoolExecutor(max_workers=400) as ex:
        futs = {ex.submit(probe, h, p): (h, p) for h, p in jobs}
        for f in cf.as_completed(futs):
            r = f.result()
            if r:
                open_ports.setdefault(futs[f][0], []).append(r)
    print("\n--- 开放端口 ---")
    for h in sorted(open_ports, key=lambda x: int(x.split(".")[-1])):
        print(f"{h}: {sorted(open_ports[h])}")

    print("\n--- HTTP 指纹 ---")
    fp_jobs = [(h, p) for h, ps in open_ports.items() for p in ps]
    with cf.ThreadPoolExecutor(max_workers=60) as ex:
        for (h, p), res in zip(fp_jobs, ex.map(lambda a: http_fp(*a), fp_jobs)):
            if res:
                hint, hits = res
                flag = " ★宝塔" if "宝塔" in hits else ""
                print(f"{h}:{p:<6} {hint}{flag}")


if __name__ == "__main__":
    main()
