#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线验证 xiaomi_api_server 的解析层：把真实抓包 body 喂给 _extract_devices。

本机没有 fastapi/pydantic/playwright，用 stub 模块顶掉，只测纯函数。
用法: python tools/test_parse.py
"""
from __future__ import annotations

import glob
import importlib.util
import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "docker" / "xiaomi_api_server.py"
CAPTURE = ROOT / "data" / "capture"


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
        # 让 `class X(BaseModel)` 这类声明能通过
        return (object,)


class _Mod(types.ModuleType):
    def __getattr__(self, n):
        return _Stub()


def _install_stubs() -> None:
    for name in ("fastapi", "pydantic", "playwright", "playwright.async_api"):
        sys.modules[name] = _Mod(name)


def _load_module():
    _install_stubs()
    spec = importlib.util.spec_from_file_location("xapi", SERVER)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["xapi"] = mod
    spec.loader.exec_module(mod)
    return mod


def _latest_body(needle: str):
    best = None
    for f in sorted(glob.glob(str(CAPTURE / "raw-*.jsonl"))):
        for line in open(f, encoding="utf-8"):
            try:
                d = json.loads(line)
            except Exception:
                continue
            if needle in d.get("url", "") and d.get("body"):
                best = d
    return best


def main() -> int:
    mod = _load_module()
    print("[1] 坐标转换自检")
    # 杭州 GCJ02 → WGS84，偏移应在 300~800 米量级
    lng, lat = mod.gcj02_to_wgs84(119.942336, 30.272792)
    print("    GCJ02 119.942336,30.272792 -> WGS84 %.6f,%.6f" % (lng, lat))
    back_lng, back_lat = mod.wgs84_to_gcj02(lng, lat)
    err_m = (((back_lng - 119.942336) * 111320 * 0.86) ** 2 + ((back_lat - 30.272792) * 110540) ** 2) ** 0.5
    print("    往返误差 %.6f 米（应 < 0.01）" % err_m)
    assert err_m < 0.05, "坐标往返误差过大"

    print("[2] 用真实抓包 body 验证解析")
    rec = _latest_body("/find/v3/device/status/list")
    if not rec:
        print("    !! data/capture 里没有 device/status/list 的 body，先跑 tools/mi_capture.py")
        return 2
    payload = json.loads(rec["body"])
    devs = mod._extract_devices(payload)
    print("    解析出 %d 台设备" % len(devs))
    for d in devs:
        print("    - %-14s model=%-12s online=%-5s batt=%-4s chg=%-5s loc=%s,%s acc=%s %s"
              % (d["deviceType"], d["model"], d["online"], d["battery"], d["charging"],
                 ("%.6f" % d["latitude"]) if d["latitude"] else None,
                 ("%.6f" % d["longitude"]) if d["longitude"] else None,
                 ("%.1f" % d["accuracy"]) if d["accuracy"] else None,
                 d["address"]))
        print("      deviceId=%s... shortId=%s cid=%s coordType=%s cmds=%s ts=%s fresh=%s"
              % (d["deviceId"][:24], d["shortId"], d["componentId"], d["coordType"],
                 d["supportCmds"], d["ts"], d["is_fresh"]))

    # 断言只绑定「结构性质」，不绑定会变的数值（电量会掉、位置会飘）。
    phone = next((d for d in devs if d["deviceType"] == "phone"), None)
    if phone:
        assert isinstance(phone["battery"], int) and 0 <= phone["battery"] <= 100, \
            "电量应是 0-100 的整数，实际 %r" % (phone["battery"],)
        assert 6 in phone["supportCmds"], "响铃命令 6 应在 supportCmds"
        assert phone["address"], "应有地址"
        # 坐标落在杭州余杭一带（数据来源是固定账号，允许小幅漂移）
        assert 119.8 < phone["longitude"] < 120.1, "经度超出预期范围: %r" % phone["longitude"]
        assert 30.1 < phone["latitude"] < 30.5, "纬度超出预期范围: %r" % phone["latitude"]
        raw_lng = phone["rawLongitude"]
        raw_lat = phone["rawLatitude"]
        back = mod.wgs84_to_gcj02(phone["longitude"], phone["latitude"])
        dev_m = (((back[0] - raw_lng) * 111320 * 0.86) ** 2 + ((back[1] - raw_lat) * 110540) ** 2) ** 0.5
        print("       输出 WGS84 %s,%s ← 原始 GCJ02 %s,%s（往返偏差 %.4f 米）"
              % (phone["latitude"], phone["longitude"], raw_lat, raw_lng, dev_m))
        assert dev_m < 0.05, "坐标往返偏差过大: %.3f 米" % dev_m
        print("[3] 断言全部通过 ✓")
    else:
        print("[3] 抓包里没有 phone 设备，跳过断言")

    print("[4] 契约字段检查")
    need = {"deviceId", "deviceAliasName", "model", "name", "is_shared",
            "latitude", "longitude", "accuracy", "battery", "ts", "is_fresh"}
    if devs:
        missing = need - set(devs[0])
        print("    缺失字段:", missing or "无")
        assert not missing
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
