# 优化功能测试：使用替身响应模拟 Groq 成功、失败和取消，验证隐私字段与中文回退规则。
"""Private prompt optimization and Chinese-only public job views."""
# 异步任务与等待工具：网络等待时可以让其他任务继续执行，不代表 CPU 代码自动并行。
import asyncio
import json
import struct
import time
import zlib
# HTTP 客户端，用来请求 Groq、ComfyUI 或状态接口；异步路由里优先使用 AsyncClient。
import httpx
# 测试框架：fixture 准备公共环境，assert 检查实际结果是否符合预期。
import pytest
from test_system import client, comfy, register, body, wait_terminal, PNG, ORIGIN
from backend import main, generator, prompt_optimizer as optimizer
from backend.db import DB, Job

REAL_CLIENT = httpx.AsyncClient
ENGLISH = 'A ginger cat beside a warmly lit cafe window, soft afternoon sunlight and fine fur detail.'
CHINESE = '咖啡馆窗边的橘猫，温暖的午后阳光'

@pytest.fixture(autouse=True)
def reset(monkeypatch):
    monkeypatch.delenv('GROQ_API_KEY', raising=False)
    optimizer.active_users.clear()
    optimizer.attempts.clear()

# 验证：优化英文提示词在后台使用但不泄露到响应。使用 assert 检查实际结果是否符合这个目标。
def test_private_prompt_pipeline(client, comfy, monkeypatch):
    register(client)
    calls = []
    async def rewrite(request, user_id):
        calls.append(request.prompt)
        return {'prompt': ENGLISH, 'mode': request.mode}
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(optimizer, 'configured', lambda: True)
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(optimizer, 'optimize', rewrite)
    request = body(prompt=CHINESE)
    response = client.post('/api/jobs', json=request)
    job_id = response.json()['id']
    result = wait_terminal(client, job_id)
    assert result['status'] == 'completed', result
    assert comfy[0]['prompt']['57:27']['inputs']['text'] == ENGLISH
    assert result['prompt'] == CHINESE and 'model_prompt' not in result
    assert ENGLISH not in client.get('/api/jobs').text
    assert ENGLISH not in client.get('/api/jobs/' + job_id).text
    cookie = main.COOKIE + '=' + client.cookies.get(main.COOKIE)
    with client.websocket_connect('/api/jobs/' + job_id + '/ws', headers={**ORIGIN, 'cookie': cookie}) as ws:
        assert ENGLISH not in json.dumps(ws.receive_json())
    assert client.post('/api/jobs', json=request).json()['prompt'] == CHINESE
    assert len(calls) == 1
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        job = db.get(Job, job_id)
        assert job.model_prompt == ENGLISH and job.prompt == CHINESE
        assert asyncio.run(generator.prepare_model_prompt(job))
        assert len(calls) == 1
    assert client.post('/api/prompt-optimizer', json={'prompt': CHINESE}).status_code in (404, 405)

# 验证：未配置 Groq 时直接使用原始描述。使用 assert 检查实际结果是否符合这个目标。
def test_unconfigured_original_prompt_still_works(client, comfy):
    register(client)
    response = client.post('/api/jobs', json=body(prompt=CHINESE))
    assert wait_terminal(client, response.json()['id'])['status'] == 'completed'
    assert comfy[0]['prompt']['57:27']['inputs']['text'] == CHINESE

# 验证：优化期间取消后绝不提交 ComfyUI。使用 assert 检查实际结果是否符合这个目标。
def test_cancel_during_optimization_never_submits(client, comfy, monkeypatch):
    register(client)
    cancelled = []
    async def slow(request, user_id):
        try:
            await asyncio.sleep(30)
        finally:
            cancelled.append(True)
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(optimizer, 'configured', lambda: True)
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(optimizer, 'optimize', slow)
    job_id = client.post('/api/jobs', json=body(prompt=CHINESE)).json()['id']
    for _ in range(30):
        if client.get('/api/jobs/' + job_id).json()['status'] == 'optimizing':
            break
        time.sleep(.05)
    assert client.post('/api/jobs/' + job_id + '/cancel', json={}).status_code == 200
    assert wait_terminal(client, job_id)['status'] == 'cancelled'
    assert comfy == [] and cancelled

# 验证：不同优化异常均回退原文并记录提示标记。使用 assert 检查实际结果是否符合这个目标。
@pytest.mark.parametrize('failure', [main.HTTPException(504, '优化超时'), main.HTTPException(401, '认证失败'), main.HTTPException(429, '额度不足'), ValueError('无效结果')])
def test_optimization_failure_falls_back_to_original(client, comfy, monkeypatch, failure):
    register(client)
    async def fail(request, user_id):
        raise failure
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(optimizer, 'configured', lambda: True)
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(optimizer, 'optimize', fail)
    job_id = client.post('/api/jobs', json=body(prompt=CHINESE)).json()['id']
    result = wait_terminal(client, job_id)
    assert result['status'] == 'completed' and result['prompt'] == CHINESE
    assert result['optimization_fallback'] is True
    assert comfy[0]['prompt']['57:27']['inputs']['text'] == CHINESE
    assert client.get('/api/jobs').json()['items'][0]['optimization_fallback'] is True
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        job = db.get(Job, job_id)
        assert job.model_prompt == CHINESE
        assert asyncio.run(generator.prepare_model_prompt(job))

