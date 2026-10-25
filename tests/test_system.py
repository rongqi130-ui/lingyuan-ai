# 系统集成测试：TestClient 驱动真实接口，数据写入独立 test_prompt_studio 测试库。
# 测试中的模拟 ComfyUI 只验证程序流程，不证明真实 GPU、模型和节点已经可用。
"""MySQL integration tests. All records go to the separate test_prompt_studio database."""
# 异步任务与等待工具：网络等待时可以让其他任务继续执行，不代表 CPU 代码自动并行。
import asyncio
import base64
import json
# 读取环境变量及系统信息；环境配置属于后端，不写进网页。
import os
import time
import uuid
# Path 用对象拼接和解析路径，避免手写不同系统的路径分隔符。
from pathlib import Path
# 测试框架：fixture 准备公共环境，assert 检查实际结果是否符合预期。
import pytest
# HTTP 客户端，用来请求 Groq、ComfyUI 或状态接口；异步路由里优先使用 AsyncClient。
import httpx
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

# 必须在导入 backend.db 之前设置测试库，因为数据库引擎在模块导入时就读取配置。
os.environ['DB_NAME'] = 'test_prompt_studio'
from backend import main, generator
from backend.db import DB, Job, User, serialize

ORIGIN = {'origin': 'http://127.0.0.1:8008'}
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aEn8AAAAASUVORK5CYII=')
RealClient = httpx.AsyncClient

# 模块级测试客户端；启动应用生命周期并确认连接的是测试库，不能把 DB_NAME 改为正式库。
@pytest.fixture(scope='module')
def client():
    assert main.engine.url.database == 'test_prompt_studio'
    with TestClient(main.app, base_url='http://127.0.0.1:8008', headers=ORIGIN) as client:
        assert main.app.state.db_ready
        yield client

def register(client):
    client.cookies.clear()  # Each registration represents a separate browser/user.
    main.attempts.clear()
    credentials = {'username': 'test_' + uuid.uuid4().hex[:12], 'password': 'Reliable-Pass-123!'}
    response = client.post('/api/auth/register', json=credentials)
    assert response.status_code == 201, response.text
    return credentials

def body(**values):
    return {'request_id': str(uuid.uuid4()), 'prompt': 'A quiet forest, cinematic light', 'width': 1024, 'height': 1024, 'steps': 8, **values}

def wait_terminal(client, job_id):
    for _ in range(80):
        result = client.get('/api/jobs/' + job_id).json()
        if result['status'] in generator.TERMINAL:
            return result
        time.sleep(.1)
    pytest.fail('Task did not finish')

@pytest.fixture
def comfy(monkeypatch, tmp_path):
    submitted = []
    prompt_id = 'test-prompt-' + uuid.uuid4().hex
    class Socket:
        def __init__(self):
            self.events = [b'preview-frame', json.dumps({'type': 'execution_start', 'data': {'prompt_id': prompt_id}}),
                json.dumps({'type': 'progress', 'data': {'prompt_id': prompt_id, 'value': 4, 'max': 8}})]
        async def recv(self):
            if self.events:
                return self.events.pop(0)
            await asyncio.sleep(.1)
            raise asyncio.TimeoutError
        async def close(self):
            pass
    async def connect(*args, **kwargs):
        return Socket()
    def handler(request):
        if request.url.path == '/prompt':
            submitted.append(json.loads(request.content))
            return httpx.Response(200, json={'prompt_id': prompt_id, 'node_errors': {}})
        if request.url.path.startswith('/history/'):
            return httpx.Response(200, json={prompt_id: {'status': {'completed': True, 'status_str': 'success'},
                'outputs': {'9': {'images': [{'filename': 'image.png', 'subfolder': '', 'type': 'output'}]}}}})
        if request.url.path == '/view':
            return httpx.Response(200, content=PNG, headers={'content-type': 'image/png'})
        return httpx.Response(404)
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(generator.httpx, 'AsyncClient', lambda **kwargs: RealClient(transport=httpx.MockTransport(handler)))
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(generator, 'connect', connect)
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(generator, 'STORAGE', tmp_path)
    return submitted

