# 生成后台：准备模型提示词 → 修改工作流 → 提交 ComfyUI → 监听/轮询 → 保存结果。
# 浏览器断开不会自动终止这里的任务；任务由服务器维护，数据库保存可恢复的状态。
"""Private ComfyUI connection; images are copied to durable application storage."""
# 异步任务与等待工具：网络等待时可以让其他任务继续执行，不代表 CPU 代码自动并行。
import asyncio
import json
import logging
# 读取环境变量及系统信息；环境配置属于后端，不写进网页。
import os
import time
import struct
# Path 用对象拼接和解析路径，避免手写不同系统的路径分隔符。
from pathlib import Path
# HTTP 客户端，用来请求 Groq、ComfyUI 或状态接口；异步路由里优先使用 AsyncClient。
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

# 每次从 JSON 重新读取独立工作流，然后替换指定节点的提示词、尺寸、种子和保存位置。
# 对比案例：若改成全局缓存模板，要用 deepcopy；浅拷贝仍共享 inputs 字典，会让并发任务互相覆盖参数。
def workflow_for(job, uploaded_image=None):
    # 用 is not None 判断是否已准备提示词；它与 or 不同，不会把所有假值都当作缺失。
    model_prompt = job.model_prompt if job.model_prompt is not None else job.prompt
    if job.mode == 'image_to_video':
        if not uploaded_image:
            raise RuntimeError('缺少已上传的首帧图片')
        # 解析 JSON 文件得到嵌套字典；工作流键是 ComfyUI 节点 ID，必须与导出的 API 工作流一致。
        workflow = json.loads((Path(__file__).parent / 'workflows/image_to_video.json').read_text(encoding='utf-8'))
        # 图生视频的提示词节点；节点 ID 与文生图不同，不能共用同一套路径。
        workflow['6']['inputs']['text'] = model_prompt
        # 首帧节点引用 ComfyUI 上传接口返回的文件名，不是浏览器本机文件路径。
        workflow['52']['inputs']['image'] = uploaded_image
        # 更新视频尺寸、帧数和批量数；update 修改多个键而不清空节点的其他输入。
        workflow['50']['inputs'].update(width=job.width, height=job.height, length=job.frames, batch_size=1)
        workflow['3']['inputs'].update(seed=int(job.seed), steps=job.steps)
        # 视频按 16 fps 合成；帧数与输出秒数要一起理解，不能把帧数直接当秒数。
        workflow['55']['inputs']['fps'] = 16
        # 指定最终 MP4 保存节点及任务专属前缀，便于从输出历史定位视频文件。
        workflow['56']['inputs'].update(filename_prefix='prompt-studio/' + job.id, format='mp4', codec='h264')
        return workflow
    # 解析 JSON 文件得到嵌套字典；工作流键是 ComfyUI 节点 ID，必须与导出的 API 工作流一致。
    workflow = json.loads((Path(__file__).parent / 'workflows/text_to_image.json').read_text(encoding='utf-8'))
    # 文生图文本编码节点：把用户描述或优化后的内部英文文本传给模型。
    workflow['57:27']['inputs']['text'] = model_prompt
    # 设置文生图宽高和批量数；当前网站每个任务仅生成一张。
    workflow['57:13']['inputs'].update(width=job.width, height=job.height, batch_size=1)
    # 采样节点接收整数种子和步数；数据库的种子字符串在这里恢复为整数。
    workflow['57:3']['inputs'].update(seed=int(job.seed), steps=job.steps)
    workflow['9']['inputs']['filename_prefix'] = 'prompt-studio/' + job.id
    return workflow

# 用一个短数据库会话保存任务字段；**values 接收 status= 等命名参数，setattr 根据字段名赋值。
def update(job_id, **values):
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        job = db.get(Job, job_id)
        if job is None or job.status == 'cancelled':
            return
        for key, value in values.items():
            setattr(job, key, value)
        # 提交当前事务，改动才真正持久保存；后续抛异常不会自动撤销这次已提交的数据。
        db.commit()

