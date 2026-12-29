# 接口入口：浏览器请求 → guards 校验 → 登录与归属检查 → 数据库/生成服务 → JSON 响应。
# 学习提示：路由函数接收请求，业务函数处理规则，db.py 负责数据结构；三者不要混为一层。
# 异步任务与等待工具：网络等待时可以让其他任务继续执行，不代表 CPU 代码自动并行。
import asyncio
import base64
import binascii
import io
from PIL import Image, ImageOps, UnidentifiedImageError
import hashlib
import hmac
import logging
# 读取环境变量及系统信息；环境配置属于后端，不写进网页。
import os
import re
# 安全随机数，适合密码盐和会话 token；不要用普通 random 生成登录凭证。
import secrets
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Literal
# HTTP 客户端，用来请求 Groq、ComfyUI 或状态接口；异步路由里优先使用 AsyncClient。
import httpx
from fastapi import FastAPI, Request, Response, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select, func, delete, inspect
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from .db import Base, engine, DB, User, Session, LoginRecord, Profile, CheckIn, Job, ROOT, now, serialize
from . import generator, profiles, assistant, vector_store, model_settings
from .login_history import client_ip, location_for, device_for

log = logging.getLogger(__name__)
ORIGINS = set(os.getenv('APP_ORIGINS', 'http://127.0.0.1:8008,http://localhost:8008').split(','))
PUBLIC_ORIGIN_FILE = ROOT / '.runtime/share-origin.txt'

# 合并固定可信来源和当前临时分享域名；严格检查临时域名格式，文件缺失时保留固定配置。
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

# 随机盐让相同密码产生不同哈希，scrypt 增加离线猜密码成本；盐与哈希一起存储。
# 对比案例：SHA-256 适合随机 token 摘要，不适合直接保存人类密码；不要改成普通 sha256(password)。
def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
    return salt + ':' + digest

# 提取保存的盐重新计算哈希，并用 compare_digest 减少比较过程中的时序信息泄露。
def verify_password(password, encoded):
    return hmac.compare_digest(hash_password(password, encoded.split(':')[0]), encoded)

# 会话 token 本身是高熵随机值，这里保存摘要，避免数据库直接保存可用的登录凭证。
def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()

# 从 Cookie token 查会话，检查过期时间后读取用户；缺失和过期均返回 401。
def user_from_token(token):
    if not token:
        raise HTTPException(401, '请先登录')
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        session = db.get(Session, token_hash(token))
        if session is None or session.expires_at <= now():
            raise HTTPException(401, '登录已过期，请重新登录')
        return db.get(User, session.user_id)

# HTTP 路由的统一登录检查入口；客户端不能通过请求中的 user_id 指定自己是谁。
def current_user(request):
    return user_from_token(request.cookies.get(COOKIE))

# 同时校验任务存在和用户归属，不属于当前用户时同样返回 404，避免透露他人任务是否存在。
def owned_job(db, job_id, user_id):
    job = db.get(Job, job_id)
    if job is None or job.user_id != user_id:
        raise HTTPException(404, '作品不存在')
    return job

# 按连接 IP 维护一分钟滑动窗口，限制登录尝试；monotonic 用于计时，不受系统校时影响。
def limit_auth(request):
    key = request.client.host if request.client else 'unknown'
    # 单调时钟只用于计算经过多久；展示登录时间则使用 UTC 日期时间，二者用途不同。
    stamp = time.monotonic()
    if len(attempts) > 10000:
        for old_key in list(attempts):
            if not attempts[old_key] or attempts[old_key][-1] < stamp - 60:
                attempts.pop(old_key, None)
    bucket = attempts[key]
    # and 短路求值：队列为空时不访问第 0 项，防止 IndexError；只清理窗口外记录。
    while bucket and bucket[0] < stamp - 60:
        # deque 从左端移除最早时间，适合滑动窗口；普通列表 pop(0) 需要搬移后续元素。
        bucket.popleft()
    if len(bucket) >= 15:
        raise HTTPException(429, '尝试过于频繁，请一分钟后再试')
    # 记录本次尝试时间；即使外部调用失败，这次尝试也会计入限流窗口。
    bucket.append(stamp)

