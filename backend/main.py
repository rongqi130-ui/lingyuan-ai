import asyncio
import base64
import binascii
import io
from PIL import Image, ImageOps, UnidentifiedImageError
import hashlib
import hmac
import logging
import os
import re
import secrets
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Literal
import httpx
from fastapi import FastAPI, Request, Response, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select, func, delete, inspect
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from .db import Base, engine, DB, User, Session, LoginRecord, Profile, CheckIn, Job, ROOT, now, serialize
from . import generator, profiles
from .login_history import client_ip, location_for, device_for

log = logging.getLogger(__name__)
ORIGINS = set(os.getenv('APP_ORIGINS', 'http://127.0.0.1:8008,http://localhost:8008').split(','))
PUBLIC_ORIGIN_FILE = ROOT / '.runtime/share-origin.txt'

def allowed_origins():
    origins = set(ORIGINS)
    try:
        origin = PUBLIC_ORIGIN_FILE.read_text(encoding='utf-8').strip()
        if re.fullmatch(r'https://[a-z0-9-]+\.trycloudflare\.com', origin):
            origins.add(origin)
    except OSError:
        pass
    return origins

COOKIE = 'studio_session'
attempts = defaultdict(deque)

def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
    return salt + ':' + digest

def verify_password(password, encoded):
    return hmac.compare_digest(hash_password(password, encoded.split(':')[0]), encoded)

def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()

def user_from_token(token):
    if not token:
        raise HTTPException(401, '请先登录')
    with DB() as db:
        session = db.get(Session, token_hash(token))
        if session is None or session.expires_at <= now():
            raise HTTPException(401, '登录已过期，请重新登录')
        return db.get(User, session.user_id)

def current_user(request):
    return user_from_token(request.cookies.get(COOKIE))

def owned_job(db, job_id, user_id):
    job = db.get(Job, job_id)
    if job is None or job.user_id != user_id:
        raise HTTPException(404, '作品不存在')
    return job

def limit_auth(request):
    key = request.client.host if request.client else 'unknown'
    stamp = time.monotonic()
    if len(attempts) > 10000:
        for old_key in list(attempts):
            if not attempts[old_key] or attempts[old_key][-1] < stamp - 60:
                attempts.pop(old_key, None)
    bucket = attempts[key]
    while bucket and bucket[0] < stamp - 60:
        bucket.popleft()
    if len(bucket) >= 15:
        raise HTTPException(429, '尝试过于频繁，请一分钟后再试')
    bucket.append(stamp)

@asynccontextmanager
async def lifespan(app):
    app.state.db_ready = False
    try:
        Base.metadata.create_all(engine)
        columns = {c['name'] for c in inspect(engine).get_columns('generations')}
        with engine.begin() as connection:
            if 'optimization_fallback' not in columns:
                connection.exec_driver_sql('ALTER TABLE generations ADD COLUMN optimization_fallback BOOLEAN NOT NULL DEFAULT 0')
            if 'model_prompt' not in columns:
                connection.exec_driver_sql('ALTER TABLE generations ADD COLUMN model_prompt TEXT NULL')
            if 'cancel_requested' not in columns:
                connection.exec_driver_sql('ALTER TABLE generations ADD COLUMN cancel_requested BOOLEAN NOT NULL DEFAULT 0')
            if 'mode' not in columns:
                connection.exec_driver_sql("ALTER TABLE generations ADD COLUMN mode VARCHAR(24) NOT NULL DEFAULT 'text_to_image'")
            if 'frames' not in columns:
                connection.exec_driver_sql('ALTER TABLE generations ADD COLUMN frames INTEGER NOT NULL DEFAULT 49')
            if 'input_image' not in columns:
                connection.exec_driver_sql('ALTER TABLE generations ADD COLUMN input_image VARCHAR(100) NULL')
        # Additive migration preserves every existing record and image.
        if 'deleted_at' not in {column['name'] for column in inspect(engine).get_columns('generations')}:
            with engine.begin() as connection:
                connection.exec_driver_sql('ALTER TABLE generations ADD COLUMN deleted_at DATETIME NULL')
        with DB() as db:
            db.execute(delete(Session).where(Session.expires_at < now()))
            active = db.scalars(select(Job).where(Job.status.not_in(generator.TERMINAL))).all()
            for job in active:
                if job.status == 'submitting' and not job.prompt_id:
                    job.status = 'failed'
                    job.message = '服务在提交期间重启，任务状态不明；请检查 ComfyUI 队列后再重试。'
                    job.completed_at = now()
            db.commit()
            for job in active:
                if job.status not in generator.TERMINAL:
                    generator.start_job(job.id)
        app.state.db_ready = True
    except SQLAlchemyError:
        log.error('MySQL unavailable. Configure .env, initialize the database and restart.')
    yield
    pending = list(generator.tasks.values())
    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)
    engine.dispose()

