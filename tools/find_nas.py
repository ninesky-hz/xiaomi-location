#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""扫局域网找 NAS / Docker 宿主机。

用法：
    python tools/find_nas.py                # 扫 192.168.1.0/24 常见 NAS 端口
    python tools/find_nas.py 192.168.10     # 指定网段前三段

判定依据不是「端口开着」而是「HTTP 响应像 NAS 管理页」——
群晖 / 绿联 / 极空间 / 威联通 / Unraid / TrueNAS 都会在首页或登录接口
露出品牌特征串，靠这个认比靠端口号靠谱得多。
"""
import concurrent.futures as cf
import socket
import ssl
import sys
import urllib.request

# 常见 NAS / 媒体 / 容器管理端口
PORTS = [22, 80, 443, 5000, 5001, 9999, 8080, 8443, 9000, 3000,
         5055, 7878, 8096, 8920, 32400, 5244, 5666, 2375, 2376]

# 品牌特征：命中即认定
SIGNS = {
    "synology": ["synology", "diskstation", "dsm"],
    "ugreen": ["ugreen", "绿联", "nasync"],
    "zspace": ["zspace", "极空间"],
    "qnap": ["qnap", "qts"],
    "unraid": ["unraid"],
    "truenas": ["truenas", "freenas"],
    "openmediavault": ["openmediavault", "omv"],
    "docker": ["docker"],
    "jellyfin": ["jellyfin"],
    "emby": ["emby"],
    "plex": ["plex"],
    "alist": ["alist"],
}


def probe(host: str, port: int, timeout: float = 0.6):
    """返回 (port, banner) 或 None。banner 是探测到的品牌名或 HTTP 状态。"""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            pass
    except OSError:
        return None

    # 22 端口只报开放，不抓 banner（避免触发 sshd 的 MaxStartups）
    if port == 22:
        return (port, "ssh")

    scheme = "https" if port in (443, 5001, 8443, 8920, 2376) else "http"
    url = "%s://%s:%d/" % (scheme, host, port)
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "nas-scan"})
        with urllib.request.urlopen(req, timeout=1.5, context=ctx) as r:
            body = r.read(4096).decode("utf-8", "ignore").lower()
            head = " ".join(str(v) for v in r.headers.values()).lower()
            blob = body + " " + head
            for brand, keys in SIGNS.items():
                if any(k in blob for k in keys):
                    return (port, brand)
            return (port, "http %d" % r.status)
    except urllib.error.HTTPError as e:
        # 401/403 也算活着，读 body 找特征
        try:
            body = e.read(2048).decode("utf-8", "ignore").lower()
        except Exception:
            body = ""
        head = " ".join(str(v) for v in e.headers.values()).lower() if e.headers else ""
        blob = body + " " + head
        for brand, keys in SIGNS.items():
            if any(k in blob for k in keys):
                return (port, brand)
        return (port, "http %d" % e.code)
    except Exception:
        return (port, "tcp")


def main() -> int:
    prefix = sys.argv[1] if len(sys.argv) > 1 else "192.168.10"
    hosts = ["%s.%d" % (prefix, i) for i in range(1, 255)]
    jobs = [(h, p) for h in hosts for p in PORTS]
    print("扫描 %s.0/24，%d 个端口组合…" % (prefix, len(jobs)))

    found = {}
    with cf.ThreadPoolExecutor(max_workers=256) as ex:
        futs = {ex.submit(probe, h, p): (h, p) for h, p in jobs}
        for f in cf.as_completed(futs):
            try:
                r = f.result()
            except Exception:
                continue
            if not r:
                continue
            port, banner = r
            found.setdefault(futs[f][0], []).append((port, banner))

    if not found:
        print("没扫到任何设备。检查是否同网段 / 防火墙。")
        return 1

    for host in sorted(found, key=lambda x: int(x.rsplit(".", 1)[-1])):
        items = sorted(found[host])
        tags = " ".join("%d:%s" % (p, b) for p, b in items)
        print("  %-15s %s" % (host, tags))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
