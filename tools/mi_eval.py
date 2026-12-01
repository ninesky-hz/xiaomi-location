#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""在已启动的抓包 Chrome 里执行一段 JS 并打印结果。

用法:
    python tools/mi_eval.py "location.href"
    python tools/mi_eval.py --file probe.js
    python tools/mi_eval.py --tab 1 "document.title"     # 指定第几个 page target

注意: 与 mi_capture.py 并行使用时互不影响（CDP 允许多客户端）。
"""

import json
import sys
import time

from mi_capture import CDP, pick_target


def targets():
    import urllib.request

    with urllib.request.urlopen("http://127.0.0.1:9222/json", timeout=3) as r:
        return [t for t in json.loads(r.read().decode()) if t.get("type") == "page"]


def get_cdp(tab=0):
    ts = targets()
    if not ts:
        raise SystemExit("没有 page target，先跑 capture.bat")
    t = ts[min(tab, len(ts) - 1)]
    return CDP(t["webSocketDebuggerUrl"]), t


def main():
    argv = sys.argv[1:]
    tab = 0
    if argv and argv[0] == "--tab":
        tab = int(argv[1])
        argv = argv[2:]
    if not argv:
        print("usage: mi_eval.py [--tab N] <js-expression> | --file f.js")
        return 2

    if argv[0] == "--file":
        with open(argv[1], encoding="utf-8") as f:
            expr = f.read()
    else:
        expr = argv[0]

    cdp, t = get_cdp(tab)
    cdp.call("Runtime.enable")
    res = cdp.call(
        "Runtime.evaluate",
        {
            "expression": expr,
            "returnByValue": True,
            "awaitPromise": True,
            "userGesture": True,
        },
        timeout=60,
    )
    if "exceptionDetails" in res:
        print("EXCEPTION:", json.dumps(res["exceptionDetails"], ensure_ascii=False)[:2000])
        return 1
    val = res.get("result", {}).get("value")
    if isinstance(val, (dict, list)):
        print(json.dumps(val, ensure_ascii=False, indent=2))
    else:
        print(val)
    return 0


if __name__ == "__main__":
    sys.exit(main())