# 验证：注册登录、跨站来源拦截、退出会话与密码哈希。使用 assert 检查实际结果是否符合这个目标。
def test_auth_csrf_logout_and_hash(client):
    creds = register(client)
    cookie = client.cookies.get(main.COOKIE)
    assert client.get('/api/auth/me').json()['username'] == creds['username']
    assert client.post('/api/auth/register', json=creds).status_code == 409
    assert client.post('/api/auth/logout', json={}, headers={'origin': 'https://untrusted.example'}).status_code == 403
    assert client.post('/api/auth/logout', content='{}', headers={'content-type': 'text/plain'}).status_code == 415
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        user = db.query(User).filter_by(username=creds['username']).one()
        assert user.password_hash != creds['password']
        assert main.verify_password(creds['password'], user.password_hash)
    assert client.post('/api/auth/logout', json={}).status_code == 200
    client.cookies.set(main.COOKIE, cookie)
    assert client.get('/api/auth/me').status_code == 401
    client.cookies.clear()
    assert client.post('/api/auth/login', json={**creds, 'password': 'incorrect-password'}).status_code == 401
    assert client.post('/api/auth/login', json=creds).status_code == 200

# 验证：生成下载与不同用户之间的作品隔离。使用 assert 检查实际结果是否符合这个目标。
def test_generation_download_and_owner_isolation(client, comfy):
    register(client)
    request = body(seed=12345, width=768, height=1152)
    response = client.post('/api/jobs', json=request)
    assert response.status_code == 202, response.text
    job_id = response.json()['id']
    result = wait_terminal(client, job_id)
    assert result['status'] == 'completed', result
    assert result['progress'] == 100
    assert result['prompt_id']
    payload = comfy[0]
    assert payload['client_id']
    assert payload['prompt']['57:27']['inputs']['text'] == request['prompt']
    assert payload['prompt']['57:3']['inputs']['seed'] == 12345
    assert payload['prompt']['57:13']['inputs']['width'] == 768
    assert payload['prompt']['57:13']['inputs']['height'] == 1152
    assert client.post('/api/jobs', json=request).json()['id'] == job_id
    assert len(comfy) == 1  # Idempotent retries do not queue twice.
    image_url = result['images'][0]['url']
    download = client.get(image_url + '?download=true')
    assert download.content == PNG
    assert 'attachment' in download.headers['content-disposition']
    assert download.headers['cache-control'] == 'no-store'
    ws_headers = {**ORIGIN, 'cookie': main.COOKIE + '=' + client.cookies.get(main.COOKIE)}
    with client.websocket_connect(f'/api/jobs/{job_id}/ws', headers=ws_headers) as ws:
        assert ws.receive_json()['status'] == 'completed'
    original_cookie = client.cookies.get(main.COOKIE)
    register(client)
    assert client.get('/api/jobs/' + job_id).status_code == 404
    assert client.get(image_url).status_code == 404
    assert client.get('/api/jobs').json()['total'] == 0
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f'/api/jobs/{job_id}/ws', headers={**ORIGIN, 'cookie': main.COOKIE + '=' + client.cookies.get(main.COOKIE)}):
            pass
    client.cookies.clear()
    client.cookies.set(main.COOKIE, original_cookie)
    assert client.get('/api/jobs/' + job_id).status_code == 200

# 验证：输入校验和同一账号的活跃任务上限。使用 assert 检查实际结果是否符合这个目标。
def test_validation_and_pending_limit(client, monkeypatch):
    register(client)
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(generator, 'start_job', lambda job_id: None)
    for invalid in [body(prompt='   '), body(width=1000), body(seed=-1), body(steps=31)]:
        assert client.post('/api/jobs', json=invalid).status_code == 422
    ids = []
    for _ in range(2):
        response = client.post('/api/jobs', json=body())
        assert response.status_code == 202
        ids.append(response.json()['id'])
    assert client.post('/api/jobs', json=body()).status_code == 429
    for job_id in ids:
        generator.update(job_id, status='failed', message='Test completed')

