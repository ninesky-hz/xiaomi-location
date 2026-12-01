#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""对抓包 Chrome 当前页面截图，可选先执行一段 JS。

用法:
    python tools/mi_shot.py out.png
    python tools/mi_shot.py out.png --js "document.querySelector('.x').click()"
"""

import base64
import json
import os
import sys

from mi_capture import CDP, pick_target


def main():
    if len(sys.argv) < 2:
        print("usage: mi_shot.py <out.png> [--js EXPR]")
        return 2
    out = sys.argv[1]
    js = None
    if "--js" in sys.argv:
        js = sys.argv[sys.argv.index("--js") + 1]

    t = pick_target(9222)
    cdp = CDP(t["webSocketDebuggerUrl"])
    cdp.call("Page.enable")
    cdp.call("Runtime.enable")
    if js:
        r = cdp.call("Runtime.evaluate", {"expression": js, "returnByValue": True,
                                          "userGesture": True}, timeout=30)
        print("js:", json.dumps(r.get("result", {}).get("value"), ensure_ascii=False)[:500])
    png = cdp.call("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False})
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "wb") as f:
        f.write(base64.b64decode(png["data"]))
    print("saved:", os.path.abspath(out), os.path.getsize(out), "bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