# FastAPI 启动时建表、补充字段、清理过期会话并恢复任务；yield 之后是关闭服务时的清理。
# 对比案例：当前为小项目的增量迁移；多人维护数据库结构时可改用版本化迁移工具管理升级和回滚。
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
        # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
        with DB() as db:
            db.execute(delete(Session).where(Session.expires_at < now()))
            active = db.scalars(select(Job).where(Job.status.not_in(generator.TERMINAL))).all()
            for job in active:
                if job.status == 'submitting' and not job.prompt_id:
                    job.status = 'failed'
                    job.message = '服务在提交期间重启，任务状态不明；请检查 ComfyUI 队列后再重试。'
                    job.completed_at = now()
            # 提交当前事务，改动才真正持久保存；后续抛异常不会自动撤销这次已提交的数据。
            db.commit()
            for job in active:
                if job.status not in generator.TERMINAL:
                    generator.start_job(job.id)
        app.state.db_ready = True
    except SQLAlchemyError:
        log.error('MySQL unavailable. Configure .env, initialize the database and restart.')
    # 异步上下文管理器在此交出控制权；服务关闭后从下一行继续执行清理。
    yield
    pending = list(generator.tasks.values())
    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)
    engine.dispose()

app = FastAPI(
    title='灵元造境 AI · 图像与视频创作平台',
    description='支持文生图、图生视频，以及内置智能创作助手（RAG 向量检索与 Groq Function Calling，写操作须用户确认后执行）。',
    lifespan=lifespan,
)

# HTTP 中间件：写操作验证来源和 JSON 类型，响应统一添加安全头与缓存策略。
# 注意：这里只用 Content-Length 做提前检查；它不是完整的流式请求体大小限制。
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

# 统一把数据库异常转换为 503；日志只记录异常类型，响应不暴露 SQL、连接信息或密码。
@app.exception_handler(SQLAlchemyError)
async def database_error(request, exc):
    log.error('Database request failed: %s', type(exc).__name__)
    return JSONResponse({'detail': '数据库暂时不可用，请稍后重试'}, 503)

# 注册和登录的请求结构；Pydantic 在路由执行前检查用户名格式、密码长度及保持登录选项。
class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=32, pattern=r'^[a-zA-Z0-9_]+$')
    password: str = Field(min_length=8, max_length=128)
    remember_me: bool = False

# 创建新会话、签到并记录成功登录，最后设置 HttpOnly Cookie；保持登录时有效期为七天。
def login_response(response, user, db, request, remember_me=False):
    # 生成适合放入 Cookie 的高熵随机凭证；这里的 32 是随机字节数，不是最终字符串长度。
    token = secrets.token_urlsafe(32)
    # 三元表达式按保持登录选项选择七天或十二小时，服务器过期检查始终生效。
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

    # 提交当前事务，改动才真正持久保存；后续抛异常不会自动撤销这次已提交的数据。
    db.commit()
    # HttpOnly 阻止页面脚本读取凭证；Secure 要求 HTTPS，SameSite 限制跨站携带。
    # 这些属性各有作用，不能只设置其中一个就省略后端来源检查。
    response.set_cookie(COOKIE, token, httponly=True, secure=os.getenv('COOKIE_SECURE') == '1' or request.url.scheme == 'https',
                        samesite='strict', max_age=604800 if remember_me else None, path='/')
    return {'id': user.id, 'username': user.username, 'remember_me': remember_me, 'expires_at': expires_at.isoformat() + 'Z'}