# 验证：WebSocket 不可用时仍能通过历史接口完成任务。使用 assert 检查实际结果是否符合这个目标。
def test_websocket_unavailable_falls_back_to_history(client, comfy, monkeypatch):
    register(client)
    async def unavailable(*args, **kwargs):
        raise OSError('test disconnect')
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(generator, 'connect', unavailable)
    response = client.post('/api/jobs', json=body())
    result = wait_terminal(client, response.json()['id'])
    assert result['status'] == 'completed'

# 验证：ComfyUI 拒绝工作流后正确保存失败状态。使用 assert 检查实际结果是否符合这个目标。
def test_comfy_rejection_is_saved_as_failed(client, comfy, monkeypatch):
    register(client)
    def reject(request):
        return httpx.Response(400, json={'error': 'missing model'})
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(generator.httpx, 'AsyncClient', lambda **kwargs: RealClient(transport=httpx.MockTransport(reject)))
    response = client.post('/api/jobs', json=body())
    result = wait_terminal(client, response.json()['id'])
    assert result['status'] == 'failed'
    assert '工作流' in result['message']
    assert result['images'] == []

# 验证：未登录请求和 WebSocket 来源校验。使用 assert 检查实际结果是否符合这个目标。
def test_unauthenticated_and_websocket_origin(client):
    client.cookies.clear()
    assert client.get('/api/jobs').status_code == 401
    assert client.post('/api/jobs', json=body()).status_code == 401
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect('/api/jobs/unknown/ws', headers={'origin': 'https://untrusted.example'}):
            pass


# 验证：回收站恢复、永久删除和用户归属。使用 assert 检查实际结果是否符合这个目标。
def test_recycle_restore_permanent_delete_and_ownership(client, comfy):
    register(client)
    owner_cookie = client.cookies.get(main.COOKIE)
    result = wait_terminal(client, client.post('/api/jobs', json=body()).json()['id'])
    job_id = result['id']
    url = '/api/jobs/' + job_id
    image_url = result['images'][0]['url']
    image_path = generator.STORAGE / job_id / result['images'][0]['name']
    assert image_path.exists()
    assert client.request('DELETE', url + '?permanent=true', json={}).status_code == 409
    assert client.request('DELETE', url, json={}).status_code == 200
    assert client.get('/api/jobs').json()['total'] == 0
    trash = client.get('/api/jobs?trash=true').json()
    assert trash['total'] == 1
    assert trash['items'][0]['deleted_at']
    assert client.get(image_url).content == PNG
    assert image_path.exists()
    assert client.request('DELETE', url, json={}).status_code == 200
    register(client)
    assert client.get('/api/jobs?trash=true').json()['total'] == 0
    assert client.request('DELETE', url, json={}).status_code == 404
    assert client.request('DELETE', url + '?permanent=true', json={}).status_code == 404
    assert client.post(url + '/restore', json={}).status_code == 404
    assert image_path.exists()
    client.cookies.clear()
    client.cookies.set(main.COOKIE, owner_cookie)
    assert client.post(url + '/restore', json={}).status_code == 200
    assert client.get('/api/jobs').json()['total'] == 1
    assert client.get('/api/jobs?trash=true').json()['total'] == 0
    assert client.get(image_url).content == PNG
    assert client.request('DELETE', url, json={}).status_code == 200
    assert client.request('DELETE', url + '?permanent=true', json={}).status_code == 200
    assert not image_path.exists()
    assert client.get(url).status_code == 404
    assert client.get(image_url).status_code == 404
    assert client.get('/api/jobs?trash=true&page=5').json() == {'items': [], 'total': 0, 'page': 1}


# 验证：禁止删除进行中任务以及删除接口要求登录。使用 assert 检查实际结果是否符合这个目标。
def test_recycle_rejects_running_and_requires_auth(client, monkeypatch):
    register(client)
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(generator, 'start_job', lambda job_id: None)
    job_id = client.post('/api/jobs', json=body()).json()['id']
    url = '/api/jobs/' + job_id
    assert client.request('DELETE', url, json={}).status_code == 409
    assert client.request('DELETE', url + '?permanent=true', json={}).status_code == 409
    assert client.post(url + '/restore', json={}).status_code == 409
    assert client.request('DELETE', url, json={}, headers={'origin': 'https://untrusted.example'}).status_code == 403
    generator.update(job_id, status='failed', message='Test completed')
    client.cookies.clear()
    assert client.request('DELETE', url, json={}).status_code == 401
    assert client.post(url + '/restore', json={}).status_code == 401


