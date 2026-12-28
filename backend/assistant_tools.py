# 智能创作助手工具层：定义 Groq Function Calling 的 tools Schema，以及只读工具的执行逻辑。
# 安全底线：工具参数不含 user_id；用户身份由调用方从服务端会话传入；返回字段白名单不含 model_prompt。
"""Read-only tools and tool schemas for the Lingyuan creation assistant."""
from __future__ import annotations

from datetime import timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import func, select

from . import vector_store
from .db import DB, Job, now

TERMINAL_STATUSES = ('completed', 'failed', 'cancelled')
ACTIVE_CONCURRENCY_LIMIT = 2

TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        'type': 'function',
        'function': {
            'name': 'search_prompt_library',
            'description': (
                '在当前用户本人已完成且未删除的历史作品中做语义/关键词检索，查找相似中文提示词与创作参数。'
                '当用户想参考过去的画风、寻找以前写过的提示词、或基于旧作品改写时调用。'
            ),
            'parameters': {
                'type': 'object',
                'properties': {
                    'query': {'type': 'string', 'description': '用于检索的画面主题、风格或元素描述'},
                    'mode': {'type': 'string', 'enum': ['text_to_image', 'image_to_video'], 'description': '可选，限定创作模式'},
                    'top_k': {'type': 'integer', 'minimum': 1, 'maximum': 6, 'description': '返回条数，默认 4'},
                },
                'required': ['query'],
                'additionalProperties': False,
            },
        },
    },
    {
        'type': 'function',
        'function': {
            'name': 'list_my_jobs',
            'description': (
                '查询当前用户本人最近的生成任务记录（如失败、已完成、进行中任务），含状态与提示词摘要。'
                '当用户问“我上周失败的图”“最近生成了什么”时调用。'
            ),
            'parameters': {
                'type': 'object',
                'properties': {
                    'status': {'type': 'string', 'enum': ['failed', 'completed', 'active', 'cancelled'], 'description': '可选状态过滤；active 表示所有未结束任务'},
                    'days': {'type': 'integer', 'minimum': 1, 'maximum': 30, 'description': '最近多少天内，默认 7 天'},
                    'limit': {'type': 'integer', 'minimum': 1, 'maximum': 8, 'description': '最多返回几条，默认 5 条'},
                },
                'required': [],
                'additionalProperties': False,
            },
        },
    },
    {
        'type': 'function',
        'function': {
            'name': 'get_queue_summary',
            'description': '查询当前用户正在生成/排队中的任务数量与并发槽位占用（最多同时进行 2 个任务）。',
            'parameters': {'type': 'object', 'properties': {}, 'required': [], 'additionalProperties': False},
        },
    },
    {
        'type': 'function',
        'function': {
            'name': 'propose_generate_job',
            'description': (
                '为用户准备一份文生图任务方案，但必须由用户在前端点击“确认生成”后才会真正提交。'
                '当你已经明确用户想要的画面描述与尺寸参数时调用；不要声称任务已经提交成功。'
            ),
            'parameters': {
                'type': 'object',
                'properties': {
                    'prompt': {'type': 'string', 'description': '完整的中文画面描述（建议 20-500 字）'},
                    'width': {'type': 'integer', 'description': '宽像素，512-1536 之间且为 64 的倍数，默认 1024'},
                    'height': {'type': 'integer', 'description': '高像素，512-1536 之间且为 64 的倍数，默认 1024'},
                    'steps': {'type': 'integer', 'description': '采样步数 1-30，默认 8'},
                    'seed': {'type': 'integer', 'minimum': 0, 'maximum': 9007199254740991, 'description': '可选随机种子；复用旧作品时可带上原 seed'},
                },
                'required': ['prompt'],
                'additionalProperties': False,
            },
        },
    },
]

ALLOWED_TOOL_NAMES = {item['function']['name'] for item in TOOLS_SCHEMA}
READONLY_TOOL_NAMES = {item['function']['name'] for item in TOOLS_SCHEMA
                       if item['function']['name'] != 'propose_generate_job'}


class _StrictArgs(BaseModel):
    model_config = ConfigDict(extra='forbid')


