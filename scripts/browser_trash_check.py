
import uuid
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
from backend.db import DB, Job, User, now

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
    with DB() as db:
        user = db.query(User).filter_by(username=username).one()
        job_id = str(uuid.uuid4())
        db.add(Job(id=job_id, user_id=user.id, prompt='回收站功能测试记录', width=1024, height=1024,
                   seed='1', steps=8, status='failed', message='界面测试，不提交生成',
                   client_id=str(uuid.uuid4()), completed_at=now()))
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