# 验证：临时分享来源识别和 HTTPS Cookie。使用 assert 检查实际结果是否符合这个目标。
def test_temporary_public_origin_and_secure_cookie(client, monkeypatch, tmp_path):
    credentials = register(client)
    origin = 'https://studio-test-link.trycloudflare.com'
    origin_file = tmp_path / 'share-origin.txt'
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(main, 'PUBLIC_ORIGIN_FILE', origin_file)
    assert client.post('/api/auth/login', json=credentials, headers={'origin': origin}).status_code == 403
    origin_file.write_text(origin, encoding='utf-8')
    response = client.post('https://127.0.0.1:8008/api/auth/login', json=credentials, headers={'origin': origin})
    assert response.status_code == 200
    assert 'Secure' in response.headers['set-cookie']
    assert 'HttpOnly' in response.headers['set-cookie']
    assert client.post('/api/auth/login', json=credentials, headers={'origin': 'https://other-link.trycloudflare.com'}).status_code == 403
    response = client.post('/api/auth/login', json=credentials)
    assert response.status_code == 200
    assert 'Secure' not in response.headers['set-cookie']
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        user = db.query(User).filter_by(username=credentials['username']).one()
        job = Job(id=str(uuid.uuid4()), user_id=user.id, prompt='WebSocket origin test', width=1024,
                  height=1024, seed='1', steps=8, status='failed', message='test', client_id=str(uuid.uuid4()))
        db.add(job)
        # 提交当前事务，改动才真正持久保存；后续抛异常不会自动撤销这次已提交的数据。
        db.commit()
        job_id = job.id
    with client.websocket_connect('/api/jobs/' + job_id + '/ws',
        headers={'origin': origin, 'cookie': main.COOKIE + '=' + client.cookies.get(main.COOKIE)}) as ws:
        assert ws.receive_json()['id'] == job_id
    origin_file.unlink()
    assert client.post('/api/auth/login', json=credentials, headers={'origin': origin}).status_code == 403
    origin_file.write_text('https://untrusted.example', encoding='utf-8')
    assert 'https://untrusted.example' not in main.allowed_origins()


def video_body(**values):
    import io
    from PIL import Image
    buffer = io.BytesIO()
    Image.new('RGB', (32, 32), '#778899').save(buffer, format='PNG')
    return body(**({'mode': 'image_to_video', 'width': 832, 'height': 480, 'steps': 35,
                   'input_image': base64.b64encode(buffer.getvalue()).decode()} | values))