# 在当前事件循环创建后台任务，并按 job_id 去重；结束后从内存表移除。
# 对比案例：多进程部署时这个字典不共享，需引入持久任务队列与分布式锁，不能直接增加 worker 数量。
def start_job(job_id):
    if job_id in tasks:
        return
    # 创建可并发等待的异步任务，不创建新进程；当前函数继续管理任务的状态与取消。
    task = asyncio.create_task(run(job_id))
    tasks[job_id] = task
    # 注册结束回调，不论成功失败都清理任务索引；lambda 的 _ 表示不使用传入结果。
    task.add_done_callback(lambda _: tasks.pop(job_id, None))

# 内部英文提示词已存在就复用；未配置优化时用原文；优化出错时保存回退标记并继续生成。
# 取消请求优先于回退：用户已取消，就不能因为优化失败而继续提交 GPU 任务。
async def prepare_model_prompt(job):
    if job.model_prompt is not None:
        return True
    if not prompt_optimizer.configured():
        # Preserve existing generation until the administrator configures Groq.
        # 明确保存原文作为本次实际模型输入；不会把失败的半截优化结果继续传给 ComfyUI。
        job.model_prompt = job.prompt
        update(job.id, model_prompt=job.model_prompt)
        return True
    update(job.id, status='optimizing', message='正在理解并完善你的画面描述')
    # 创建可并发等待的异步任务，不创建新进程；当前函数继续管理任务的状态与取消。
    task = asyncio.create_task(prompt_optimizer.optimize(
        prompt_optimizer.OptimizePrompt(prompt=job.prompt, mode=job.mode), job.user_id))
    try:
        while True:
            # 每半秒检查一次优化任务，同时留机会查询用户是否请求取消。
            await asyncio.wait({task}, timeout=0.5)
            # Cancellation while rewriting must never submit a ComfyUI task.
            if await handle_cancellation(None, job.id):
                return False
            # done 只说明已结束，可能成功也可能失败；task.result 会重新抛出任务内部异常。
            if task.done():
                result = task.result()
                job.model_prompt = result['prompt']
                update(job.id, model_prompt=job.model_prompt)
                return True
    except (HTTPException, httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError):
        # Cancellation and shutdown must not fall through into generation.
        if await handle_cancellation(None, job.id):
            return False
        # 明确保存原文作为本次实际模型输入；不会把失败的半截优化结果继续传给 ComfyUI。
        job.model_prompt = job.prompt
        update(job.id, model_prompt=job.model_prompt, optimization_fallback=True,
               message='本次未完成智能优化，已使用原始描述继续生成')
        return True
    finally:
        if not task.done():
            task.cancel()
        # 等待已取消子任务收尾；return_exceptions=True 将异常作为结果收集，防止清理阶段掩盖原始流程。
        await asyncio.gather(task, return_exceptions=True)


# 逐块读取 PNG，去掉可能含提示词和工作流的元数据块，保留原始像素编码。
def private_png(data):
    """Strip ComfyUI workflow/prompt metadata without altering encoded pixels."""
    result = bytearray(data[:8])
    offset = 8
    while offset + 12 <= len(data):
        # PNG 块长度是四字节大端无符号整数；>I 指定字节序与类型，返回元组后取第一个值。
        length = struct.unpack('>I', data[offset:offset + 4])[0]
        # 一块由长度 4 字节、类型 4 字节、数据 length 字节和 CRC 4 字节组成。
        end = offset + length + 12
        if end > len(data):
            raise RuntimeError('图像文件不完整，请重新生成')
        # 字节切片读取块类型；b 前缀表示 bytes，不能直接与普通 str 比较。
        kind = data[offset + 4:offset + 8]
        # 排除文本和 EXIF 元数据块；其余块连同原 CRC 原样复制，不重新压缩图像像素。
        if kind not in {b'tEXt', b'zTXt', b'iTXt', b'eXIf'}:
            result.extend(data[offset:end])
        offset = end
        if kind == b'IEND':
            return bytes(result)
    raise RuntimeError('图像文件不完整，请重新生成')


