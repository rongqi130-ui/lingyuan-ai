"""Private ComfyUI connection; images are copied to durable application storage."""
import asyncio
import json
import logging
import os
import time
import struct
from pathlib import Path
import httpx
from fastapi import HTTPException
from websockets.asyncio.client import connect
from .db import DB, Job, ROOT, now
from . import prompt_optimizer

log = logging.getLogger(__name__)
COMFY = os.getenv('COMFY_URL', 'http://127.0.0.1:8188').rstrip('/')
STORAGE = ROOT / 'storage'
TERMINAL = {'completed', 'failed', 'cancelled'}
tasks = {}

def workflow_for(job, uploaded_image=None):
    model_prompt = job.model_prompt if job.model_prompt is not None else job.prompt
    if job.mode == 'image_to_video':
        if not uploaded_image:
            raise RuntimeError('缺少已上传的首帧图片')
        workflow = json.loads((Path(__file__).parent / 'workflows/image_to_video.json').read_text(encoding='utf-8'))
        workflow['6']['inputs']['text'] = model_prompt
        workflow['52']['inputs']['image'] = uploaded_image
        workflow['50']['inputs'].update(width=job.width, height=job.height, length=job.frames, batch_size=1)
        workflow['3']['inputs'].update(seed=int(job.seed), steps=job.steps)
        workflow['55']['inputs']['fps'] = 16
        workflow['56']['inputs'].update(filename_prefix='prompt-studio/' + job.id, format='mp4', codec='h264')
        return workflow
    workflow = json.loads((Path(__file__).parent / 'workflows/text_to_image.json').read_text(encoding='utf-8'))
    workflow['57:27']['inputs']['text'] = model_prompt
    workflow['57:13']['inputs'].update(width=job.width, height=job.height, batch_size=1)
    workflow['57:3']['inputs'].update(seed=int(job.seed), steps=job.steps)
    workflow['9']['inputs']['filename_prefix'] = 'prompt-studio/' + job.id
    return workflow

def update(job_id, **values):
    with DB() as db:
        job = db.get(Job, job_id)
        if job is None or job.status == 'cancelled':
            return
        for key, value in values.items():
            setattr(job, key, value)
        db.commit()

def start_job(job_id):
    if job_id in tasks:
        return
    task = asyncio.create_task(run(job_id))
    tasks[job_id] = task
    task.add_done_callback(lambda _: tasks.pop(job_id, None))

async def prepare_model_prompt(job):
    if job.model_prompt is not None:
        return True
    if not prompt_optimizer.configured():
        # Preserve existing generation until the administrator configures Groq.
        job.model_prompt = job.prompt
        update(job.id, model_prompt=job.model_prompt)
        return True
    update(job.id, status='optimizing', message='正在理解并完善你的画面描述')
    task = asyncio.create_task(prompt_optimizer.optimize(
        prompt_optimizer.OptimizePrompt(prompt=job.prompt, mode=job.mode), job.user_id))
    try:
        while True:
            await asyncio.wait({task}, timeout=0.5)
            # Cancellation while rewriting must never submit a ComfyUI task.
            if await handle_cancellation(None, job.id):
                return False
            if task.done():
                result = task.result()
                job.model_prompt = result['prompt']
                update(job.id, model_prompt=job.model_prompt)
                return True
    except (HTTPException, httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError):
        # Cancellation and shutdown must not fall through into generation.
        if await handle_cancellation(None, job.id):
            return False
        job.model_prompt = job.prompt
        update(job.id, model_prompt=job.model_prompt, optimization_fallback=True,
               message='本次未完成智能优化，已使用原始描述继续生成')
        return True
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def private_png(data):
    """Strip ComfyUI workflow/prompt metadata without altering encoded pixels."""
    result = bytearray(data[:8])
    offset = 8
    while offset + 12 <= len(data):
        length = struct.unpack('>I', data[offset:offset + 4])[0]
        end = offset + length + 12
        if end > len(data):
            raise RuntimeError('图像文件不完整，请重新生成')
        kind = data[offset + 4:offset + 8]
        if kind not in {b'tEXt', b'zTXt', b'iTXt', b'eXIf'}:
            result.extend(data[offset:end])
        offset = end
        if kind == b'IEND':
            return bytes(result)
    raise RuntimeError('图像文件不完整，请重新生成')