# 验证：首帧上传、视频工作流提交、结果持久化。使用 assert 检查实际结果是否符合这个目标。
def test_video_pipeline(client, comfy, monkeypatch):
    register(client)
    owner_cookie = client.cookies.get(main.COOKIE)
    submitted = []
    mp4 = b'\x00\x00\x00\x18ftypmp42' + b'\x00' * 100
    def handle(request):
        if request.url.path == '/upload/image':
            assert b'filename=' in request.content and b'image/png' in request.content
            return httpx.Response(200, json={'name': 'test-upload.png', 'subfolder': '', 'type': 'input'})
        if request.url.path == '/prompt':
            submitted.append(json.loads(request.content))
            return httpx.Response(200, json={'prompt_id': 'video-test', 'node_errors': {}})
        if request.url.path == '/history/video-test':
            return httpx.Response(200, json={'video-test': {'status': {'completed': True}, 'outputs': {
                '56': {'images': [{'filename': 'clip.mp4', 'type': 'output', 'subfolder': ''}]}}}})
        if request.url.path == '/view':
            return httpx.Response(200, content=mp4)
        return httpx.Response(404)
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(generator.httpx, 'AsyncClient', lambda **kwargs: RealClient(transport=httpx.MockTransport(handle)))
    request = video_body(quality='standard', duration_seconds=5)
    response = client.post('/api/jobs', json=request)
    assert response.status_code == 202, response.text
    result = wait_terminal(client, response.json()['id'])
    assert result['status'] == 'completed', result
    assert result['mode'] == 'image_to_video'
    assert result['frames'] == 81 and result['steps'] == 35
    workflow = submitted[0]['prompt']
    assert workflow['52']['inputs']['image'] == 'test-upload.png'
    assert workflow['50']['inputs']['length'] == 81
    assert workflow['55']['inputs']['fps'] == 16
    assert workflow['3']['inputs']['steps'] == 35
    assert workflow['56']['inputs']['format'] == 'mp4'
    assert workflow['6']['inputs']['text'] == request['prompt']
    url = result['images'][0]['url']
    assert result['images'][0]['kind'] == 'video'
    assert client.get(url).headers['content-type'] == 'video/mp4'
    assert client.get(url + '?download=true').content == mp4
    part = client.get(url, headers={'Range': 'bytes=0-15'})
    assert part.status_code == 206 and part.content == mp4[:16]
    assert client.get(result['input_url']).status_code == 200
    register(client)
    assert client.get(url).status_code == 404
    assert client.get(result['input_url']).status_code == 404
    client.cookies.clear()
    client.cookies.set(main.COOKIE, owner_cookie)
    endpoint = '/api/jobs/' + result['id']
    assert client.request('DELETE', endpoint, json={}).status_code == 200
    assert client.post(endpoint + '/restore', json={}).status_code == 200
    assert client.request('DELETE', endpoint, json={}).status_code == 200
    assert client.request('DELETE', endpoint + '?permanent=true', json={}).status_code == 200
    assert not (generator.STORAGE / result['id']).exists()


# 验证：视频参数约束和友好选项到后端参数的映射。使用 assert 检查实际结果是否符合这个目标。
def test_video_validation_and_friendly_presets(client, monkeypatch):
    register(client)
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(generator, 'start_job', lambda job_id: None)
    for invalid in [video_body(input_image=None), video_body(input_image='notbase64'), video_body(duration_seconds=4),
                    video_body(input_image=base64.b64encode(b'<svg></svg>').decode())]:
        assert client.post('/api/jobs', json=invalid).status_code == 422
    for mode, quality, expected in [('text_to_image', 'detailed', 12), ('image_to_video', 'fast', 20)]:
        request = body(quality=quality) if mode == 'text_to_image' else video_body(quality=quality)
        response = client.post('/api/jobs', json=request)
        assert response.status_code == 202, response.text
        assert response.json()['steps'] == expected
        generator.update(response.json()['id'], status='failed', message='Test complete')


# 验证：普通登录与七天保持登录的过期规则。使用 assert 检查实际结果是否符合这个目标。
def test_remember_login_expiry(client):
    from datetime import timedelta
    from backend.db import Session, now
    creds = register(client)
    response = client.post('/api/auth/login', json=creds)
    assert 'Max-Age' not in response.headers['set-cookie']
    assert response.json()['remember_me'] is False
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        session = db.get(Session, main.token_hash(client.cookies.get(main.COOKIE)))
        assert 43190 < (session.expires_at - now()).total_seconds() <= 43201
    response = client.post('/api/auth/login', json={**creds, 'remember_me': True})
    assert 'Max-Age=604800' in response.headers['set-cookie']
    assert response.json()['remember_me'] is True
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        session = db.get(Session, main.token_hash(client.cookies.get(main.COOKIE)))
        assert 604790 < (session.expires_at - now()).total_seconds() <= 604801
        session.expires_at = now() - timedelta(seconds=1)
        # 提交当前事务，改动才真正持久保存；后续抛异常不会自动撤销这次已提交的数据。
        db.commit()
    assert client.get('/api/auth/me').status_code == 401


