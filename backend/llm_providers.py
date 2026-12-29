"""Server-side model provider configuration and OpenAI-compatible requests."""
from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException


GROQ_ENDPOINT = 'https://api.groq.com/openai/v1/chat/completions'


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    endpoint: str
    model: str
    key: str = field(repr=False)

    def public(self):
        return {'id': self.id, 'name': self.name, 'model': self.model}


def _env(name):
    return os.getenv(name, '').strip()


def providers(assistant=False, user_id=None):
    """Personal assistant models precede the installation-wide environment defaults."""
    from . import model_settings
    result = model_settings.active_providers(user_id) if assistant and user_id is not None else []
    groq_key = _env('GROQ_API_KEY')
    if groq_key:
        model = _env('GROQ_MODEL') or 'openai/gpt-oss-120b'
        if assistant:
            model = _env('ASSISTANT_MODEL') or model
        result.append(Provider('groq', 'Groq', GROQ_ENDPOINT, model, groq_key))

    base = _env('LLM_BACKUP_BASE_URL').rstrip('/')
    key = _env('LLM_BACKUP_API_KEY')
    model = _env('LLM_BACKUP_MODEL')
    if base and key and model:
        try:
            url = urlsplit(base)
            valid = (url.hostname and not url.username and not url.password
                     and not url.query and not url.fragment
                     and (url.scheme == 'https' or
                          (url.scheme == 'http' and url.hostname in ('localhost', '127.0.0.1', '::1'))))
        except ValueError:
            valid = False
        if valid:
            result.append(Provider('backup', _env('LLM_BACKUP_NAME') or '备用模型',
                                   base + '/chat/completions', model, key))
    return result


def select(selection='auto', *, assistant=False, user_id=None):
    available = providers(assistant, user_id)
    if selection != 'auto':
        available = [p for p in available if p.id == selection]
    if not available:
        raise HTTPException(503, '所选模型服务未配置，请联系管理员检查服务端配置')
    return available


def model_payload(provider, payload):
    """Groq-specific knobs must not be sent to arbitrary compatible services."""
    data = dict(payload)
    data['model'] = provider.model
    data.pop('reasoning_effort', None)
    if provider.id == 'groq':
        if provider.model.startswith('openai/gpt-oss-'):
            data['reasoning_effort'] = 'low'
    elif 'max_completion_tokens' in data:
        data['max_tokens'] = data.pop('max_completion_tokens')
    return data


async def request_completion(provider, payload, *, total_timeout=55, read_timeout=45):
    try:
        async with asyncio.timeout(total_timeout):
            async with httpx.AsyncClient(timeout=httpx.Timeout(read_timeout, connect=10),
                                         trust_env=False, follow_redirects=False) as client:
                response = await client.post(provider.endpoint,
                    headers={'Authorization': 'Bearer ' + provider.key},
                    json=model_payload(provider, payload))
        if response.status_code in (401, 403):
            raise HTTPException(503, f'{provider.name} 服务认证或访问权限失败')
        if response.status_code == 429:
            raise HTTPException(429, f'{provider.name} 服务额度不足或请求过多')
        if not 200 <= response.status_code < 300:
            raise HTTPException(502, f'{provider.name} 模型服务暂时不可用')
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError('Invalid completion')
        return data
    except (httpx.TimeoutException, TimeoutError):
        raise HTTPException(504, f'{provider.name} 模型服务响应超时')
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, f'{provider.name} 模型服务请求或响应异常')


def retryable(error):
    return error.status_code in (429, 502, 503, 504)
