# 浏览器验收：使用独立临时 Chrome 配置检查安装条件、手机宽度、离线重连和私人接口不缓存。
"""Local PWA smoke check. Does not submit generation jobs or access secrets."""
# 异步任务与等待工具：网络等待时可以让其他任务继续执行，不代表 CPU 代码自动并行。
import asyncio
import tempfile
# Path 用对象拼接和解析路径，避免手写不同系统的路径分隔符。
from pathlib import Path
from playwright.async_api import async_playwright

# 执行本文件描述的浏览器检查；检查失败会抛出断言或操作异常，不能当作成功。
async def main():
    async with async_playwright() as p:
        profile = tempfile.TemporaryDirectory(prefix='lingyuan-pwa-')
        context = await p.chromium.launch_persistent_context(profile.name, channel='chrome', headless=True,
            viewport={'width': 1280, 'height': 900})
        page = await context.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        await page.goto('http://127.0.0.1:8008/')
        await asyncio.wait_for(page.evaluate('navigator.serviceWorker.ready'), timeout=20)
        await page.reload()
        await page.click('#account-more')
        await page.click('#install-app-button')
        assert await page.locator('#install-app-dialog').is_visible()
        output = Path('.runtime/pwa-check')
        output.mkdir(parents=True, exist_ok=True)
        await page.screenshot(path=str(output / 'desktop.png'))
        cdp = await context.new_cdp_session(page)
        installability = await cdp.send('Page.getInstallabilityErrors')
        assert not installability['installabilityErrors'], installability
        await page.click('#close-install-app')
        await page.set_viewport_size({'width': 390, 'height': 844})
        assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        await page.click('#account-more')
        await page.click('#install-app-button')
        await page.screenshot(path=str(output / 'mobile.png'))
        await page.click('#close-install-app')
        await page.evaluate("fetch('/api/auth/me')")
        keys = await page.evaluate('''async () => {
          const keys = [];
          for (const name of await caches.keys()) {
            for (const req of await (await caches.open(name)).keys()) keys.push(new URL(req.url).pathname);
          }
          return keys;
        }''')
        assert keys and not any(key.startswith('/api/') for key in keys), keys
        await context.set_offline(True)
        await page.wait_for_function("() => !document.getElementById('pwa-offline-notice').hidden")
        await page.reload()
        assert '连接恢复后' in await page.locator('h1').inner_text()
        await context.set_offline(False)
        await page.goto('http://127.0.0.1:8008/')
        assert await page.locator('#account-more').is_visible()
        assert not errors, errors
        print('PASS: installability, install dialog, mobile width, private-cache exclusion, offline/reconnect, no JS errors')
        await context.close()
        profile.cleanup()

asyncio.run(main())