# 只读取工作流约定的最终保存节点，下载输出到网站 storage，再把任务标记为完成。
async def save_outputs(client, job_id, record):
    descriptors = []
    # Only consume the configured SaveImage node, never incidental preview output.
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        video = db.get(Job, job_id).mode == 'image_to_video'
    # 嵌套 get 在缺键时返回默认空字典；但键存在且值为 None 时不会自动替换为字典。
    node = record.get('outputs', {}).get('56' if video else '9', {})
    outputs = (node.get('images') or node.get('videos') or node.get('gifs') or []) if video else node.get('images', [])
    if not outputs:
        raise RuntimeError('生成结束但未找到输出文件，请检查工作流的保存节点。')
    folder = STORAGE / job_id
    folder.mkdir(parents=True, exist_ok=True)
    for index, item in enumerate(outputs):
        # 字典推导式只选 filename/subfolder/type 三个下载参数，避免把整个未知对象透传。
        params = {k: item.get(k, '') for k in ('filename', 'subfolder', 'type')}
        response = await client.get(COMFY + '/view', params=params, timeout=120 if video else 30)
        # 把 HTTP 4xx/5xx 转成异常，避免把错误响应当成正常结果继续处理。
        response.raise_for_status()
        data = response.content
        # 检查 MP4 文件头特征后才采用 .mp4 扩展名；这不是完整的视频解码校验。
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
        # 先保存完整下载内容到临时文件，再替换最终文件；失败时不会把半成品标为完成。
        temporary.write_bytes(data)
        # 先写 .part/临时文件再替换正式文件，降低读取到只写了一半内容的风险。
        temporary.replace(folder / name)
        descriptors.append({'kind': 'video' if video else 'image', 'name': name, 'url': f'/api/jobs/{job_id}/images/{index}'})
    update(job_id, images=descriptors, status='completed', progress=100,
           message='生成完成，已保存到我的作品', completed_at=now())
    _schedule_vector_sync(job_id)


# 向量索引写入放到独立线程与后台任务里执行，不占用生成事件循环，也不影响任务完成状态。
vector_tasks = set()

def _schedule_vector_sync(job_id):
    async def _sync():
        try:
            from . import vector_store
            await asyncio.to_thread(vector_store.safe_upsert, job_id)
        except Exception:
            pass
    task = asyncio.create_task(_sync())
    vector_tasks.add(task)
    task.add_done_callback(vector_tasks.discard)

# 检查取消标志，只请求取消对应 prompt_id；随后核对队列和历史，避免把“已请求”误当“已停止”。
# 对比案例：单人调试可用全局 interrupt；多人网站不能这样做，否则会终止其他用户的任务。
async def handle_cancellation(client, job_id, prompt_id=None):
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        job = db.get(Job, job_id)
        if not job or job.status in TERMINAL:
            return True
        # 没有收到取消请求时返回 False，调用方继续正常生成流程。
        if not job.cancel_requested:
            return False
    # 尚无远端任务编号时无需调用取消接口；本地直接结束即可。
    if not prompt_id:
        update(job_id, status='cancelled', message='已终止，未提交生成', completed_at=now())
        return True
    try:
        # A job-specific endpoint; never use ComfyUI's global interrupt.
        response = await client.post(COMFY + '/api/jobs/' + prompt_id + '/cancel', json={})
        # 把 HTTP 4xx/5xx 转成异常，避免把错误响应当成正常结果继续处理。
        response.raise_for_status()
        if 'cancelled' not in response.json():
            raise RuntimeError('当前 ComfyUI 不支持按任务终止，请升级后重试')
        queue_response = await client.get(COMFY + '/queue')
        queue_response.raise_for_status()
        queue = queue_response.json()
        if 'queue_running' not in queue or 'queue_pending' not in queue:
            raise RuntimeError('暂时无法确认终止状态，正在重试')
        # 把运行中和等待中队列合并，两种状态都必须确认没有当前任务才算释放。
        entries = queue['queue_running'] + queue['queue_pending']
        # any 遇到第一个符合项就返回 True；同时先检查长度，避免不完整队列条目越界。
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