async def save_outputs(client, job_id, record):
    descriptors = []
    # Only consume the configured SaveImage node, never incidental preview output.
    with DB() as db:
        video = db.get(Job, job_id).mode == 'image_to_video'
    node = record.get('outputs', {}).get('56' if video else '9', {})
    outputs = (node.get('images') or node.get('videos') or node.get('gifs') or []) if video else node.get('images', [])
    if not outputs:
        raise RuntimeError('生成结束但未找到输出文件，请检查工作流的保存节点。')
    folder = STORAGE / job_id
    folder.mkdir(parents=True, exist_ok=True)
    for index, item in enumerate(outputs):
        params = {k: item.get(k, '') for k in ('filename', 'subfolder', 'type')}
        response = await client.get(COMFY + '/view', params=params, timeout=120 if video else 30)
        response.raise_for_status()
        data = response.content
        if video and len(data) > 12 and data[4:8] == b'ftyp':
            extension = '.mp4'
        elif video:
            raise RuntimeError('视频输出不是有效的 MP4 文件，请检查保存视频节点')
        elif data.startswith(b'\x89PNG\r\n\x1a\n'):
            extension = '.png'
            data = private_png(data)
        elif data.startswith(b'\xff\xd8\xff'):
            extension = '.jpg'
        elif data.startswith(b'RIFF') and data[8:12] == b'WEBP':
            extension = '.webp'
        else:
            raise RuntimeError('图片服务返回了不支持的文件格式。')
        name = f'{index}{extension}'
        temporary = folder / (name + '.part')
        temporary.write_bytes(data)
        temporary.replace(folder / name)
        descriptors.append({'kind': 'video' if video else 'image', 'name': name, 'url': f'/api/jobs/{job_id}/images/{index}'})
    update(job_id, images=descriptors, status='completed', progress=100,
           message='生成完成，已保存到我的作品', completed_at=now())

async def handle_cancellation(client, job_id, prompt_id=None):
    with DB() as db:
        job = db.get(Job, job_id)
        if not job or job.status in TERMINAL:
            return True
        if not job.cancel_requested:
            return False
    if not prompt_id:
        update(job_id, status='cancelled', message='已终止，未提交生成', completed_at=now())
        return True
    try:
        # A job-specific endpoint; never use ComfyUI's global interrupt.
        response = await client.post(COMFY + '/api/jobs/' + prompt_id + '/cancel', json={})
        response.raise_for_status()
        if 'cancelled' not in response.json():
            raise RuntimeError('当前 ComfyUI 不支持按任务终止，请升级后重试')
        queue_response = await client.get(COMFY + '/queue')
        queue_response.raise_for_status()
        queue = queue_response.json()
        if 'queue_running' not in queue or 'queue_pending' not in queue:
            raise RuntimeError('暂时无法确认终止状态，正在重试')
        entries = queue['queue_running'] + queue['queue_pending']
        if any(len(entry) > 1 and entry[1] == prompt_id for entry in entries):
            update(job_id, message='正在终止，等待生成服务释放任务')
            return False
        history = await client.get(COMFY + '/history/' + prompt_id)
        history.raise_for_status()
        record = history.json().get(prompt_id)
        if record and record.get('status', {}).get('completed') and record.get('status', {}).get('status_str') != 'error':
            await save_outputs(client, job_id, record)
        else:
            update(job_id, status='cancelled', message='已终止生成', completed_at=now())
        return True
    except (httpx.HTTPError, ValueError, RuntimeError) as exc:
        update(job_id, message=str(exc) if isinstance(exc, RuntimeError) else '终止请求尚未确认，正在重试连接')
        return False

