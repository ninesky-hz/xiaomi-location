#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""真·集成测试：不启动 FastAPI，直接驱动 xiaomi_api_server.py 里的网络层。

用抓包得到的真实 cookie 打真实接口，验证：
  1. _mi_get(设备列表) → 解析出设备
  2. _mi_get(syncMode=2 定位)
  3. _mi_post(停止响铃 commandType=7)  ← 用无害命令验证 POST + serviceToken 链路

用法（先跑 tools/probe_pure_http.py 导出 cookie）:
    python tools/test_live.py
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "docker" / "xiaomi_api_server.py"
COOKIES = ROOT / "data" / "capture" / "cookies.json"


class _Stub:
    def __init__(self, *a, **k):
        pass

    def __call__(self, *a, **k):
        return _Stub()

    def __getattr__(self, n):
        return _Stub()

    def __iter__(self):
        return iter(())

    def __mro_entries__(self, bases):
        return (object,)


class _Mod(types.ModuleType):
    def __getattr__(self, n):
        return _Stub()


def _load():
    # 只 stub 真正缺的包；httpx 若存在就用不到兜底路径
    for name in ("fastapi", "pydantic", "playwright", "playwright.async_api"):
        sys.modules[name] = _Mod(name)
    spec = importlib.util.spec_from_file_location("xapi", SERVER)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["xapi"] = mod
    spec.loader.exec_module(mod)
    return mod


async def main() -> int:
    mod = _load()
    if not COOKIES.exists():
        print("!! 缺 %s，先跑 python tools/probe_pure_http.py" % COOKIES)
        return 2
    jar = json.loads(COOKIES.read_text(encoding="utf-8"))
    mod.SESS.cookies = dict(jar)
    mod.SESS.user_id = jar.get("userId", "")
    mod.SESS.username = ""              # 不触发重登（没有密码）
    mod.SESS.logged_in_at = 9e18         # 永不过期
    print("[0] 注入 %d 个 cookie，httpx=%s" % (len(jar), mod._HAS_HTTPX))

    print("[1] GET 设备列表")
    r = await mod._mi_get(mod.EP_DEVICE_LIST, {})
    print("    code=%s result=%s" % (r.get("code"), r.get("result")))
    devs = mod._extract_devices(r)
    print("    解析出 %d 台" % len(devs))
    for d in devs:
        print("    - %-14s batt=%-4s online=%-5s wgs84=%s,%s %s"
              % (d["deviceType"], d["battery"], d["online"], d["latitude"], d["longitude"], d["address"]))
    if not devs:
        print("!! 没解析出设备")
        return 3

    phone = next((d for d in devs if d["deviceType"] == "phone"), None)
    if phone:
        print("[2] GET 触发定位 syncMode=2")
        r = await mod._mi_get(mod.EP_DEVICE_DETAIL, {
            "targetUserId": phone["userId"], "targetFid": phone["deviceId"], "syncMode": 2})
        print("    code=%s isLocating=%s" % (r.get("code"), (r.get("data") or {}).get("isLocating")))

        print("[3] POST 停止响铃（commandType=7，无害验证 serviceToken 链路）")
        r = await mod._mi_post(mod.EP_COMMAND, {
            "targetUserId": phone["userId"],
            "targetFid": phone["deviceId"],
            "targetComponentId": phone["componentId"],
            "commandType": mod.CMD_STOP_SOUND,
            "fromDeviceName": "",
        })
        print("    code=%s desc=%s" % (r.get("code"), r.get("description") or r.get("message")))
        if r.get("code") not in (0, "0"):
            print("!! POST 失败，serviceToken 链路有问题")
            return 4

    print("\n全链路通过：网络层 / 解析层 / POST 鉴权都对。")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
