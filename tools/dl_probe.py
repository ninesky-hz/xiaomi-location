"""只观察不登录：抓小米登录页的真实 DOM 结构，用来写对自动化流程。

不填表、不提交，因此不会触发风控。
"""
import asyncio
import json

from playwright.async_api import async_playwright

JS = """() => {
  const pick = (el) => ({
    tag: el.tagName.toLowerCase(),
    type: el.type || null,
    name: el.name || null,
    id: el.id || null,
    placeholder: el.placeholder || null,
    cls: (el.className || '').toString().slice(0, 90),
    disabled: el.disabled === true,
    visible: !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length),
    text: (el.innerText || '').trim().slice(0, 30),
  });
  return {
    url: location.href,
    host: location.host,
    inputs: [...document.querySelectorAll('input')].map(pick),
    buttons: [...document.querySelectorAll('button')].map(pick),
    checks: [...document.querySelectorAll('[class*=check], [class*=agree], [class*=protocol]')]
      .slice(0, 12).map(pick),
    bodyHead: (document.body.innerText || '').replace(/\\n+/g, ' | ').slice(0, 400),
  };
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
        for i in range(15):
            await page.wait_for_timeout(2000)
            if "account.xiaomi.com" in page.url:
                break
        await page.wait_for_timeout(3000)

        info = await page.evaluate(JS)
        print(json.dumps(info, ensure_ascii=False, indent=1), flush=True)
        await page.screenshot(path="/app/data/login_page.png")
        print("截图 /app/data/login_page.png", flush=True)
        await b.close()


asyncio.run(main())