# 验证：修改密码会撤销所有设备会话。使用 assert 检查实际结果是否符合这个目标。
def test_password_change_revokes_all_sessions(client):
    creds = register(client)
    first_cookie = client.cookies.get(main.COOKIE)
    client.cookies.clear()
    assert client.post('/api/auth/login', json=creds).status_code == 200
    second_cookie = client.cookies.get(main.COOKIE)
    change = {'current_password': creds['password'], 'new_password': 'New-Secure-Pass-456!', 'confirm_password': 'New-Secure-Pass-456!'}
    assert client.post('/api/auth/password', json={**change, 'current_password': 'Wrong-Pass-123'}).status_code == 400
    assert client.post('/api/auth/password', json={**change, 'confirm_password': 'Mismatch-123'}).status_code == 422
    assert client.post('/api/auth/password', json=change, headers={'origin': 'https://untrusted.example'}).status_code == 403
    assert client.post('/api/auth/password', json=change).status_code == 200
    for cookie in (first_cookie, second_cookie):
        client.cookies.clear()
        client.cookies.set(main.COOKIE, cookie)
        assert client.get('/api/auth/me').status_code == 401
    client.cookies.clear()
    assert client.post('/api/auth/password', json=change).status_code == 401
    assert client.post('/api/auth/login', json=creds).status_code == 401
    assert client.post('/api/auth/login', json={**creds, 'password': change['new_password']}).status_code == 200


# 验证：尚未提交的任务取消及操作权限。使用 assert 检查实际结果是否符合这个目标。
def test_cancel_unsubmitted_and_ownership(client, monkeypatch):
    register(client)
    owner = client.cookies.get(main.COOKIE)
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(generator, 'start_job', lambda job_id: None)
    job_id = client.post('/api/jobs', json=body()).json()['id']
    url = '/api/jobs/' + job_id
    register(client)
    assert client.post(url + '/cancel', json={}).status_code == 404
    client.cookies.clear()
    client.cookies.set(main.COOKIE, owner)
    assert client.post(url + '/cancel', json={}).json()['status'] == 'cancelling'
    assert asyncio.run(generator.handle_cancellation(None, job_id))
    assert client.get(url).json()['status'] == 'cancelled'
    assert client.post(url + '/cancel', json={}).json()['status'] == 'cancelled'
    assert client.request('DELETE', url, json={}).status_code == 200


# 验证：定向取消后等待队列确认，不能误用全局中断。使用 assert 检查实际结果是否符合这个目标。
@pytest.mark.parametrize('queue_kind', ['queue_running', 'queue_pending'])
def test_cancel_targeted_waits_for_confirmation(client, monkeypatch, queue_kind):
    register(client)
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(generator, 'start_job', lambda job_id: None)
    job_id = client.post('/api/jobs', json=body()).json()['id']
    generator.update(job_id, prompt_id='target-prompt', status='running')
    assert client.post('/api/jobs/' + job_id + '/cancel', json={}).status_code == 200
    calls = []
    active = True
    def handler(request):
        calls.append(request.url.path)
        if request.url.path == '/api/jobs/target-prompt/cancel':
            return httpx.Response(200, json={'cancelled': True})
        if request.url.path == '/queue':
            queue = {'queue_running': [[9, 'unrelated-prompt']], 'queue_pending': []}
            if active:
                queue[queue_kind].append([1, 'target-prompt'])
            return httpx.Response(200, json=queue)
        if request.url.path == '/history/target-prompt':
            return httpx.Response(200, json={})
        return httpx.Response(500)
    async def check():
        async with RealClient(transport=httpx.MockTransport(handler)) as remote:
            return await generator.handle_cancellation(remote, job_id, 'target-prompt')
    assert not asyncio.run(check())
    assert client.get('/api/jobs/' + job_id).json()['status'] == 'cancelling'
    active = False
    assert asyncio.run(check())
    assert client.get('/api/jobs/' + job_id).json()['status'] == 'cancelled'
    assert '/interrupt' not in calls


# 验证：取消服务失败时不能谎报取消成功。使用 assert 检查实际结果是否符合这个目标。
def test_cancel_service_failure_is_not_success(client, monkeypatch):
    register(client)
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(generator, 'start_job', lambda job_id: None)
    job_id = client.post('/api/jobs', json=body()).json()['id']
    generator.update(job_id, prompt_id='target', status='running')
    client.post('/api/jobs/' + job_id + '/cancel', json={})
    async def check():
        async with RealClient(transport=httpx.MockTransport(lambda request: httpx.Response(503))) as remote:
            return await generator.handle_cancellation(remote, job_id, 'target')
    assert not asyncio.run(check())
    assert client.get('/api/jobs/' + job_id).json()['status'] == 'cancelling'
    generator.update(job_id, status='failed', message='Test cleanup')