# 注册时哈希密码，flush 提前触发唯一约束检查；用户名冲突回滚后返回 409。
@app.post('/api/auth/register', status_code=201)
def register(body: Credentials, request: Request, response: Response):
    limit_auth(request)
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        user = User(username=body.username.lower(), password_hash=hash_password(body.password))
        db.add(user)
        try:
            # 把待写操作送到数据库以获得主键或触发约束检查；flush 不是 commit，仍可回滚。
            db.flush()
        except IntegrityError:
            # 撤销本事务尚未提交的修改，并恢复会话可用状态。
            db.rollback()
            raise HTTPException(409, '这个用户名已被使用')
        return login_response(response, user, db, request, body.remember_me)

# 锁住用户行以串行处理签到；用户不存在时也执行密码哈希比较，降低用户名探测的时序差异。
@app.post('/api/auth/login')
def login(body: Credentials, request: Request, response: Response):
    limit_auth(request)
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        # SELECT FOR UPDATE 锁定选中的行直到事务结束，防止同一用户的并发写入互相覆盖。
        user = db.scalar(select(User).where(User.username == body.username.lower()).with_for_update())
        # 为不存在的用户构造同格式摘要，让验证流程仍做一次 scrypt 运算。
        dummy = '00' * 16 + ':' + '00' * 64
        valid = verify_password(body.password, user.password_hash if user else dummy)
        if not user or not valid:
            raise HTTPException(401, '用户名或密码不正确')
        return login_response(response, user, db, request, body.remember_me)


# 修改密码的数据结构；字段长度在这里验证，两次新密码是否一致在路由中验证。
class PasswordChange(BaseModel):
    current_password: str = Field(min_length=8, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)
    confirm_password: str = Field(min_length=8, max_length=128)

# 核对原密码后修改哈希，撤销该用户全部会话；修改成功后所有设备都需要重新登录。
@app.post('/api/auth/password')
def change_password(body: PasswordChange, request: Request, response: Response):
    limit_auth(request)
    user = current_user(request)
    if body.new_password != body.confirm_password:
        raise HTTPException(422, '两次输入的新密码不一致')
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        # SELECT FOR UPDATE 锁定选中的行直到事务结束，防止同一用户的并发写入互相覆盖。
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
        # 提交当前事务，改动才真正持久保存；后续抛异常不会自动撤销这次已提交的数据。
        db.commit()
    response.delete_cookie(COOKIE, path='/')
    return {'ok': True}

# 仅查询当前用户的登录流水，每页 10 条，按时间及 ID 倒序保证稳定排序。
@app.get('/api/auth/login-history')
def login_history(request: Request, page: int = 1):
    user = current_user(request)
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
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

# 同时删除服务器会话和浏览器 Cookie；只清 Cookie 会让泄露的旧 token 继续有效。
@app.post('/api/auth/logout')
def logout(request: Request, response: Response):
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        db.execute(delete(Session).where(Session.token_hash == token_hash(request.cookies.get(COOKIE, ''))))
        # 提交当前事务，改动才真正持久保存；后续抛异常不会自动撤销这次已提交的数据。
        db.commit()
    response.delete_cookie(COOKIE, path='/')
    return {'ok': True}

# 返回当前登录用户的公开身份，让刷新后的页面恢复头像昵称；不返回密码哈希。
@app.get('/api/auth/me')
def me(request: Request):
    user = current_user(request)
    return {'id': user.id, 'username': user.username}

# 读取最近 31 条签到流水，再交给 profiles 模块计算资料页展示字段。
def profile_payload(db, profile, username, gained=0):
    records = db.scalars(select(CheckIn).where(CheckIn.user_id == profile.user_id)
                        .order_by(CheckIn.day.desc()).limit(31)).all()
    return profiles.serialize_profile(profile, username, records, gained)

# 先认证再锁用户行，锁拿到后复核会话，避免等待锁期间密码修改导致会话失效却继续写入。
def locked_profile_user(db, request):
    user = current_user(request)
    # SELECT FOR UPDATE 锁定选中的行直到事务结束，防止同一用户的并发写入互相覆盖。
    locked = db.scalar(select(User).where(User.id == user.id).with_for_update())
    session = db.get(Session, token_hash(request.cookies.get(COOKIE, '')))
    if not session or session.expires_at <= now():
        raise HTTPException(401, '登录已失效，请重新登录')
    return locked

