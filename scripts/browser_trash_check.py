# 回收站浏览器验收：模拟用户操作，检查移入回收站、恢复与永久删除的交互。

import uuid
# Path 用对象拼接和解析路径，避免手写不同系统的路径分隔符。
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
from backend.db import DB, Job, User, now

# 从当前源码文件定位项目根目录，不依赖用户在哪个目录执行命令。
ROOT = Path(__file__).resolve().parents[1]
with sync_playwright() as p:
    browser = p.chromium.launch(channel='chrome', headless=True)
    page = browser.new_page(viewport={'width': 1440, 'height': 1000})
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.goto('http://127.0.0.1:8008/', wait_until='networkidle')
    page.locator('#account-button').click()
    page.locator('#register-tab').click()
    username = 'trash_' + uuid.uuid4().hex[:10]
    page.locator('#username').fill(username)
    page.locator('#password').fill(uuid.uuid4().hex)
    page.locator('#auth-submit').click()
    expect(page.locator('#auth-dialog')).not_to_be_visible()
    # Only create and delete this fresh test user's own synthetic failed record.
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        user = db.query(User).filter_by(username=username).one()
        job_id = str(uuid.uuid4())
        db.add(Job(id=job_id, user_id=user.id, prompt='回收站功能测试记录', width=1024, height=1024,
                   seed='1', steps=8, status='failed', message='界面测试，不提交生成',
                   client_id=str(uuid.uuid4()), completed_at=now()))
        # 提交当前事务，改动才真正持久保存；后续抛异常不会自动撤销这次已提交的数据。
        db.commit()
    page.locator('#nav-history').click()
    expect(page.locator('.history-card')).to_have_count(1)
    page.get_by_role('button', name='移入回收站', exact=True).click()
    expect(page.locator('.history-card')).to_have_count(0)
    page.locator('#nav-trash').click()
    expect(page.locator('.history-card')).to_have_count(1)
    page.reload(wait_until='networkidle')
    expect(page.locator('.history-card')).to_have_count(1)
    page.get_by_role('button', name='恢复', exact=True).click()
    expect(page.locator('.history-card')).to_have_count(0)
    page.locator('#nav-history').click()
    expect(page.locator('.history-card')).to_have_count(1)
    page.get_by_role('button', name='移入回收站', exact=True).click()
    expect(page.locator('.history-card')).to_have_count(0)
    page.locator('#nav-trash').click()
    expect(page.locator('.history-card')).to_have_count(1)
    page.get_by_role('button', name='永久删除', exact=True).click()
    expect(page.locator('#delete-dialog')).to_be_visible()
    page.locator('#cancel-delete').click()
    expect(page.locator('.history-card')).to_have_count(1)
    page.get_by_role('button', name='永久删除', exact=True).click()
    page.locator('#confirm-delete').click()
    expect(page.locator('#delete-dialog')).not_to_be_visible()
    expect(page.locator('.history-card')).to_have_count(0)
    page.reload(wait_until='networkidle')
    expect(page.locator('.history-card')).to_have_count(0)
    page.set_viewport_size({'width': 390, 'height': 844})
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert not errors, errors
    print('Recycle bin UI passed: move, reload, restore, cancel, permanent delete, mobile layout.')
    browser.close()