# 验证：文生图与图生视频都使用内部模型提示词。使用 assert 检查实际结果是否符合这个目标。
@pytest.mark.parametrize('mode,node', [('text_to_image', '57:27'), ('image_to_video', '6')])
def test_private_prompt_used_for_each_mode(mode, node):
    job = Job(id='test', prompt=CHINESE, model_prompt=ENGLISH, mode=mode,
              frames=49, seed='1', steps=8, width=832, height=480)
    assert generator.workflow_for(job, 'input.png')[node]['inputs']['text'] == ENGLISH

# 验证：下载 PNG 不携带工作流或提示词元数据。使用 assert 检查实际结果是否符合这个目标。
def test_png_does_not_expose_workflow_metadata():
    content = b'prompt\0' + ENGLISH.encode()
    chunk = b'tEXt' + content
    chunk = struct.pack('>I', len(content)) + chunk + struct.pack('>I', zlib.crc32(chunk))
    image = PNG[:33] + chunk + PNG[33:]
    assert ENGLISH.encode() in image
    assert generator.private_png(image) == PNG

# 验证：供应商错误不会暴露私密响应内容。使用 assert 检查实际结果是否符合这个目标。
@pytest.mark.parametrize('status,expected', [(401, 503), (403, 503), (429, 429), (500, 502)])
def test_provider_errors_redacted(monkeypatch, status, expected):
    monkeypatch.setenv('GROQ_API_KEY', 'test-private-key')
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(optimizer.httpx, 'AsyncClient', lambda **kwargs:
        REAL_CLIENT(transport=httpx.MockTransport(lambda request:
            httpx.Response(status, json={'error': 'test-private-key provider secret'}))))
    with pytest.raises(main.HTTPException) as error:
        asyncio.run(optimizer.optimize(optimizer.OptimizePrompt(prompt=CHINESE), 123))
    assert error.value.status_code == expected
    assert 'test-private-key' not in error.value.detail
    assert not optimizer.active_users

# 验证：拒绝不完整的优化结果。使用 assert 检查实际结果是否符合这个目标。
@pytest.mark.parametrize('content,finish', [('', 'stop'), (None, 'stop'), ('x' * 3001, 'stop'), ('Partial', 'length')])
def test_incomplete_results_rejected(monkeypatch, content, finish):
    monkeypatch.setenv('GROQ_API_KEY', 'test-private-key')
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(optimizer.httpx, 'AsyncClient', lambda **kwargs:
        REAL_CLIENT(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={
            'choices': [{'finish_reason': finish, 'message': {'content': content}}]}))))
    with pytest.raises(main.HTTPException) as error:
        asyncio.run(optimizer.optimize(optimizer.OptimizePrompt(prompt=CHINESE), 123))
    assert error.value.status_code == 502

# 验证：发给 Groq 的载荷及超时设置。使用 assert 检查实际结果是否符合这个目标。
def test_groq_payload_and_timeout(monkeypatch):
    monkeypatch.setenv('GROQ_API_KEY', 'test-private-key')
    def handler(request):
        payload = json.loads(request.content)
        assert request.headers['authorization'] == 'Bearer test-private-key'
        assert payload['model'] == 'openai/gpt-oss-120b'
        assert payload['messages'][1]['content'] == CHINESE
        assert 'image_to_video' in payload['messages'][0]['content']
        raise httpx.ReadTimeout('private provider details', request=request)
    # 测试替换依赖的函数或对象，测试结束由 pytest 还原；用来模拟外部服务而不消耗真实 GPU/API。
    monkeypatch.setattr(optimizer.httpx, 'AsyncClient', lambda **kwargs:
        REAL_CLIENT(transport=httpx.MockTransport(handler)))
    with pytest.raises(main.HTTPException) as error:
        asyncio.run(optimizer.optimize(optimizer.OptimizePrompt(prompt=CHINESE, mode='image_to_video'), 123))
    assert error.value.status_code == 504
    assert 'private provider details' not in error.value.detail
    assert not optimizer.active_users


def test_optimizer_uses_configured_backup_after_groq_forbidden(monkeypatch):
    monkeypatch.setenv('GROQ_API_KEY', 'fake-primary')
    monkeypatch.setenv('LLM_BACKUP_BASE_URL', 'https://backup.example/v1')
    monkeypatch.setenv('LLM_BACKUP_API_KEY', 'fake-backup')
    monkeypatch.setenv('LLM_BACKUP_MODEL', 'backup-model')
    seen = []

    def handle(request):
        seen.append((request.url.host, request.headers['authorization']))
        if request.url.host == 'api.groq.com':
            return httpx.Response(403)
        payload = json.loads(request.content)
        assert payload['model'] == 'backup-model'
        assert 'max_tokens' in payload and 'reasoning_effort' not in payload
        return httpx.Response(200, json={'choices': [{'finish_reason': 'stop',
            'message': {'content': ENGLISH}}]})

    monkeypatch.setattr(optimizer.httpx, 'AsyncClient', lambda **kw:
        REAL_CLIENT(transport=httpx.MockTransport(handle)))
    result = asyncio.run(optimizer.optimize(optimizer.OptimizePrompt(prompt=CHINESE), 42))
    assert result['prompt'] == ENGLISH
    assert seen == [('api.groq.com', 'Bearer fake-primary'), ('backup.example', 'Bearer fake-backup')]
    assert not optimizer.active_users