# 读取或补建当前用户资料；由于可能补建，因此最后需要提交事务。
@app.get('/api/profile')
def get_my_profile(request: Request):
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        user = locked_profile_user(db, request)
        profile = profiles.get_profile(db, user.id)
        result = profile_payload(db, profile, user.username)
        # 提交当前事务，改动才真正持久保存；后续抛异常不会自动撤销这次已提交的数据。
        db.commit()
        return result

# 持有用户锁时执行每日奖励，保证多标签页同时签到也不会重复加经验。
@app.post('/api/profile/checkin')
def daily_checkin(request: Request):
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        user = locked_profile_user(db, request)
        profile, gained = profiles.award_daily(db, user.id)
        # 把待写操作送到数据库以获得主键或触发约束检查；flush 不是 commit，仍可回滚。
        db.flush()
        result = profile_payload(db, profile, user.username, gained)
        # 提交当前事务，改动才真正持久保存；后续抛异常不会自动撤销这次已提交的数据。
        db.commit()
        return result

# 资料修改白名单；性别仅接受列出的枚举值，头像数据和移除头像标志由路由检查互斥。
class ProfileChanges(BaseModel):
    model_config = {'extra': 'forbid'}
    gender: Literal['private', 'male', 'female', 'other', 'walmart_bag', 'helicopter']
    avatar: str | None = Field(default=None, max_length=2800000)
    remove_avatar: bool = False

# 先校验并标准化头像，再锁用户记录写入；更新头像版本号使前端能识别新图片。
@app.post('/api/profile')
def save_profile(body: ProfileChanges, request: Request):
    current_user(request)
    if body.avatar is not None and body.remove_avatar:
        raise HTTPException(422, '请选择上传头像或移除头像')
    image = profiles.normalize_avatar(body.avatar) if body.avatar is not None else None
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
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
        # 提交当前事务，改动才真正持久保存；后续抛异常不会自动撤销这次已提交的数据。
        db.commit()
        return result

# 登录校验后只读取本人头像，以 JPEG 响应；真实图片内容不放到公开静态目录。
@app.get('/api/profile/avatar')
def profile_avatar(request: Request):
    user = current_user(request)
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        # 按主键读取资料；返回 None 表示没有这条记录，不是数据库连接失败。
        profile = db.get(Profile, user.id)
        if profile is None or not profile.avatar:
            raise HTTPException(404, '尚未设置头像')
        return Response(content=profile.avatar, media_type='image/jpeg')

# 分别探测 MySQL 与 ComfyUI 连通性；返回 true 不代表模型节点齐全，也不代表显存足够。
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

# 生成请求的校验结构：约束 UUID、模式、尺寸、步数、随机种子和首帧大小。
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

    # 把“快速/标准/细致”转换为模式对应的步数，再校验图像与视频各自约束。
    # 对比案例：一个用户选项可映射多个后端参数；以后可将预设值改成含 steps、frames、尺寸的字典，但仍要后端校验。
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

    # 去除输入首尾空白并拒绝纯空白；min_length 只能检查长度，不能代替内容检查。
    @field_validator('prompt')
    @classmethod
    def not_blank(cls, value):
        if not value.strip():
            raise ValueError('请填写画面描述')
        return value.strip()


# 校验首帧的真实图片格式和像素数量，修正方向、缩小超大图片并重新编码为 PNG。
def normalize_input(value):
    try:
        # validate=True 拒绝非 Base64 字符；Base64 只是编码，不是加密，仍需 HTTPS 保护传输。
        raw = base64.b64decode(value, validate=True)
        if len(raw) > 10 * 1024 * 1024:
            raise ValueError('文件过大')
        with Image.open(io.BytesIO(raw)) as image:
            if image.format not in {'PNG', 'JPEG', 'WEBP'} or image.width * image.height > 16000000:
                raise ValueError('图片格式或尺寸不支持')
            image.load()
            image = ImageOps.exif_transpose(image).convert('RGB')
            # 原地等比例缩小到边界内，不放大较小图片；与直接 resize 到固定宽高不同，不拉伸画面。
            image.thumbnail((2048, 2048))
            output = io.BytesIO()
            image.save(output, format='PNG')
            return output.getvalue()
    except (ValueError, binascii.Error, OSError, UnidentifiedImageError, Image.DecompressionBombError):
        raise HTTPException(422, '请上传有效 PNG、JPEG 或 WebP 图片，文件不超过 10 MB、像素不超过 1600 万')

