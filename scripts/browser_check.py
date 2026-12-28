# 浏览器回归脚本：实际操作本地网页并检查页面状态；阅读时把每个 await 看作等待一次界面操作完成。
"""Exercise the actual local UI with a fresh account, and save screenshots."""
import json
# Path 用对象拼接和解析路径，避免手写不同系统的路径分隔符。
from pathlib import Path
# 安全随机数，适合密码盐和会话 token；不要用普通 random 生成登录凭证。
import secrets
import uuid
from playwright.sync_api import sync_playwright, expect

# 从当前源码文件定位项目根目录，不依赖用户在哪个目录执行命令。
ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / 'test-results'
OUTPUT.mkdir(exist_ok=True)

# 执行本文件描述的浏览器检查；检查失败会抛出断言或操作异常，不能当作成功。
def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(channel='chrome', headless=True)
        context = browser.new_context(viewport={'width': 1440, 'height': 1000}, device_scale_factor=1)
        page = context.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto('http://127.0.0.1:8008/', wait_until='networkidle')
        health = context.request.get('http://127.0.0.1:8008/api/health').json()
        assert health['database'] is True
        assert page.title() == '创作工作台 · 灵元造境 AI'
        assert page.locator('#prompt').is_visible()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.screenshot(path=OUTPUT / 'studio-desktop.png', full_page=True)
        page.locator('#account-button').click()
        assert page.locator('#auth-dialog').is_visible()
        page.screenshot(path=OUTPUT / 'studio-login.png', full_page=True)
        page.locator('#register-tab').click()
        username = 'ui_' + uuid.uuid4().hex[:10]
        password = secrets.token_urlsafe(20)
        page.locator('#username').fill(username)
        page.locator('#password').fill(password)
        page.locator('#auth-submit').click()
        expect(page.locator('#auth-dialog')).not_to_be_visible()
        assert page.locator('#user-name').inner_text() == username
        assert any(cookie['httpOnly'] for cookie in context.cookies() if cookie['name'] == 'studio_session')
        page.locator('#prompt').fill('一座被云海环绕的未来城市，柔和晨光，电影质感。')
        page.locator('input[name="ratio"][value="1152,768"]').check()
        assert '1152 × 768' in page.locator('#output-spec').inner_text()
        if not health['comfyui']:
            page.locator('#generate-button').click()
            expect(page.locator('#job-status-label')).to_have_text('未完成', timeout=25000)
            assert '服务' in page.locator('#job-message').inner_text()
            page.locator('#nav-history').click()
            page.locator('.history-card').first.wait_for()
            assert page.locator('.history-card').count() >= 1
            page.reload(wait_until='networkidle')
            page.locator('.history-card').first.wait_for()
            page.get_by_role('button', name='复用参数', exact=True).first.click()
            assert page.locator('#prompt').input_value().startswith('一座被云海')
        page.locator('#account-more').click()
        page.locator('#logout-button').click()
        expect(page.locator('#user-name')).to_have_text('访客')
        page.locator('#nav-history').click()
        assert page.locator('.history-card').count() == 0
        page.locator('#nav-create').click()
        page.set_viewport_size({'width': 390, 'height': 844})
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.screenshot(path=OUTPUT / 'studio-mobile.png', full_page=True)
        page.locator('#account-button').click()
        assert page.locator('#auth-dialog').is_visible()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.keyboard.press('Escape')
        # Simulate 200% text enlargement without changing viewport width.
        page.evaluate('document.documentElement.style.fontSize = "200%"')
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'Text enlargement overflow'
        assert not errors, errors
        print(json.dumps({'ui': 'passed', 'health': health, 'console_errors': errors,
                          'screenshots': ['studio-desktop.png', 'studio-login.png', 'studio-mobile.png']}, ensure_ascii=False))
        browser.close()

# 仅直接运行脚本时启动；被其他模块 import 时不会自动执行入口。
if __name__ == '__main__':
    main()
