#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""证明「Playwright 只用于登录，之后纯 HTTP 就能跑」：

1. 从抓包 Chrome 用 CDP Network.getAllCookies 导出全部 cookie（含 HttpOnly）
2. 用标准库 urllib 直接请求 i.mi.com 私有接口，不经过浏览器
3. 打印设备列表 + 验证 serviceToken 注入

用法: python tools/probe_pure_http.py
产出: data/capture/cookies.json
"""
from __future__ import annotations

import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mi_capture import CDP, pick_target  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "capture" / "cookies.json"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36")
BASE = "https://i.mi.com"


def dump_cookies() -> dict:
    target = pick_target(9222)
    cdp = CDP(target["webSocketDebuggerUrl"])
    cdp.call("Network.enable")
    res = cdp.call("Network.getAllCookies", {})
    jar = {}
    for c in res.get("cookies", []):
        dom = c.get("domain") or ""
        if "mi.com" not in dom:
            continue
        jar[c["name"]] = c["value"]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(jar, ensure_ascii=False, indent=2), encoding="utf-8")
    return jar


def _cookie_header(jar: dict) -> str:
    return "; ".join("%s=%s" % (k, v) for k, v in jar.items())


def http_get(path: str, jar: dict, params: dict | None = None) -> str:
    q = dict(params or {})
    q.setdefault("ts", int(time.time() * 1000))
    url = BASE + path + ("?" + urllib.parse.urlencode(q) if q else "")
    req = urllib.request.Request(url, headers={
        "Cookie": _cookie_header(jar),
        "Accept": "application/json, text/plain, */*",
        "Referer": BASE + "/find/",
        "X-Requested-With": "XMLHttpRequest",
        "User-Agent": UA,
    })
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8", "replace")


def http_post(path: str, jar: dict, form: dict) -> str:
    body = dict(form)
    body.setdefault("ts", str(int(time.time() * 1000)))
    if "serviceToken" in jar:
        body.setdefault("serviceToken", jar["serviceToken"])
    data = urllib.parse.urlencode(body).encode()
    req = urllib.request.Request(BASE + path, data=data, headers={
        "Cookie": _cookie_header(jar),
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "Accept": "application/json, text/plain, */*",
        "Referer": BASE + "/find/",
        "X-Requested-With": "XMLHttpRequest",
        "User-Agent": UA,
    })
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8", "replace")


def main() -> int:
    print("[1] 从浏览器导出 cookie")
    jar = dump_cookies()
    print("    拿到 %d 个 cookie: %s" % (len(jar), sorted(jar)))
    if "serviceToken" not in jar:
        print("    !! 没有 serviceToken，先登录一次")
        return 2
    print("    serviceToken 长度 %d" % len(jar["serviceToken"]))

    print("[2] 纯 HTTP 请求设备列表（不经过浏览器）")
    raw = http_get("/find/v3/device/status/list", jar)
    obj = json.loads(raw)
    print("    result=%s code=%s devices=%d"
          % (obj.get("result"), obj.get("code"), len(obj.get("data", {}).get("deviceList", []))))
    devs = obj.get("data", {}).get("deviceList", [])
    for d in devs:
        comp = (d.get("componentList") or [{}])[0]
        loc = ((comp.get("locationList") or [{}])[0])
        print("    - %-14s online=%-5s batt=%-4s" % (d.get("deviceType"), comp.get("online"),
                                                   (comp.get("batteryInfo") or {}).get("level")))

    print("[3] 纯 HTTP 触发定位（syncMode=2）")
    phone = next((d for d in devs if d.get("deviceType") == "phone"), None)
    if phone:
        raw = http_get("/find/v3/device/status", jar,
                       {"targetUserId": phone["userId"], "targetFid": phone["fid"], "syncMode": 2})
        o = json.loads(raw)
        print("    code=%s isLocating=%s" % (o.get("code"), o.get("data", {}).get("isLocating")))

    print("[4] 纯 HTTP 发响铃命令（会真的响，2 秒后自动停）")
    if phone:
        comp = (phone.get("componentList") or [{}])[0]
        base = {
            "targetUserId": phone["userId"],
            "targetFid": phone["fid"],
            "targetComponentId": comp.get("componentId", 0),
            "fromDeviceName": "",
        }
        r1 = json.loads(http_post("/find/v2/device/command/send", jar, dict(base, commandType=6)))
        print("    play_sound -> code=%s desc=%s" % (r1.get("code"), r1.get("description")))
        time.sleep(2)
        r2 = json.loads(http_post("/find/v2/device/command/send", jar, dict(base, commandType=7)))
        print("    stop_sound -> code=%s desc=%s" % (r2.get("code"), r2.get("description")))

    print("\n结论：登录之后纯 HTTP 就能完整驱动，Playwright 只在登录/过验证码时需要。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
