"""在容器里跑一次真实登录并截图，用来判断 CAPTCHA 是真弹窗还是关键词误报。

用法（宿主）:
    scp tools/container_login_debug.py root@nas:/app/
    docker exec xiaomi-bridge python /app/container_login_debug.py
"""
import asyncio
import os

from playwright.async_api import async_playwright

ACC = os.getenv("XIAOMI_USERNAME", "")
PWD = os.getenv("XIAOMI_PASSWORD", "")


async def main() -> None:
    async with async_playwright() as p:
        b = await p.chromium.launch(
            headless=False,
            args=["--no-sandbox", "--disable-dev-shm-usage",
                  "--disable-blink-features=AutomationControlled"],
        )
        ctx = await b.new_context(
            viewport={"width": 1400, "height": 900},
            locale="zh-CN",
            user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/141.0.0.0 Safari/537.36"),
        )
        page = await ctx.new_page()
        await page.goto("https://i.mi.com/find/", wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(5000)
        print("URL1:", page.url[:130], flush=True)

        acc = page.locator('input[name="account"]')
        if await acc.count():
            await acc.first.fill(ACC)
            print("填了账号", flush=True)
            btn = page.locator('button[type="submit"]').first
            await btn.click()
            await page.wait_for_timeout(2500)
            pw = page.locator('input[type="password"]')
            if await pw.count():
                await pw.first.fill(PWD)
                print("填了密码", flush=True)
                await page.locator('button[type="submit"]').first.click()
            else:
                print("没等到密码框", flush=True)
            await page.wait_for_timeout(7000)

        print("URL2:", page.url[:130], flush=True)
        html = await page.content()
        print("页面里出现 captcha 字样:", "captcha" in html.lower(), flush=True)

        for sel in ["[class*=captcha]", "[id*=captcha]", ".miverify",
                    "[class*=verify]", "iframe[src*=captcha]", "#miverify_ok_btn"]:
            try:
                loc = page.locator(sel)
                n = await loc.count()
                vis = sum(1 for i in range(n) if await loc.nth(i).is_visible())
                print(f"  {sel:26s} count={n} visible={vis}", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"  {sel:26s} err={e}", flush=True)

        body = (await page.inner_text("body"))[:300].replace("\n", " ")
        print("页面文字:", body, flush=True)

        await page.screenshot(path="/app/data/login_debug.png", full_page=False)
        print("截图已存 /app/data/login_debug.png", flush=True)
        await b.close()


asyncio.run(main())
