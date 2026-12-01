"""容器内一次性诊断登录：打印每一步是否生效，最后截图。

和 backend 走不同的填表方式（React 原生 setter），用于判断 fill 是否没生效。
日志会显示「点了登录之后页面变成了什么」，这是判断风控/密码错/没填进去的唯一办法。
"""
import asyncio
import os

from playwright.async_api import async_playwright

ACC = os.getenv("XIAOMI_USERNAME", "")
PWD = os.getenv("XIAOMI_PASSWORD", "")

# React 受控输入：直接改 .value 不触发 onChange，必须走原型链上的原生 setter，
# 再补发 input/change 事件，React 才会更新内部 state 并启用提交按钮。
SET_INPUT = """([sel, val]) => {
  const el = document.querySelector(sel);
  if (!el) return 'no-element';
  const desc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
  desc.set.call(el, val);
  el.dispatchEvent(new Event('input', {bubbles: true}));
  el.dispatchEvent(new Event('change', {bubbles: true}));
  return el.value.length;
}"""


async def main() -> None:
    async with async_playwright() as p:
        b = await p.chromium.launch(
            headless=False,
            args=["--no-sandbox", "--disable-dev-shm-usage",
                  "--disable-blink-features=AutomationControlled"],
        )
        ctx = await b.new_context(
            viewport={"width": 1400, "height": 900}, locale="zh-CN",
            user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/141.0.0.0 Safari/537.36"),
        )
        page = await ctx.new_page()
        await page.goto("https://i.mi.com/find/", wait_until="domcontentloaded", timeout=60000)
        for _ in range(15):
            await page.wait_for_timeout(2000)
            if "account.xiaomi.com" in page.url:
                break
        await page.wait_for_timeout(2500)
        print("URL:", page.url[:110], flush=True)

        for sel in ('input[name="account"]', 'input[type="password"]'):
            if await page.query_selector(sel) is None:
                print("缺少输入框:", sel, flush=True)
        print("账号框长度:", await page.evaluate(SET_INPUT, ['input[name="account"]', ACC]), flush=True)
        print("密码框长度:", await page.evaluate(SET_INPUT, ['input[type="password"]', PWD]), flush=True)

        # 勾协议：点 label 有时落在空白处不生效，改成直接点 input 并回读 :checked
        checked = False
        for sel in ("input.ant-checkbox-input", ".ant-checkbox", "label.ant-checkbox-wrapper"):
            try:
                checked = await page.evaluate(
                    "(s) => { const e = document.querySelector(s); if (!e) return false;"
                    " e.click(); const c = document.querySelector('input.ant-checkbox-input');"
                    " return !!(c && c.checked); }", sel)
                if checked:
                    print("协议已勾上:", sel, flush=True)
                    break
            except Exception as e:  # noqa: BLE001
                print("勾选异常", sel, e, flush=True)
        if not checked:
            print("!!! 协议没勾上，提交会被前端静默拦下", flush=True)

        state = await page.evaluate(
            "() => { const btn = document.querySelector('button[type=submit]');"
            " const a = document.querySelector('input[name=account]');"
            " const w = document.querySelector('input[type=password]');"
            " return {btnDisabled: btn ? btn.disabled : null,"
            " acc: a ? a.value.length : -1, pwd: w ? w.value.length : -1,"
            " checked: !!document.querySelector('input.ant-checkbox-input:checked')}; }"
        )
        print("提交前状态:", state, flush=True)

        await page.screenshot(path="/app/data/s_before.png", timeout=8000)
        try:
            await page.click("button[type=submit]", timeout=6000)
            print("已点登录", flush=True)
        except Exception as e:  # noqa: BLE001
            print("点登录失败:", e, flush=True)
            await page.screenshot(path="/app/data/s_after.png", timeout=8000)
            await b.close()
            return

        for i in range(12):
            await page.wait_for_timeout(2500)
            cur = page.url
            body = (await page.inner_text("body"))[:160].replace("\n", " | ")
            print(f"[{(i + 1) * 2.5:>4.1f}s] {cur[:90]} :: {body[:110]}", flush=True)
            if "i.mi.com" in cur and "account.xiaomi.com" not in cur:
                break

        await page.screenshot(path="/app/data/s_after.png", timeout=8000)
        print("最终 URL:", page.url[:110], flush=True)
        print("截图 /app/data/s_before.png /app/data/s_after.png", flush=True)
        await b.close()


asyncio.run(main())