# 以请求 UUID 实现重复提交识别，按用户限制活跃任务数，先提交数据库记录，再启动后台任务。
# 抽成独立内部函数供 /api/jobs 与智能助手确认接口共用，保证行锁、并发上限与幂等规则只有一份实现。
def create_job_for_user(user, body: Generate):
    job_id = str(body.request_id)
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        # Serialize submissions for this user, including multiple tabs.
        # SELECT FOR UPDATE 锁定选中的行直到事务结束，防止同一用户的并发写入互相覆盖。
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
        # 秒数按固定 16 fps 换算并加一帧，适配当前视频工作流；seed 为 None 才生成随机种子，0 是合法种子。
        job = Job(frames=body.duration_seconds * 16 + 1, mode=body.mode, input_image='input.png' if input_bytes else None, id=job_id, user_id=user.id, prompt=body.prompt, width=body.width,
                  height=body.height, seed=str(body.seed if body.seed is not None else secrets.randbelow(2**53)),
                  steps=body.steps, client_id=str(uuid.uuid4()))
        db.add(job)
        # 提交当前事务，改动才真正持久保存；后续抛异常不会自动撤销这次已提交的数据。
        db.commit()
        result = serialize(job)
    generator.start_job(job_id)
    return result

@app.post('/api/jobs', status_code=202)
async def generate(body: Generate, request: Request):
    user = current_user(request)
    return create_job_for_user(user, body)