app = FastAPI(title='灵元造境 AI · 图像与视频创作平台', lifespan=lifespan)

@app.middleware('http')
async def guards(request, call_next):
    if request.url.path.startswith('/api/'):
        if request.method in {'POST', 'PUT', 'PATCH', 'DELETE'}:
            if request.headers.get('origin') not in allowed_origins():
                return JSONResponse({'detail': '请求来源不受信任'}, 403)
            if not request.headers.get('content-type', '').startswith('application/json'):
                return JSONResponse({'detail': '请使用 JSON 请求'}, 415)
            limit = 14 * 1024 * 1024 if request.url.path == '/api/jobs' else 3 * 1024 * 1024 if request.url.path == '/api/profile' else 32768
            if int(request.headers.get('content-length', '0') or '0') > limit:
                return JSONResponse({'detail': '请求过大'}, 413)
        if request.url.path != '/api/health' and not request.app.state.db_ready:
            return JSONResponse({'detail': 'MySQL 尚未连接，请完成数据库配置后重启服务'}, 503)
    response = await call_next(request)
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'same-origin'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    if request.url.path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-store'
    elif request.url.path in {'/', '/index.html', '/sw.js', '/manifest.webmanifest', '/app.js', '/pwa.js', '/style.css'}:
        response.headers['Cache-Control'] = 'no-cache'
    if request.url.path == '/sw.js':
        response.headers['Service-Worker-Allowed'] = '/'
    return response

@app.exception_handler(SQLAlchemyError)
async def database_error(request, exc):
    log.error('Database request failed: %s', type(exc).__name__)
    return JSONResponse({'detail': '数据库暂时不可用，请稍后重试'}, 503)

class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=32, pattern=r'^[a-zA-Z0-9_]+$')
    password: str = Field(min_length=8, max_length=128)
    remember_me: bool = False

def login_response(response, user, db, request, remember_me=False):
    token = secrets.token_urlsafe(32)
    expires_at = now() + (timedelta(days=7) if remember_me else timedelta(hours=12))
    old_token = request.cookies.get(COOKIE)
    if old_token:
        db.execute(delete(Session).where(Session.token_hash == token_hash(old_token)))
    profiles.award_daily(db, user.id)
    db.add(Session(token_hash=token_hash(token), user_id=user.id, expires_at=expires_at))
    address = client_ip(request)
    device, browser = device_for(request.headers.get('user-agent', ''))
    db.add(LoginRecord(user_id=user.id, ip_address=address, location=location_for(address),
                       device=device, browser=browser, session_hash=token_hash(token),
                       remember_me=remember_me,
                       event='register' if request.url.path.endswith('/register') else 'login'))

    db.commit()
    response.set_cookie(COOKIE, token, httponly=True, secure=os.getenv('COOKIE_SECURE') == '1' or request.url.scheme == 'https',
                        samesite='strict', max_age=604800 if remember_me else None, path='/')
    return {'id': user.id, 'username': user.username, 'remember_me': remember_me, 'expires_at': expires_at.isoformat() + 'Z'}

