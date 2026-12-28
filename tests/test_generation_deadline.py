"""Expired unsubmitted tasks must never consume remote GPU resources."""
import asyncio
from datetime import timedelta
from types import SimpleNamespace
import httpx
import pytest
from backend import generator
from backend.db import now

@pytest.mark.parametrize('expires_during', ['before_start', 'optimization', 'upload', 'normal', 'cancelled'])
def test_unsubmitted_expired_job_never_posts_prompt(monkeypatch, tmp_path, expires_during):
    clock = [100.0]
    start = now()
    job = SimpleNamespace(id='test-deadline', user_id=1, mode='image_to_video' if expires_during == 'upload' else 'text_to_image',
                          input_image='input.png', status='queued', prompt_id=None,
                          created_at=start - timedelta(seconds=61 if expires_during in {'before_start', 'cancelled'} else 0),
                          client_id='test-client', cancel_requested=expires_during == 'cancelled')
    class DB:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def get(self, *args): return job
    requests = []
    real_client = httpx.AsyncClient
    def handler(request):
        requests.append(request.url.path)
        if request.url.path == '/upload/image':
            clock[0] += 61
            return httpx.Response(200, json={'name':'input.png'})
        if request.url.path == '/history/remote-id':
            return httpx.Response(200, json={'remote-id': {'status': {'completed': True}}})
        return httpx.Response(200, json={'prompt_id':'remote-id'})
    async def optimize(_job):
        if expires_during == 'optimization':
            clock[0] += 61
        return True
    async def save(_client, _id, _record):
        job.status = 'completed'
    async def unavailable(*args, **kwargs):
        raise OSError('test websocket')
    monkeypatch.setattr(generator, 'DB', DB)
    monkeypatch.setattr(generator, 'now', lambda: start + timedelta(seconds=clock[0] - 100))
    monkeypatch.setattr(generator, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(generator, 'update', lambda _id, **values: job.__dict__.update(values))
    monkeypatch.setattr(generator, 'prepare_model_prompt', optimize)
    monkeypatch.setattr(generator, 'connect', unavailable)
    monkeypatch.setattr(generator, 'save_outputs', save)
    monkeypatch.setattr(generator, 'workflow_for', lambda *args: {})
    monkeypatch.setattr(generator.httpx, 'AsyncClient', lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs))
    monkeypatch.setattr(generator, 'STORAGE', tmp_path)
    monkeypatch.setenv('JOB_TIMEOUT_SECONDS', '60')
    if expires_during == 'upload':
        (tmp_path / job.id).mkdir()
        (tmp_path / job.id / job.input_image).write_bytes(b'test')
    asyncio.run(generator.run(job.id))
    if expires_during == 'normal':
        assert requests.count('/prompt') == 1
        assert job.status == 'completed'
    elif expires_during == 'cancelled':
        assert requests == []
        assert job.status == 'cancelled'
    else:
        assert '/prompt' not in requests
        assert job.status == 'failed'
        assert '超时' in job.message