async def run(job_id):
    socket = None
    try:
        with DB() as db:
            job = db.get(Job, job_id)
        if not job or job.status in TERMINAL:
            return
        if not job.prompt_id:
            if await handle_cancellation(None, job_id):
                return
            if not await prepare_model_prompt(job):
                return
        remaining = int(os.getenv('JOB_TIMEOUT_SECONDS', '1800')) - (now() - job.created_at).total_seconds()
        deadline = time.monotonic() + max(0, remaining)
        ws_url = COMFY.replace('http://', 'ws://', 1).replace('https://', 'wss://', 1) + '/ws?clientId=' + job.client_id
        async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
            if await handle_cancellation(client, job_id, job.prompt_id):
                return
            # Connect before queueing to avoid missing fast/cached execution events.
            try:
                socket = await connect(ws_url, open_timeout=5, max_size=8 * 1024 * 1024)
            except Exception:
                log.info('ComfyUI WebSocket unavailable; using history fallback')
            if not job.prompt_id:
                # Persist an ambiguous submission state before the network request.
                # On restart do not resubmit: the remote queue may already contain it.
                update(job_id, status='submitting', message='正在提交工作流')
                uploaded_image = None
                if job.mode == 'image_to_video':
                    input_path = STORAGE / job.id / job.input_image
                    upload = await client.post(COMFY + '/upload/image',
                        files={'image': (job.id + '.png', input_path.read_bytes(), 'image/png')},
                        data={'type': 'input', 'overwrite': 'false'}, timeout=120)
                    upload.raise_for_status()
                    info = upload.json()
                    if not info.get('name'):
                        raise RuntimeError('首帧图片上传失败')
                    uploaded_image = (info.get('subfolder', '').strip('/') + '/' + info['name']).lstrip('/')
                if await handle_cancellation(client, job_id):
                    return
                response = await client.post(COMFY + '/prompt', json={'prompt': workflow_for(job, uploaded_image), 'client_id': job.client_id})
                if response.status_code >= 400:
                    raise RuntimeError('工作流被拒绝，请检查 ComfyUI 的模型与节点是否齐全。')
                result = response.json()
                if not result.get('prompt_id') or result.get('node_errors'):
                    raise RuntimeError('工作流校验失败，请检查模型文件及节点配置。')
                job.prompt_id = result['prompt_id']
                update(job_id, prompt_id=job.prompt_id, status='queued', message='已进入生成队列')
            last_poll = 0
            next_reconnect = time.monotonic() + 5
            while time.monotonic() < deadline:
                if await handle_cancellation(client, job_id, job.prompt_id):
                    return
                if socket is None and time.monotonic() >= next_reconnect:
                    try:
                        socket = await connect(ws_url, open_timeout=3, max_size=8 * 1024 * 1024)
                    except Exception:
                        pass
                    next_reconnect = time.monotonic() + 10
                if socket:
                    try:
                        raw = await asyncio.wait_for(socket.recv(), timeout=1)
                        if isinstance(raw, str):
                            event = json.loads(raw)
                            data = event.get('data', {})
                            if data.get('prompt_id') == job.prompt_id:
                                kind = event.get('type')
                                if kind == 'execution_interrupted':
                                    with DB() as db:
                                        requested = db.get(Job, job_id).cancel_requested
                                    if requested:
                                        update(job_id, status='cancelled', message='已终止生成', completed_at=now())
                                        return
                                if kind in {'execution_error', 'execution_interrupted'}:
                                    raise RuntimeError('ComfyUI 生成失败或被中断，请检查服务日志后重试。')
                                if kind in {'execution_start', 'executing'}:
                                    update(job_id, status='running', message='正在生成视频' if job.mode == 'image_to_video' else '正在生成图像')
                                elif kind == 'progress':
                                    progress = min(95, max(0, int(data.get('value', 0) / max(1, data.get('max', 1)) * 95)))
                                    update(job_id, status='running', progress=progress,
                                           message=f"采样中 · {data.get('value', 0)} / {data.get('max', 1)}")
                    except asyncio.TimeoutError:
                        pass
                    except (RuntimeError, asyncio.CancelledError):
                        raise
                    except Exception:
                        await socket.close()
                        socket = None
                else:
                    await asyncio.sleep(1)
                if time.monotonic() - last_poll >= 2:
                    last_poll = time.monotonic()
                    try:
                        response = await client.get(COMFY + '/history/' + job.prompt_id)
                        response.raise_for_status()
                        record = response.json().get(job.prompt_id)
                    except httpx.HTTPError:
                        continue
                    if record:
                        status = record.get('status', {})
                        if status.get('status_str') == 'error':
                            with DB() as db:
                                cancellation_pending = db.get(Job, job_id).cancel_requested
                            if cancellation_pending:
                                # Let the next queue check confirm release after interruption.
                                continue
                            raise RuntimeError('生成失败，请检查 ComfyUI 服务日志。')
                        if status.get('completed'):
                            await save_outputs(client, job_id, record)
                            return
            raise RuntimeError('等待超时；ComfyUI 中的任务可能仍在执行，请检查队列后再重试。')
    except asyncio.CancelledError:
        # Retain prompt_id for recovery by the next server process.
        raise
    except Exception as exc:
        message = str(exc) if isinstance(exc, RuntimeError) else '无法连接生成服务或获取图片，请检查 ComfyUI 是否运行。'
        log.warning('Job %s failed: %s', job_id, type(exc).__name__)
        update(job_id, status='failed', message=message, completed_at=now())
    finally:
        if socket:
            await socket.close()