# 一个生成任务的完整生命周期：恢复旧任务或提交新任务，用 WebSocket 获取进度并用历史接口兜底。
async def run(job_id):
    socket = None
    try:
        # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
        with DB() as db:
            job = db.get(Job, job_id)
        if not job or job.status in TERMINAL:
            return
        # 总超时涵盖优化、上传和提交前的等待；重启不延长旧任务寿命。
        remaining = int(os.getenv('JOB_TIMEOUT_SECONDS', '1800')) - (now() - job.created_at).total_seconds()
        deadline = time.monotonic() + max(0, remaining)

        def require_submission_time():
            if time.monotonic() >= deadline:
                raise RuntimeError('等待超时，尚未提交生成任务，请重新生成。')

        if not job.prompt_id:
            if await handle_cancellation(None, job_id):
                return
            require_submission_time()
            if not await prepare_model_prompt(job):
                return
            require_submission_time()
        # HTTP 与 WebSocket 使用对应协议，并附带任务 client_id，以接收匹配的生成事件。
        ws_url = COMFY.replace('http://', 'ws://', 1).replace('https://', 'wss://', 1) + '/ws?clientId=' + job.client_id
        async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
            if await handle_cancellation(client, job_id, job.prompt_id):
                return
            # Connect before queueing to avoid missing fast/cached execution events.
            try:
                # 建立远端 WebSocket；连接超时或断开后还有历史轮询作为兜底。
                socket = await connect(ws_url, open_timeout=5, max_size=8 * 1024 * 1024)
            except Exception:
                log.info('ComfyUI WebSocket unavailable; using history fallback')
            if not job.prompt_id:
                require_submission_time()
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
                require_submission_time()
                # Only mark ambiguous submission immediately before sending /prompt.
                update(job_id, status='submitting', message='正在提交工作流')
                # 真正把修改后的节点字典提交到 GPU 队列；远端 prompt_id 与网站 job_id 是两套编号。
                response = await client.post(COMFY + '/prompt', json={'prompt': workflow_for(job, uploaded_image), 'client_id': job.client_id})
                if response.status_code >= 400:
                    raise RuntimeError('工作流被拒绝，请检查 ComfyUI 的模型与节点是否齐全。')
                result = response.json()
                if not result.get('prompt_id') or result.get('node_errors'):
                    raise RuntimeError('工作流校验失败，请检查模型文件及节点配置。')
                # 保存远端编号，之后重启或断线都使用它查询同一个任务，不能盲目重新提交。
                job.prompt_id = result['prompt_id']
                update(job_id, prompt_id=job.prompt_id, status='queued', message='已进入生成队列')
            last_poll = 0
            next_reconnect = time.monotonic() + 5
            while time.monotonic() < deadline:
                if await handle_cancellation(client, job_id, job.prompt_id):
                    return
                if socket is None and time.monotonic() >= next_reconnect:
                    try:
                        # 建立远端 WebSocket；连接超时或断开后还有历史轮询作为兜底。
                        socket = await connect(ws_url, open_timeout=3, max_size=8 * 1024 * 1024)
                    except Exception:
                        pass
                    next_reconnect = time.monotonic() + 10
                if socket:
                    try:
                        # 最多等待一秒接收一条消息，超时后继续循环，让取消检查与轮询有机会执行。
                        raw = await asyncio.wait_for(socket.recv(), timeout=1)
                        # 只解析文本 JSON；ComfyUI 的二进制预览消息不按 JSON 处理。
                        if isinstance(raw, str):
                            event = json.loads(raw)
                            data = event.get('data', {})
                            # 只处理本任务事件，不能把共享连接中的其他任务状态用于当前作品。
                            if data.get('prompt_id') == job.prompt_id:
                                kind = event.get('type')
                                if kind == 'execution_interrupted':
                                    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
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
                                    # 采样进度暂时封顶 95%，为下载与保存保留余量；分母至少为 1，避免除零。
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
                # 每两秒核对一次远端历史，即便 WebSocket 正常也能补获遗漏的完成事件。
                if time.monotonic() - last_poll >= 2:
                    last_poll = time.monotonic()
                    try:
                        response = await client.get(COMFY + '/history/' + job.prompt_id)
                        # 把 HTTP 4xx/5xx 转成异常，避免把错误响应当成正常结果继续处理。
                        response.raise_for_status()
                        record = response.json().get(job.prompt_id)
                    except httpx.HTTPError:
                        continue
                    if record:
                        status = record.get('status', {})
                        if status.get('status_str') == 'error':
                            # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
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