# 验证：登录流水的用户隔离、分页和当前会话标识。使用 assert 检查实际结果是否符合这个目标。
def test_login_history_isolation_and_pagination(client):
    credentials = register(client)
    initial = client.get('/api/auth/login-history').json()
    assert initial['total'] == 1
    assert initial['items'][0]['event'] == 'register'
    assert initial['items'][0]['current'] is True
    assert 'session_hash' not in initial['items'][0]
    assert 'user_id' not in initial['items'][0]
    ua = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130.0.0.0 Safari/537.36 Edg/130.0.0.0'
    assert client.post('/api/auth/login', json={**credentials, 'remember_me': True},
                       headers={'user-agent': ua, 'x-forwarded-for': '8.8.8.8', 'cf-connecting-ip': '8.8.8.8'}).status_code == 200
    latest = client.get('/api/auth/login-history').json()
    row = latest['items'][0]
    assert row['browser'].startswith('Edge')
    assert 'Windows' in row['device']
    assert row['remember_me'] and row['current']
    assert not latest['items'][1]['current']
    assert row['ip_address'] != '8.8.8.8'  # App does not trust arbitrary forwarded headers.
    assert row['created_at'].endswith('Z')
    assert client.post('/api/auth/login', json={**credentials, 'password': 'Wrong-Pass-123'}).status_code == 401
    assert client.get('/api/auth/login-history').json()['total'] == 2
    for _ in range(10):
        main.attempts.clear()
        assert client.post('/api/auth/login', json=credentials).status_code == 200
    first = client.get('/api/auth/login-history?page=0').json()
    last = client.get('/api/auth/login-history?page=999').json()
    assert len(first['items']) == 10 and first['page'] == 1
    assert last['page'] == 2 and len(last['items']) == 2
    ids = {row['id'] for row in first['items'] + last['items']}
    assert len(ids) == 12
    register(client)
    other = client.get('/api/auth/login-history').json()
    assert other['total'] == 1 and other['items'][0]['id'] not in ids
    client.post('/api/auth/logout', json={})
    assert client.get('/api/auth/login-history').status_code == 401


# 验证：本机/私网/公网判断和设备字符串解析。使用 assert 检查实际结果是否符合这个目标。
def test_login_location_and_devices(monkeypatch):
    from backend import login_history as history
    from starlette.requests import Request
    real_client = httpx.Client
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={'success': True, 'country': 'Country', 'region': 'Region', 'city': 'City'})
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(history.httpx, 'Client', lambda **kwargs: real_client(transport=httpx.MockTransport(handler)))
    monkeypatch.setenv('LOGIN_GEO_LOOKUP', '1')
    history.public_location.cache_clear()
    assert history.location_for('127.0.0.1')
    assert history.location_for('::1')
    assert history.location_for('192.168.1.2')
    assert not calls
    assert history.location_for('8.8.8.8') == 'Country · Region · City'
    assert history.location_for('8.8.8.8') == 'Country · Region · City'
    assert len(calls) == 1 and calls[0].url.scheme == 'https'
    assert history.client_ip(Request({'type': 'http', 'client': ('192.168.1.2', 1), 'headers': []})) == '192.168.1.2'
    history.public_location.cache_clear()
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(history.httpx, 'Client', lambda **kwargs: real_client(transport=httpx.MockTransport(lambda request: httpx.Response(503))))
    assert history.location_for('8.8.8.8') != 'Country · Region · City'
    assert history.device_for('Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Version/17.0 Mobile Safari/604.1') == ('iPhone / iOS', 'Safari 17.0')
    assert history.device_for('Mozilla/5.0 (Linux; Android 14) Chrome/130.0.0.0 Mobile Safari/537.36')[1].startswith('Chrome')
    history.public_location.cache_clear()


