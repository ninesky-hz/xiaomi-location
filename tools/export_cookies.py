#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从本机 Chrome 导出小米云 cookie，并可一键推给远端后端。

为什么需要它：
    NAS / fnOS / 群晖没有桌面，容器里弹不出可交互的浏览器，
    小米的人机验证永远过不了。所以「登录」这件事只能在有屏幕的机器上做，
    做完把 cookie 搬到容器里。

用法：
    python tools/export_cookies.py
        打开 Chrome（复用 .chrome-profile 的登录态），导出到 data/cookies.json
        并在本地直接验一次设备列表。

    python tools/export_cookies.py --push http://192.168.1.100:8080
        额外 POST 到远端 /auth/import，导入后当场打印验证结果。

    python tools/export_cookies.py --push http://NAS:8080 --api-key xxx
        后端设了 API_KEY 时带上。

前置：本机 Chrome 里这个小米账号是登录状态。没登录的话，
      脚本会把 i.mi.com/find 打开，你手动登录一次再重跑。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mi_capture import CDP, find_browser, launch, pick_target  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "cookies.json"
PROFILE = ROOT / ".chrome-profile"
FIND_URL = "https://i.mi.com/find/"
LIST_URL = "https://i.mi.com/find/v3/device/status/list"


def dump_cookies(port: int = 9222) -> dict:
    target = pick_target(port)
    cdp = CDP(target["webSocketDebuggerUrl"])
    cdp.call("Network.enable")
    res = cdp.call("Network.getAllCookies", {})
    jar = {}
    for c in res.get("cookies", []):
        if "mi.com" not in (c.get("domain") or ""):
            continue
        jar[c["name"]] = c["value"]
    try:
        cdp.ws.close()
    except Exception:
        pass
    return jar


def verify(jar: dict) -> tuple[bool, str]:
    """用导出值走一次纯 HTTP，确认 cookie 真的能用。"""
    cookie = "; ".join("%s=%s" % (k, v) for k, v in jar.items())
    url = "%s?ts=%d" % (LIST_URL, int(time.time() * 1000))
    req = urllib.request.Request(url, headers={
        "Cookie": cookie,
        "Accept": "application/json, text/plain, */*",
        "Referer": FIND_URL,
        "Origin": "https://i.mi.com",
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/141.0.0.0 Safari/537.36"),
        "X-Requested-With": "XMLHttpRequest",
    })
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            body = json.loads(r.read().decode("utf-8"))
    except Exception as e:  # noqa: BLE001
        return False, "请求失败: %s" % e

    if str(body.get("code")) != "0":
        return False, "code=%s %s" % (body.get("code"), body.get("description"))

    devs = (body.get("data") or {}).get("deviceList") or []
    names = []
    for d in devs:
        nm = "?"
        for c in (d.get("componentList") or []):
            pass
        model = d.get("componentModelInfo") or {}
        for k in model:
            raw = (model[k] or {}).get("modelName") or {}
            zh = raw.get("zhCN") if isinstance(raw, dict) else None
            if zh:
                try:
                    nm = json.loads(zh).get("modelName", "?")
                except Exception:
                    nm = "?"
                break
        names.append(nm)
    return True, "%d 台设备: %s" % (len(devs), ", ".join(names))


def push(base: str, jar: dict, api_key: str = "") -> dict:
    payload = json.dumps({
        "session_key": api_key,
        "cookies": jar,
    }).encode("utf-8")
    req = urllib.request.Request(
        base.rstrip("/") + "/auth/import",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return {"code": e.code, "message": e.read().decode("utf-8", "ignore")}
    except Exception as e:  # noqa: BLE001
        return {"code": -1, "message": str(e)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--push", default="", help="远端后端地址，如 http://192.168.1.100:8080")
    ap.add_argument("--api-key", default="", help="后端 API_KEY（若设了）")
    ap.add_argument("--port", type=int, default=9222, help="Chrome 调试端口")
    ap.add_argument("--no-launch", action="store_true",
                    help="复用已开着的 Chrome，不自己起")
    args = ap.parse_args()

    if not args.no_launch:
        browser = find_browser()
        if not browser:
            print("没找到 Chrome/Edge，请手动装一个或用 --no-launch 连已有实例")
            return 1
        print("启动 %s（profile=%s）…" % (browser, PROFILE))
        launch(browser, args.port, PROFILE, headless=False, url=FIND_URL)
        time.sleep(3)

    jar = dump_cookies(args.port)
    if not jar:
        print("没拿到任何 mi.com cookie —— 请在那个 Chrome 里登录一次再重跑")
        return 1

    token = jar.get("serviceToken", "")
    print("cookie %d 个，serviceToken %d 字符" % (len(jar), len(token)))
    if not token:
        print("缺 serviceToken，POST 会全部 401 —— 请重新登录再导出")
        return 1

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({
        "exported_at": int(time.time()),
        "user_id": jar.get("userId") or jar.get("cUserId", ""),
        "cookies": jar,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print("已写入 %s" % OUT)

    ok, msg = verify(jar)
    print("本地验证：%s — %s" % ("通过" if ok else "失败", msg))
    if not ok:
        print("导出的 cookie 用不了，先把登录态弄对再谈推送。")
        return 1

    if args.push:
        print("推送到 %s …" % args.push)
        res = push(args.push, jar, args.api_key)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        if res.get("code") != 0:
            return 1
        print("远端已可用。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