@app.post('/api/auth/register', status_code=201)
def register(body: Credentials, request: Request, response: Response):
    limit_auth(request)
    with DB() as db:
        user = User(username=body.username.lower(), password_hash=hash_password(body.password))
        db.add(user)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, '这个用户名已被使用')
        return login_response(response, user, db, request, body.remember_me)

@app.post('/api/auth/login')
def login(body: Credentials, request: Request, response: Response):
    limit_auth(request)
    with DB() as db:
        user = db.scalar(select(User).where(User.username == body.username.lower()).with_for_update())
        dummy = '00' * 16 + ':' + '00' * 64
        valid = verify_password(body.password, user.password_hash if user else dummy)
        if not user or not valid:
            raise HTTPException(401, '用户名或密码不正确')
        return login_response(response, user, db, request, body.remember_me)


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=8, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)
    confirm_password: str = Field(min_length=8, max_length=128)

@app.post('/api/auth/password')
def change_password(body: PasswordChange, request: Request, response: Response):
    limit_auth(request)
    user = current_user(request)
    if body.new_password != body.confirm_password:
        raise HTTPException(422, '两次输入的新密码不一致')
    with DB() as db:
        locked_user = db.scalar(select(User).where(User.id == user.id).with_for_update())
        session = db.get(Session, token_hash(request.cookies.get(COOKIE, '')))
        if not session or session.expires_at <= now():
            raise HTTPException(401, '登录已失效，请重新登录')
        if not verify_password(body.current_password, locked_user.password_hash):
            raise HTTPException(400, '原密码不正确')
        if body.current_password == body.new_password:
            raise HTTPException(422, '新密码不能与原密码相同')
        locked_user.password_hash = hash_password(body.new_password)
        db.execute(delete(Session).where(Session.user_id == user.id))
        db.commit()
    response.delete_cookie(COOKIE, path='/')
    return {'ok': True}