# 验证：资料字段、头像处理和权限。使用 assert 检查实际结果是否符合这个目标。
def test_profile_avatar_gender_security(client):
    import io
    from PIL import Image
    credentials = register(client)
    profile = client.get('/api/profile').json()
    assert profile['gender'] == 'private' and profile['avatar_url'] is None
    assert profile['level'] == 1 and profile['experience'] == 10
    for gender in ('walmart_bag', 'helicopter'):
        assert client.post('/api/profile', json={'gender': gender}).status_code == 200
        assert client.get('/api/profile').json()['gender'] == gender
    assert client.post('/api/profile', json={'gender': 'female', 'experience': 99999}).status_code == 422
    assert client.post('/api/profile', json={'gender': 'invalid'}).status_code == 422
    assert client.post('/api/profile', json={'gender': 'male', 'avatar': base64.b64encode(b'<svg/>').decode()}).status_code == 422
    buffer = io.BytesIO()
    Image.new('RGB', (80, 40), 'red').save(buffer, format='PNG')
    response = client.post('/api/profile', json={'gender': 'female', 'avatar': base64.b64encode(buffer.getvalue()).decode()})
    assert response.status_code == 200
    profile = response.json()
    assert profile['gender'] == 'female' and profile['avatar_url']
    avatar = client.get(profile['avatar_url'])
    assert avatar.status_code == 200 and avatar.headers['content-type'] == 'image/jpeg'
    assert Image.open(io.BytesIO(avatar.content)).size == (256, 256)
    register(client)
    assert client.get('/api/profile').json()['gender'] == 'private'
    assert client.get(profile['avatar_url']).status_code == 404
    main.attempts.clear()
    client.post('/api/auth/login', json=credentials)
    assert client.get('/api/profile').json()['gender'] == 'female'
    assert client.post('/api/profile', json={'gender': 'private', 'remove_avatar': True}).json()['avatar_url'] is None
    assert client.get('/api/profile/avatar').status_code == 404
    client.post('/api/auth/logout', json={})
    assert client.get('/api/profile').status_code == 401
    assert client.post('/api/profile/checkin', json={}).status_code == 401
    assert client.post('/api/profile', json={'gender': 'private'}).status_code == 401


# 验证：签到倍数边界、漏签重置和每日幂等。使用 assert 检查实际结果是否符合这个目标。
def test_daily_experience_boundaries_gap_and_idempotency(client, monkeypatch):
    from datetime import date, timedelta
    from backend import profiles
    start = date(2030, 1, 1)
    day = start
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(profiles, 'today', lambda: day)
    register(client)
    total = 10
    for index in range(1, 33):
        day = start + timedelta(days=index - 1)
        result = client.post('/api/profile/checkin', json={}).json()
        expected = 10 if index < 7 else 12 if index < 15 else 15 if index <= 30 else 18
        if index > 1:
            total += expected
            assert result['gained'] == expected
        else:
            assert result['gained'] == 0
        assert result['experience'] == total
        assert result['streak'] == index
        assert result['level'] == 1 + total // 100
        assert result['level_progress'] == total % 100
        again = client.post('/api/profile/checkin', json={}).json()
        assert again['gained'] == 0 and again['experience'] == total
    assert total == 432
    assert len(result['history']) == 31
    day += timedelta(days=2)
    assert client.get('/api/profile').json()['streak'] == 0
    result = client.post('/api/profile/checkin', json={}).json()
    assert result['streak'] == 1 and result['gained'] == 10 and result['experience'] == 442


# 验证：并发签到以及北京时间午夜日期变化。使用 assert 检查实际结果是否符合这个目标。
def test_checkin_concurrency_and_beijing_midnight(client, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime, timedelta
    from backend import profiles
    clock = datetime(2031, 1, 1, 15, 59, 59)
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(profiles, 'now', lambda: clock)
    register(client)
    assert client.get('/api/profile').json()['today'] == '2031-01-01'
    clock += timedelta(seconds=1)
    with ThreadPoolExecutor(max_workers=5) as executor:
        results = list(executor.map(lambda _: client.post('/api/profile/checkin', json={}).json(), range(5)))
    assert sum(result['gained'] for result in results) == 10
    assert all(result['experience'] == 20 and result['streak'] == 2 for result in results)
    assert client.get('/api/profile').json()['today'] == '2031-01-02'
