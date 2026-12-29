"""Account-scoped custom assistant models; only trusted installation operators may configure endpoints."""
import base64
import hashlib
import hmac
import os
import uuid
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select

from .db import DB, User, AssistantModel

MAX_MODELS = 4


def enabled():
    return len(os.getenv('LLM_MODEL_ADMIN_TOKEN', '').strip()) >= 32


def authorize(token):
    if not enabled():
        raise HTTPException(503, '请先在服务端启用网页模型管理')
    expected = os.getenv('LLM_MODEL_ADMIN_TOKEN', '').strip()
    if not hmac.compare_digest(token.encode(), expected.encode()):
        raise HTTPException(403, '模型管理授权码不正确')


def cipher():
    token = os.environ['LLM_MODEL_ADMIN_TOKEN'].strip().encode()
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b'lingyuan-model-v1:' + token).digest()))


class ModelInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=80)
    base_url: str = Field(min_length=1, max_length=500)
    model: str = Field(min_length=1, max_length=180)
    api_key: str = Field(default='', max_length=2048, repr=False)
    priority: int = Field(default=10, ge=1, le=100)
    enabled: bool = True


def validate(raw):
    try:
        body = ModelInput.model_validate(raw)
        base = body.base_url.rstrip('/')
        url = urlsplit(base)
        if (not url.hostname or url.username or url.password or url.query or url.fragment or
                any(c.isspace() or ord(c) < 32 for c in base) or '\\' in base or
                base.endswith('/chat/completions') or
                not (url.scheme == 'https' or (url.scheme == 'http' and
                     url.hostname in ('localhost', '127.0.0.1', '::1')))):
            raise ValueError()
        _ = url.port
        if any(ord(c) < 32 or ord(c) > 126 for c in body.api_key):
            raise ValueError()
        return body, base
    except (ValidationError, ValueError):
        raise HTTPException(422, '模型参数无效：使用 HTTPS Base URL（本机可用 HTTP），不含 /chat/completions；检查名称、模型 ID、优先级及 Key')


def public(row):
    return {'id': row.id, 'name': row.name, 'base_url': row.base_url,
            'model': row.model, 'priority': row.priority, 'enabled': row.enabled,
            'has_key': bool(row.encrypted_key)}


def list_models(user_id):
    if not enabled():
        return []
    with DB() as db:
        rows = db.scalars(select(AssistantModel).where(AssistantModel.user_id == user_id)
                          .order_by(AssistantModel.priority, AssistantModel.id)).all()
        return [public(row) for row in rows]


def owned(db, user_id, model_id):
    row = db.get(AssistantModel, model_id)
    if row is None or row.user_id != user_id:
        raise HTTPException(404, '自定义模型不存在')
    return row


def save(user_id, raw, model_id=None):
    body, base = validate(raw)
    with DB() as db:
        # Serialize writes per account, including the model-count check.
        db.execute(select(User.id).where(User.id == user_id).with_for_update()).scalar_one()
        if model_id:
            row = owned(db, user_id, model_id)
            if base != row.base_url and not body.api_key:
                raise HTTPException(422, '修改 API 地址时必须重新输入 Key，避免旧 Key 被发送到其他地址')
        else:
            rows = db.scalars(select(AssistantModel.id).where(AssistantModel.user_id == user_id)).all()
            if len(rows) >= MAX_MODELS:
                raise HTTPException(409, '最多保存 4 个自定义模型')
            if not body.api_key:
                raise HTTPException(422, '请输入 API Key（无需认证的本地模型可填写 local）')
            row = AssistantModel(id='custom-' + uuid.uuid4().hex, user_id=user_id)
            db.add(row)
        if body.api_key:
            row.encrypted_key = cipher().encrypt(body.api_key.encode()).decode()
        row.name, row.base_url, row.model = body.name, base, body.model
        row.priority, row.enabled = body.priority, body.enabled
        db.commit()
        return public(row)


def remove(user_id, model_id):
    with DB() as db:
        db.execute(select(User.id).where(User.id == user_id).with_for_update()).scalar_one()
        db.delete(owned(db, user_id, model_id))
        db.commit()


def _provider(row):
    from .llm_providers import Provider
    try:
        key = cipher().decrypt(row.encrypted_key.encode()).decode()
    except (InvalidToken, ValueError):
        raise HTTPException(503, '模型密钥无法解密，请重新填写 Key')
    return Provider(row.id, row.name, row.base_url + '/chat/completions', row.model, key)


def active_providers(user_id):
    if not enabled() or user_id is None:
        return []
    with DB() as db:
        rows = db.scalars(select(AssistantModel).where(AssistantModel.user_id == user_id,
                          AssistantModel.enabled.is_(True)).order_by(AssistantModel.priority, AssistantModel.id)).all()
        result = []
        for row in rows:
            try:
                result.append(_provider(row))
            except HTTPException:
                continue
        return result


async def test_connection(user_id, model_id):
    from .llm_providers import request_completion
    with DB() as db:
        provider = _provider(owned(db, user_id, model_id))
    # A synthetic forced call checks assistant compatibility, without executing any real tool.
    name = 'lingyuan_connection_check'
    data = await request_completion(provider, {
        'messages': [{'role': 'user', 'content': 'Call the connection check tool.'}],
        'tools': [{'type': 'function', 'function': {'name': name, 'description': 'Check connectivity',
                   'parameters': {'type': 'object', 'properties': {}}}}],
        'tool_choice': {'type': 'function', 'function': {'name': name}},
        'max_completion_tokens': 128,
    }, total_timeout=20, read_timeout=15)
    try:
        calls = data['choices'][0]['message']['tool_calls']
        if not any(call['function']['name'] == name for call in calls):
            raise ValueError()
    except (KeyError, IndexError, TypeError, ValueError):
        raise HTTPException(422, '模型已响应，但未通过工具调用测试，可能不兼容创作助手')
    return {'ok': True, 'message': '连接及工具调用测试通过'}
