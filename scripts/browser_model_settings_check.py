"""Isolated real Chrome smoke test; requires an existing test_prompt_studio MySQL database."""
import json
import os
import secrets
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import uvicorn
from playwright.sync_api import sync_playwright, expect


class MockModel(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        assert self.headers['Authorization'] == 'Bearer browser-test-key'
        if isinstance(body.get('tool_choice'), dict):
            message = {'tool_calls': [{'id': 'probe', 'type': 'function', 'function': {
                'name': 'lingyuan_connection_check', 'arguments': '{}'}}]}
        else:
            message = {'content': 'Browser model response'}
        raw = json.dumps({'choices': [{'message': message}]}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(raw)


def main():
    assert os.environ.get('DB_NAME') == 'test_prompt_studio'
    assert os.environ.get('DB_PORT') == '33367'
    token = secrets.token_urlsafe(36)
    os.environ.update(LLM_MODEL_ADMIN_TOKEN=token, GROQ_API_KEY='', LLM_BACKUP_API_KEY='',
                      ASSISTANT_VECTOR_ENABLED='0', COMFY_URL='http://127.0.0.1:1',
                      APP_ORIGINS='http://127.0.0.1:18008')
    from backend.main import app
    mock = ThreadingHTTPServer(('127.0.0.1', 0), MockModel)
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=18008, log_level='warning'))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(.1)
        assert server.started and app.state.db_ready
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            ctx = browser.new_context(viewport={'width': 1440, 'height': 900})
            page = ctx.new_page()
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto('http://127.0.0.1:18008/', wait_until='networkidle')
            page.locator('#account-button').click()
            page.locator('#register-tab').click()
            page.locator('#username').fill('webmodel_' + uuid.uuid4().hex[:10])
            page.locator('#password').fill(secrets.token_urlsafe(20))
            page.locator('#auth-submit').click()
            expect(page.locator('#auth-dialog')).not_to_be_visible()
            page.locator('#assistant-fab').click()
            page.locator('#model-settings-open').click()
            expect(page.locator('#model-settings-form')).to_be_visible()
            page.locator('#model-admin-token').fill(token)
            page.locator('#model-name').fill('Browser model')
            page.locator('#model-url').fill(f'http://127.0.0.1:{mock.server_port}/v1')
            page.locator('#model-id').fill('browser-test')
            page.locator('#model-key').fill('browser-test-key')
            page.locator('#model-save').click()
            expect(page.locator('.model-entry')).to_have_count(1)
            expect(page.locator('#model-key')).to_have_value('')
            page.get_by_role('button', name='测试连接', exact=True).click()
            expect(page.locator('#model-settings-message')).to_contain_text('测试通过')
            page.locator('#model-settings-close').click()
            expect(page.locator('#model-admin-token')).to_have_value('')
            select = page.locator('#assistant-provider')
            expect(select.locator('option')).to_have_count(2)
            select.select_option(label='Browser model · browser-test')
            page.locator('#assistant-input').fill('hello')
            page.locator('#assistant-send').click()
            expect(page.locator('#assistant-messages')).to_contain_text('Browser model response')
            page.set_viewport_size({'width': 390, 'height': 844})
            page.locator('#model-settings-open').click()
            expect(page.locator('.model-entry')).to_have_count(1)
            assert page.locator('#model-settings-dialog').evaluate('(e) => e.scrollWidth <= e.clientWidth + 1')
            page.locator('#model-admin-token').fill(token)
            page.get_by_role('button', name='编辑', exact=True).click()
            expect(page.locator('#model-key')).to_have_value('')
            page.locator('#model-enabled').uncheck()
            page.locator('#model-save').click()
            expect(page.locator('.model-entry')).to_contain_text('已停用')
            page.once('dialog', lambda d: d.accept())
            page.get_by_role('button', name='删除', exact=True).click()
            expect(page.locator('.model-entry')).to_have_count(0)
            page.locator('#model-settings-close').click()
            expect(select.locator('option')).to_have_count(1)
            assert not errors, errors
            browser.close()
        print('Chrome desktop/mobile model management smoke passed')
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        mock.shutdown()
        mock.server_close()


if __name__ == '__main__':
    main()
