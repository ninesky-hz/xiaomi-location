#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""在抓包 Chrome 里自动完成小米账号登录（密码从 .tmp-login.json 读，不进命令行）。

用法:
    python tools/mi_login.py              # 用 .tmp-login.json 里的第一组凭据
    python tools/mi_login.py --shot out.png
"""

import json
import os
import sys
import time

from mi_capture import CDP, pick_target

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CRED = os.path.join(ROOT, ".tmp-login.json")

FILL_JS = r"""
(function(){
  const acc = %s, pwd = %s;
  function setVal(el, v){
    if(!el) return false;
    const d = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value');
    d.set.call(el, v);
    el.dispatchEvent(new Event('input', {bubbles:true}));
    el.dispatchEvent(new Event('change', {bubbles:true}));
    el.dispatchEvent(new Event('blur',{bubbles:true}));
    return true;
  }
  const a = document.querySelector('input[name="account"], input[type="text"]:not([id*="rc_"])');
  const p = document.querySelector('input[name="password"], input[type="password"]');
  const okA = setVal(a, acc), okP = setVal(p, pwd);
  const btn = [...document.querySelectorAll('button[type="submit"]')]
      .find(b => b.offsetParent !== null && /登录|登 录|Sign in/i.test(b.innerText));
  let clicked = false;
  if (btn) { btn.click(); clicked = true; }
  return JSON.stringify({account: !!a, password: !!p, filled: okA && okP, clicked,
                         btnText: btn ? btn.innerText.trim() : null});
})()
"""


def main():
    shot = None
    if "--shot" in sys.argv:
        shot = sys.argv[sys.argv.index("--shot") + 1]

    with open(CRED, encoding="utf-8") as f:
        cred = json.load(f)
    account = cred["account"]
    passwords = cred.get("passwords") or [cred["password"]]

    t = pick_target(9222)
    cdp = CDP(t["webSocketDebuggerUrl"])
    cdp.call("Runtime.enable")
    cdp.call("Page.enable")

    for idx, pwd in enumerate(passwords):
        print("[*] 尝试第 %d 组凭据 (account=%s, pwd_len=%d)" % (idx + 1, account, len(pwd)))
        expr = FILL_JS % (json.dumps(account), json.dumps(pwd))
        r = cdp.call("Runtime.evaluate", {"expression": expr, "returnByValue": True,
                                          "userGesture": True}, timeout=30)
        print("    填表:", r.get("result", {}).get("value"))

        # 等页面反应
        for _ in range(12):
            time.sleep(1)
            cur = cdp.call("Runtime.evaluate",
                           {"expression": "location.href", "returnByValue": True}, timeout=15)
            url = cur.get("result", {}).get("value") or ""
            if "i.mi.com" in url and "sts" not in url and "find" in url:
                print("[+] 已跳转到:", url[:120])
                return 0
            if "sts" in url:
                print("[+] 已到 sts:", url[:120])
                return 0

        # 看有没有错误提示 / 验证码
        st = cdp.call("Runtime.evaluate", {"expression": r"""
        JSON.stringify({
          url: location.href,
          err: [...document.querySelectorAll('[class*="err"],[class*="error"],[class*="tip"]')]
                .map(e=>e.innerText.trim()).filter(Boolean).slice(0,3),
          captcha: !!document.querySelector('[class*="captcha"],[class*="slider"],[class*="verify"],iframe[src*="captcha"]'),
          body: document.body.innerText.replace(/\s+/g,' ').slice(0,300)
        })""", "returnByValue": True}, timeout=15)
        info = json.loads(st.get("result", {}).get("value") or "{}")
        print("    状态:", json.dumps(info, ensure_ascii=False)[:400])

        if shot:
            png = cdp.call("Page.captureScreenshot", {"format": "png"}, timeout=20)
            import base64 as b64
            path = shot.replace(".png", "-%d.png" % idx)
            with open(path, "wb") as fh:
                fh.write(b64.b64decode(png["data"]))
            print("    截图:", path)

        if info.get("captcha"):
            print("[!] 出现验证码，需要人工处理")
            return 3
        if info.get("err"):
            print("[!] 报错，可能密码不对，换下一组")
            continue

    print("[x] 所有凭据都试过了")
    return 1


if __name__ == "__main__":
    sys.exit(main())