class SearchPromptArgs(_StrictArgs):
    query: str = Field(min_length=1, max_length=200)
    mode: Literal['text_to_image', 'image_to_video'] | None = None
    top_k: int = Field(default=4, ge=1, le=6)

    @field_validator('query')
    @classmethod
    def strip_query(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError('检索关键词不能为空')
        return value


class ListJobsArgs(_StrictArgs):
    status: Literal['failed', 'completed', 'active', 'cancelled'] | None = None
    days: int = Field(default=7, ge=1, le=30)
    limit: int = Field(default=5, ge=1, le=8)


class QueueSummaryArgs(_StrictArgs):
    pass


class ProposeGenerateArgs(_StrictArgs):
    prompt: str = Field(min_length=1, max_length=3000)
    width: int = Field(default=1024, ge=512, le=1536)
    height: int = Field(default=1024, ge=512, le=1536)
    steps: int = Field(default=8, ge=1, le=30)
    seed: int | None = Field(default=None, ge=0, le=9007199254740991)

    @field_validator('prompt')
    @classmethod
    def strip_prompt(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError('画面描述不能为空')
        return value

    @model_validator(mode='after')
    def check_dimensions(self):
        if self.width % 64 or self.height % 64:
            raise ValueError('宽和高必须是 64 的倍数，例如 1024、768、1152')
        return self


def search_prompt_vectors(user_id: int, query: str, mode: str | None, top_k: int) -> dict[str, Any]:
    """薄封装便于测试时替换为替身检索，生产环境委托给 vector_store.search。"""
    return vector_store.search(user_id, query, mode, top_k)


def _brief_job(job: Job) -> dict[str, Any]:
    return {
        'id': str(job.id),
        'prompt': str(job.prompt)[:200],
        'mode': str(job.mode),
        'status': str(job.status),
        'message': str(job.message)[:200] if job.message else '',
        'width': int(job.width),
        'height': int(job.height),
        'steps': int(job.steps),
        'seed': str(job.seed),
        'created_at': job.created_at.isoformat() + 'Z' if job.created_at else None,
    }


def _list_jobs(user_id: int, params: ListJobsArgs) -> dict[str, Any]:
    since = now() - timedelta(days=params.days)
    conditions = [Job.user_id == int(user_id), Job.deleted_at.is_(None), Job.created_at >= since]
    if params.status == 'active':
        conditions.append(Job.status.not_in(TERMINAL_STATUSES))
    elif params.status is not None:
        conditions.append(Job.status == params.status)
    with DB() as db:
        rows = db.scalars(
            select(Job).where(*conditions)
            .order_by(Job.created_at.desc(), Job.id.desc()).limit(params.limit)
        ).all()
        items = [_brief_job(j) for j in rows]
    return {'days': params.days, 'count': len(items), 'jobs': items}


def _queue_summary(user_id: int) -> dict[str, Any]:
    base = [Job.user_id == int(user_id), Job.status.not_in(TERMINAL_STATUSES)]
    with DB() as db:
        count = int(db.scalar(select(func.count()).select_from(Job).where(*base)) or 0)
        rows = db.scalars(
            select(Job).where(*base).order_by(Job.created_at.desc(), Job.id.desc()).limit(5)
        ).all()
        items = [{'id': str(j.id), 'status': str(j.status), 'progress': int(j.progress or 0),
                  'prompt': str(j.prompt)[:80]} for j in rows]
    return {
        'active_count': count, 'max_active': ACTIVE_CONCURRENCY_LIMIT,
        'can_submit_now': count < ACTIVE_CONCURRENCY_LIMIT, 'active_jobs': items,
    }


def _search_library(user_id: int, params: SearchPromptArgs) -> dict[str, Any]:
    raw = search_prompt_vectors(user_id, params.query, params.mode, params.top_k)
    items = []
    for item in raw.get('items', []):
        # 只向模型提供创作所需字段；缩略图字段也保留，方便前端展示引用。
        items.append({
            'job_id': str(item.get('job_id')),
            'prompt': str(item.get('prompt', ''))[:3000],
            'width': int(item.get('width', 1024)),
            'height': int(item.get('height', 1024)),
            'steps': int(item.get('steps', 8)),
            'seed': str(item.get('seed', '')),
            'mode': str(item.get('mode', 'text_to_image')),
            'frames': int(item.get('frames') or 49),
            'input_url': item.get('input_url'),
            'thumbnail_url': item.get('thumbnail_url'),
            'score': item.get('score'),
        })
    return {'search_mode': raw.get('search_mode', 'keyword'), 'count': len(items), 'items': items}


def execute_readonly_tool(name: str, raw_args: dict[str, Any], user_id: int) -> dict[str, Any]:
    """同步只读工具执行器：在工作线程运行，所有数据库会话在函数内部创建与关闭。"""
    model_cls = {'search_prompt_library': SearchPromptArgs,
                 'list_my_jobs': ListJobsArgs,
                 'get_queue_summary': QueueSummaryArgs}.get(name)
    if model_cls is None:
        return {'error': '该工具不是可自动执行的只读工具'}
    try:
        params = model_cls.model_validate(raw_args or {})
    except ValidationError as exc:
        first = exc.errors()[0]
        return {'error': f'工具参数校验失败：{first.get("msg", "字段不合法")}'}

    if name == 'search_prompt_library':
        return _search_library(int(user_id), params)
    if name == 'list_my_jobs':
        return _list_jobs(int(user_id), params)
    return _queue_summary(int(user_id))


def validate_proposal_args(raw_args: dict[str, Any]) -> ProposeGenerateArgs:
    return ProposeGenerateArgs.model_validate(raw_args or {})