# 根据 trash 选择正常作品或回收站；所有查询都附带当前用户条件，每页 12 条。
@app.get('/api/jobs')
def history(request: Request, page: int = 1, trash: bool = False):
    user = current_user(request)
    if page < 1 or page > 100000:
        raise HTTPException(422, '页码无效')
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        # SQLAlchemy 的 & 组合 SQL 条件；不能用 Python 的 and 直接替代数据库表达式组合。
        condition = (Job.user_id == user.id) & (Job.deleted_at.is_not(None) if trash else Job.deleted_at.is_(None))
        total = db.scalar(select(func.count()).select_from(Job).where(condition))
        page = min(page, max(1, (total + 11) // 12))
        jobs = db.scalars(select(Job).where(condition).order_by(Job.created_at.desc(), Job.id.desc()).offset((page - 1) * 12).limit(12))
        return {'items': [serialize(job) for job in jobs], 'total': total, 'page': page}


# 获取本人任务并锁行，仅允许修改已结束任务的删除状态，防止删除正在写入的输出。
def editable_job(db, job_id, user_id):
    # SELECT FOR UPDATE 锁定选中的行直到事务结束，防止同一用户的并发写入互相覆盖。
    job = db.scalar(select(Job).where(Job.id == job_id, Job.user_id == user_id).with_for_update())
    if job is None:
        raise HTTPException(404, '作品不存在')
    if job.status not in generator.TERMINAL:
        raise HTTPException(409, '生成中的任务暂不能删除，请等待任务结束')
    return job

# 默认只标记 deleted_at；永久删除要求先进入回收站，并逐个校验文件位于任务目录内。
@app.delete('/api/jobs/{job_id}')
def remove_job(job_id: str, request: Request, permanent: bool = False):
    user = current_user(request)
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        job = editable_job(db, job_id, user.id)
        if not permanent:
            job.deleted_at = job.deleted_at or now()
            # 提交当前事务，改动才真正持久保存；后续抛异常不会自动撤销这次已提交的数据。
            db.commit()
            payload = {'ok': True, 'deleted_at': job.deleted_at.isoformat() + 'Z'}
            vector_store.safe_remove(job.id)
            return payload
        if job.deleted_at is None:
            raise HTTPException(409, '请先将作品移入回收站')
        # Only unlink recorded files inside this specific UUID directory.
        storage = generator.STORAGE.resolve()
        # 先验证任务 ID 是 UUID，再解析绝对路径；后续还检查路径确实留在 storage 内。
        folder = (storage / str(uuid.UUID(job.id))).resolve()
        if not folder.is_relative_to(storage) or folder == storage:
            raise HTTPException(409, '图片存储路径异常，未执行删除')
        paths = []
        stored_files = list(job.images) + ([{'name': job.input_image}] if job.input_image else [])
        for item in stored_files:
            path = (folder / item['name']).resolve()
            # 永久删除只允许任务目录的直接子文件，阻止记录中的异常路径指向其他目录。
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
        removed_id = str(job.id)
        db.delete(job)
        # 提交当前事务，改动才真正持久保存；后续抛异常不会自动撤销这次已提交的数据。
        db.commit()
        vector_store.safe_remove(removed_id)
        return {'ok': True}

# 恢复就是清空软删除时间，不重新执行生成，也不复制图片。
@app.post('/api/jobs/{job_id}/restore')
def restore_job(job_id: str, request: Request):
    user = current_user(request)
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        job = editable_job(db, job_id, user.id)
        job.deleted_at = None
        # 提交当前事务，改动才真正持久保存；后续抛异常不会自动撤销这次已提交的数据。
        db.commit()
        result = serialize(job)
        vector_store.safe_upsert(job.id)
        return result


# 记录取消意愿并确保后台处理运行；是否真正终止由 generator 核验后更新。
@app.post('/api/jobs/{job_id}/cancel')
async def cancel_generation(job_id: str, request: Request):
    user = current_user(request)
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        # SELECT FOR UPDATE 锁定选中的行直到事务结束，防止同一用户的并发写入互相覆盖。
        job = db.scalar(select(Job).where(Job.id == job_id, Job.user_id == user.id).with_for_update())
        if not job:
            raise HTTPException(404, '任务不存在')
        if job.status in generator.TERMINAL:
            return serialize(job)
        job.cancel_requested = True
        job.message = '正在请求终止，请稍候'
        # 提交当前事务，改动才真正持久保存；后续抛异常不会自动撤销这次已提交的数据。
        db.commit()
        result = serialize(job)
    generator.start_job(job_id)
    return result

# 认证后返回本人指定任务的展示字段，供 HTTP 轮询和详情读取使用。
@app.get('/api/jobs/{job_id}')
def detail(job_id: str, request: Request):
    user = current_user(request)
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        return serialize(owned_job(db, job_id, user.id))

# 在用户归属检查和目录边界检查都通过后，返回历史任务的首帧图片。
@app.get('/api/jobs/{job_id}/input')
def input_image(job_id: str, request: Request):
    user = current_user(request)
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
    with DB() as db:
        job = owned_job(db, job_id, user.id)
        if not job.input_image:
            raise HTTPException(404, '首帧图片不存在')
        path = (generator.STORAGE / job.id / job.input_image).resolve()
    if not path.is_relative_to(generator.STORAGE.resolve()) or not path.is_file():
        raise HTTPException(404, '首帧图片不存在')
    return FileResponse(path, media_type='image/png')

# 根据已记录的索引读取图片或视频；download 决定浏览器预览还是附件下载。
@app.get('/api/jobs/{job_id}/images/{index}')
def image(job_id: str, index: int, request: Request, download: bool = False):
    user = current_user(request)
    # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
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

# WebSocket 握手检查来源与登录，每秒从数据库推送任务状态，并持续复核会话。
@app.websocket('/api/jobs/{job_id}/ws')
async def progress(socket: WebSocket, job_id: str):
    if socket.headers.get('origin') not in allowed_origins():
        await socket.close(code=4403)
        return
    try:
        user = user_from_token(socket.cookies.get(COOKIE))
        # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
        with DB() as db:
            owned_job(db, job_id, user.id)
    except (HTTPException, SQLAlchemyError):
        await socket.close(code=4401)
        return
    await socket.accept()
    try:
        while True:
            user_from_token(socket.cookies.get(COOKIE))
            # 为这段操作创建数据库会话，离开 with 时关闭；成功写入仍需显式 commit。
            with DB() as db:
                job = owned_job(db, job_id, user.id)
                result = serialize(job)
            # 推送经过白名单序列化的 JSON，不发送数据库对象及内部英文提示词。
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

# 智能创作助手：接口必须注册在静态文件根挂载之前。只读工具由模型循环自动调用；写操作经确认接口落库。
class AssistantTurn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    role: Literal['user', 'assistant']
    content: str = Field(min_length=1, max_length=500)


class AssistantChatRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    message: str = Field(min_length=1, max_length=1000)
    history: list[AssistantTurn] = Field(default_factory=list, max_length=6)
    provider: str = Field(default='auto', pattern=r'^(auto|groq|backup|custom-[0-9a-f]{32})$')

    @field_validator('message')
    @classmethod
    def not_blank_message(cls, value):
        value = value.strip()
        if not value:
            raise ValueError('请输入想问创作助手的内容')
        return value


class AssistantConfirmRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    proposal_id: str = Field(min_length=32, max_length=36)
    approved: bool = True


@app.get('/api/assistant/status')
def assistant_status(request: Request):
    user = current_user(request)
    return assistant.status(user.id)


@app.get('/api/assistant/models')
def assistant_models(request: Request):
    user = current_user(request)
    return {'enabled': model_settings.enabled(), 'models': model_settings.list_models(user.id)}


def model_admin(request):
    user = current_user(request)
    limit_auth(request)
    model_settings.authorize(request.headers.get('x-model-admin-token', ''))
    return user


async def model_json(request):
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError()
        return body
    except ValueError:
        raise HTTPException(422, '无效的模型配置')


@app.post('/api/assistant/models')
async def create_assistant_model(request: Request):
    user = model_admin(request)
    return model_settings.save(user.id, await model_json(request))


@app.put('/api/assistant/models/{model_id}')
async def update_assistant_model(model_id: str, request: Request):
    user = model_admin(request)
    return model_settings.save(user.id, await model_json(request), model_id)


@app.delete('/api/assistant/models/{model_id}')
def delete_assistant_model(model_id: str, request: Request):
    user = model_admin(request)
    model_settings.remove(user.id, model_id)
    return {'ok': True}


@app.post('/api/assistant/models/{model_id}/test')
async def test_assistant_model(model_id: str, request: Request):
    user = model_admin(request)
    return await model_settings.test_connection(user.id, model_id)


@app.post('/api/assistant/chat')
async def assistant_chat(body: AssistantChatRequest, request: Request):
    user = current_user(request)
    return await assistant.chat(user.id, body.message, [turn.model_dump() for turn in body.history], body.provider)


@app.post('/api/assistant/confirm')
async def assistant_confirm(body: AssistantConfirmRequest, request: Request):
    user = current_user(request)
    proposal = assistant.get_proposal(user.id, body.proposal_id)
    if not body.approved:
        return {'ok': True, 'approved': False}
    # 用 proposal_id 推导确定性的 request_id：重复点击确认或并发重放都会命中原任务的幂等逻辑。
    request_id = uuid.uuid5(uuid.NAMESPACE_URL, str(proposal['proposal_id']))
    gen_body = Generate(request_id=request_id, mode='text_to_image', **proposal['body'])
    job = create_job_for_user(user, gen_body)
    return {'ok': True, 'approved': True, 'job': job}

# 最后挂载前端静态文件；放在 API 路由之后，避免根路径挂载抢先匹配接口。
app.mount('/', StaticFiles(directory=ROOT / 'frontend', html=True), name='frontend')