@app.get('/api/auth/login-history')
def login_history(request: Request, page: int = 1):
    user = current_user(request)
    with DB() as db:
        total = db.scalar(select(func.count()).select_from(LoginRecord).where(LoginRecord.user_id == user.id))
        page = max(1, min(page, max(1, (total + 9) // 10)))
        records = db.scalars(select(LoginRecord).where(LoginRecord.user_id == user.id)
                            .order_by(LoginRecord.created_at.desc(), LoginRecord.id.desc())
                            .offset((page - 1) * 10).limit(10)).all()
        current = token_hash(request.cookies.get(COOKIE, ''))
        return {'total': total, 'page': page, 'page_size': 10, 'items': [
            {'id': row.id, 'created_at': row.created_at.isoformat() + 'Z',
             'ip_address': row.ip_address, 'location': row.location, 'device': row.device,
             'browser': row.browser, 'event': row.event, 'remember_me': row.remember_me,
             'current': hmac.compare_digest(row.session_hash, current)} for row in records]}

@app.post('/api/auth/logout')
def logout(request: Request, response: Response):
    with DB() as db:
        db.execute(delete(Session).where(Session.token_hash == token_hash(request.cookies.get(COOKIE, ''))))
        db.commit()
    response.delete_cookie(COOKIE, path='/')
    return {'ok': True}

@app.get('/api/auth/me')
def me(request: Request):
    user = current_user(request)
    return {'id': user.id, 'username': user.username}

def profile_payload(db, profile, username, gained=0):
    records = db.scalars(select(CheckIn).where(CheckIn.user_id == profile.user_id)
                        .order_by(CheckIn.day.desc()).limit(31)).all()
    return profiles.serialize_profile(profile, username, records, gained)

def locked_profile_user(db, request):
    user = current_user(request)
    locked = db.scalar(select(User).where(User.id == user.id).with_for_update())
    session = db.get(Session, token_hash(request.cookies.get(COOKIE, '')))
    if not session or session.expires_at <= now():
        raise HTTPException(401, '登录已失效，请重新登录')
    return locked

@app.get('/api/profile')
def get_my_profile(request: Request):
    with DB() as db:
        user = locked_profile_user(db, request)
        profile = profiles.get_profile(db, user.id)
        result = profile_payload(db, profile, user.username)
        db.commit()
        return result

@app.post('/api/profile/checkin')
def daily_checkin(request: Request):
    with DB() as db:
        user = locked_profile_user(db, request)
        profile, gained = profiles.award_daily(db, user.id)
        db.flush()
        result = profile_payload(db, profile, user.username, gained)
        db.commit()
        return result

class ProfileChanges(BaseModel):
    model_config = {'extra': 'forbid'}
    gender: Literal['private', 'male', 'female', 'other', 'walmart_bag', 'helicopter']
    avatar: str | None = Field(default=None, max_length=2800000)
    remove_avatar: bool = False

@app.post('/api/profile')
def save_profile(body: ProfileChanges, request: Request):
    current_user(request)
    if body.avatar is not None and body.remove_avatar:
        raise HTTPException(422, '请选择上传头像或移除头像')
    image = profiles.normalize_avatar(body.avatar) if body.avatar is not None else None
    with DB() as db:
        user = locked_profile_user(db, request)
        profile = profiles.get_profile(db, user.id)
        profile.gender = body.gender
        if image is not None:
            profile.avatar = image
            profile.avatar_version = uuid.uuid4().hex
        elif body.remove_avatar:
            profile.avatar = None
            profile.avatar_version = None
        result = profile_payload(db, profile, user.username)
        db.commit()
        return result

@app.get('/api/profile/avatar')
def profile_avatar(request: Request):
    user = current_user(request)
    with DB() as db:
        profile = db.get(Profile, user.id)
        if profile is None or not profile.avatar:
            raise HTTPException(404, '尚未设置头像')
        return Response(content=profile.avatar, media_type='image/jpeg')

@app.get('/api/health')
async def health(request: Request):
    database = False
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql('SELECT 1')
        database = request.app.state.db_ready
    except SQLAlchemyError:
        pass
    comfy = False
    try:
        async with httpx.AsyncClient(timeout=2, trust_env=False) as client:
            result = await client.get(generator.COMFY + '/system_stats')
            comfy = result.status_code == 200 and isinstance(result.json().get('devices'), list)
    except Exception:
        pass
    return {'database': database, 'comfyui': comfy}

class Generate(BaseModel):
    request_id: uuid.UUID
    mode: Literal['text_to_image', 'image_to_video'] = 'text_to_image'
    quality: Literal['fast', 'standard', 'detailed'] | None = None
    duration_seconds: Literal[3, 5] = 3
    input_image: str | None = Field(default=None, max_length=14 * 1024 * 1024)
    prompt: str = Field(min_length=1, max_length=3000)
    width: int = Field(default=1024, ge=256, le=1536)
    height: int = Field(default=1024, ge=256, le=1536)
    steps: int = Field(default=8, ge=1, le=50)
    seed: int | None = Field(default=None, ge=0, le=9007199254740991)

    @model_validator(mode='after')
    def validate_mode(self):
        if self.quality:
            presets = {'text_to_image': {'fast': 6, 'standard': 8, 'detailed': 12},
                       'image_to_video': {'fast': 20, 'standard': 35, 'detailed': 45}}
            self.steps = presets[self.mode][self.quality]
        if self.mode == 'text_to_image':
            if self.width < 512 or self.height < 512 or self.width % 64 or self.height % 64 or self.steps > 30:
                raise ValueError('图片尺寸须为 64 的倍数且不小于 512，步数最多 30')
            if self.input_image:
                raise ValueError('文生图不需要上传图片')
        elif (self.width, self.height) != (832, 480) or not self.input_image:
            raise ValueError('图生视频需要首帧图片，当前工作流输出为 832 × 480')
        return self

    @field_validator('prompt')
    @classmethod
    def not_blank(cls, value):
        if not value.strip():
            raise ValueError('请填写画面描述')
        return value.strip()


def normalize_input(value):
    try:
        raw = base64.b64decode(value, validate=True)
        if len(raw) > 10 * 1024 * 1024:
            raise ValueError('文件过大')
        with Image.open(io.BytesIO(raw)) as image:
            if image.format not in {'PNG', 'JPEG', 'WEBP'} or image.width * image.height > 16000000:
                raise ValueError('图片格式或尺寸不支持')
            image.load()
            image = ImageOps.exif_transpose(image).convert('RGB')
            image.thumbnail((2048, 2048))
            output = io.BytesIO()
            image.save(output, format='PNG')
            return output.getvalue()
    except (ValueError, binascii.Error, OSError, UnidentifiedImageError, Image.DecompressionBombError):
        raise HTTPException(422, '请上传有效 PNG、JPEG 或 WebP 图片，文件不超过 10 MB、像素不超过 1600 万')

@app.post('/api/jobs', status_code=202)
async def generate(body: Generate, request: Request):
    user = current_user(request)
    job_id = str(body.request_id)
    with DB() as db:
        # Serialize submissions for this user, including multiple tabs.
        db.scalar(select(User).where(User.id == user.id).with_for_update())
        existing = db.get(Job, job_id)
        if existing:
            if existing.user_id != user.id:
                raise HTTPException(409, '请求编号冲突，请重试')
            return serialize(existing)
        active = db.scalar(select(func.count()).select_from(Job).where(Job.user_id == user.id,
                              Job.status.not_in(generator.TERMINAL)))
        if active >= 2:
            raise HTTPException(429, '已有两个任务正在生成，请稍后再试')
        input_bytes = normalize_input(body.input_image) if body.mode == 'image_to_video' else None
        if input_bytes:
            folder = generator.STORAGE / job_id
            folder.mkdir(parents=True, exist_ok=True)
            (folder / 'input.png').write_bytes(input_bytes)
        job = Job(frames=body.duration_seconds * 16 + 1, mode=body.mode, input_image='input.png' if input_bytes else None, id=job_id, user_id=user.id, prompt=body.prompt, width=body.width,
                  height=body.height, seed=str(body.seed if body.seed is not None else secrets.randbelow(2**53)),
                  steps=body.steps, client_id=str(uuid.uuid4()))
        db.add(job)
        db.commit()
        result = serialize(job)
    generator.start_job(job_id)
    return result

@app.get('/api/jobs')
def history(request: Request, page: int = 1, trash: bool = False):
    user = current_user(request)
    if page < 1 or page > 100000:
        raise HTTPException(422, '页码无效')
    with DB() as db:
        condition = (Job.user_id == user.id) & (Job.deleted_at.is_not(None) if trash else Job.deleted_at.is_(None))
        total = db.scalar(select(func.count()).select_from(Job).where(condition))
        page = min(page, max(1, (total + 11) // 12))
        jobs = db.scalars(select(Job).where(condition).order_by(Job.created_at.desc(), Job.id.desc()).offset((page - 1) * 12).limit(12))
        return {'items': [serialize(job) for job in jobs], 'total': total, 'page': page}


def editable_job(db, job_id, user_id):
    job = db.scalar(select(Job).where(Job.id == job_id, Job.user_id == user_id).with_for_update())
    if job is None:
        raise HTTPException(404, '作品不存在')
    if job.status not in generator.TERMINAL:
        raise HTTPException(409, '生成中的任务暂不能删除，请等待任务结束')
    return job

@app.delete('/api/jobs/{job_id}')
def remove_job(job_id: str, request: Request, permanent: bool = False):
    user = current_user(request)
    with DB() as db:
        job = editable_job(db, job_id, user.id)
        if not permanent:
            job.deleted_at = job.deleted_at or now()
            db.commit()
            return {'ok': True, 'deleted_at': job.deleted_at.isoformat() + 'Z'}
        if job.deleted_at is None:
            raise HTTPException(409, '请先将作品移入回收站')
        # Only unlink recorded files inside this specific UUID directory.
        storage = generator.STORAGE.resolve()
        folder = (storage / str(uuid.UUID(job.id))).resolve()
        if not folder.is_relative_to(storage) or folder == storage:
            raise HTTPException(409, '图片存储路径异常，未执行删除')
        paths = []
        stored_files = list(job.images) + ([{'name': job.input_image}] if job.input_image else [])
        for item in stored_files:
            path = (folder / item['name']).resolve()
            if path.parent != folder:
                raise HTTPException(409, '图片存储路径异常，未执行删除')
            paths.append(path)
        try:
            for path in paths:
                path.unlink(missing_ok=True)
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
        except OSError:
            raise HTTPException(503, '图片文件暂时无法删除，请稍后重试')
        db.delete(job)
        db.commit()
        return {'ok': True}

@app.post('/api/jobs/{job_id}/restore')
def restore_job(job_id: str, request: Request):
    user = current_user(request)
    with DB() as db:
        job = editable_job(db, job_id, user.id)
        job.deleted_at = None
        db.commit()
        return serialize(job)


@app.post('/api/jobs/{job_id}/cancel')
async def cancel_generation(job_id: str, request: Request):
    user = current_user(request)
    with DB() as db:
        job = db.scalar(select(Job).where(Job.id == job_id, Job.user_id == user.id).with_for_update())
        if not job:
            raise HTTPException(404, '任务不存在')
        if job.status in generator.TERMINAL:
            return serialize(job)
        job.cancel_requested = True
        job.message = '正在请求终止，请稍候'
        db.commit()
        result = serialize(job)
    generator.start_job(job_id)
    return result

@app.get('/api/jobs/{job_id}')
def detail(job_id: str, request: Request):
    user = current_user(request)
    with DB() as db:
        return serialize(owned_job(db, job_id, user.id))

@app.get('/api/jobs/{job_id}/input')
def input_image(job_id: str, request: Request):
    user = current_user(request)
    with DB() as db:
        job = owned_job(db, job_id, user.id)
        if not job.input_image:
            raise HTTPException(404, '首帧图片不存在')
        path = (generator.STORAGE / job.id / job.input_image).resolve()
    if not path.is_relative_to(generator.STORAGE.resolve()) or not path.is_file():
        raise HTTPException(404, '首帧图片不存在')
    return FileResponse(path, media_type='image/png')

@app.get('/api/jobs/{job_id}/images/{index}')
def image(job_id: str, index: int, request: Request, download: bool = False):
    user = current_user(request)
    with DB() as db:
        job = owned_job(db, job_id, user.id)
        if job.status != 'completed' or index < 0 or index >= len(job.images):
            raise HTTPException(404, '图片不存在')
        name = job.images[index]['name']
    path = (generator.STORAGE / job.id / name).resolve()
    if not path.is_relative_to(generator.STORAGE.resolve()) or not path.is_file():
        raise HTTPException(404, '图片文件不存在，请检查存储目录')
    return FileResponse(path, filename=f'灵元造境 AI-{job.id[:8]}-{name}' if download else None,
                        content_disposition_type='attachment' if download else 'inline')

@app.websocket('/api/jobs/{job_id}/ws')
async def progress(socket: WebSocket, job_id: str):
    if socket.headers.get('origin') not in allowed_origins():
        await socket.close(code=4403)
        return
    try:
        user = user_from_token(socket.cookies.get(COOKIE))
        with DB() as db:
            owned_job(db, job_id, user.id)
    except (HTTPException, SQLAlchemyError):
        await socket.close(code=4401)
        return
    await socket.accept()
    try:
        while True:
            user_from_token(socket.cookies.get(COOKIE))
            with DB() as db:
                job = owned_job(db, job_id, user.id)
                result = serialize(job)
            await socket.send_json(result)
            if result['status'] in generator.TERMINAL:
                await socket.close(code=1000)
                break
            await asyncio.sleep(1)
    except WebSocketDisconnect:
        pass
    except HTTPException:
        await socket.close(code=4401)
    except (SQLAlchemyError, RuntimeError):
        try:
            await socket.close(code=1011)
        except RuntimeError:
            pass

app.mount('/', StaticFiles(directory=ROOT / 'frontend', html=True), name='frontend')
