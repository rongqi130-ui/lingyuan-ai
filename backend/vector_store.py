# 向量检索模块：将用户已完成的历史中文提示词向量化存入本地 Chroma，支持语义召回与关键词降级。
# 设计原则：MySQL 是唯一真实数据源，向量库只是派生索引；索引失败绝不阻断生成或删除主流程。
"""Local Chroma RAG index for user-owned completed prompts; falls back to SQL LIKE search."""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Any

from sqlalchemy import select

from .db import DB, Job, ROOT

log = logging.getLogger(__name__)

COLLECTION_NAME = 'prompt_library'
MAX_SYNC_PER_USER = 500

# 单例缓存：Chroma 集合与 ONNX Embedding 模型都懒加载，避免拖慢 FastAPI 启动。
# 删除操作只需要集合，不需要加载约 50MB 的 Embedding 模型。
_cache_lock = threading.Lock()
_collection = None
_embedder = None
# 记录本进程内已经为哪些用户做过首轮缺失补齐；重启后首次检索再补一次即可实现自愈。
_checked_users: set[int] = set()
_checked_lock = threading.Lock()
last_error: str | None = None


class VectorUnavailableError(RuntimeError):
    """向量库或本地 Embedding 模型暂不可用，调用方应降级处理。"""


def enabled() -> bool:
    return os.getenv('ASSISTANT_VECTOR_ENABLED', '1').strip() != '0'


def _store_dir() -> Path:
    return Path(os.getenv('VECTOR_STORE_DIR', str(ROOT / '.runtime' / 'assistant-chroma')))


def _model_name() -> str:
    return os.getenv('EMBEDDING_MODEL', 'BAAI/bge-small-zh-v1.5').strip() or 'BAAI/bge-small-zh-v1.5'


def _get_collection():
    global _collection
    if _collection is not None:
        return _collection
    with _cache_lock:
        if _collection is not None:
            return _collection
        try:
            import chromadb
            from chromadb.config import Settings

            directory = _store_dir()
            directory.mkdir(parents=True, exist_ok=True)
            client = chromadb.PersistentClient(
                path=str(directory),
                settings=Settings(anonymized_telemetry=False, allow_reset=False),
            )
            _collection = client.get_or_create_collection(
                name=COLLECTION_NAME, metadata={'hnsw:space': 'cosine'}
            )
            return _collection
        except Exception as exc:
            raise VectorUnavailableError('本地向量库初始化失败') from exc


def _get_embedder():
    global _embedder
    if _embedder is not None:
        return _embedder
    with _cache_lock:
        if _embedder is not None:
            return _embedder
        try:
            from fastembed import TextEmbedding

            cache_dir = ROOT / '.runtime' / 'embedding-models'
            cache_dir.mkdir(parents=True, exist_ok=True)
            _embedder = TextEmbedding(
                model_name=_model_name(), cache_dir=str(cache_dir), threads=2
            )
            return _embedder
        except Exception as exc:
            raise VectorUnavailableError('Embedding 模型加载失败（检查首次模型下载网络）') from exc


def _embed_one(text: str, passage: bool = True) -> list[float]:
    model = _get_embedder()
    vectors = list(model.embed([text]))
    if not vectors:
        raise VectorUnavailableError('Embedding 返回为空')
    vec = vectors[0]
    return vec.tolist() if hasattr(vec, 'tolist') else list(vec)


def public_item(job: Job, score: float | None = None) -> dict[str, Any]:
    """白名单输出：只暴露创作参数与原始中文描述，绝不返回 model_prompt。"""
    thumb = None
    if isinstance(job.images, list) and job.images and isinstance(job.images[0], dict):
        thumb = job.images[0].get('url')
    item: dict[str, Any] = {
        'job_id': str(job.id),
        'prompt': str(job.prompt),
        'width': int(job.width),
        'height': int(job.height),
        'steps': int(job.steps),
        'seed': str(job.seed),
        'mode': str(job.mode),
        'frames': int(job.frames or 49),
        'input_url': f'/api/jobs/{job.id}/input' if job.input_image else None,
        'created_at': job.created_at.isoformat() + 'Z' if job.created_at else None,
        'thumbnail_url': thumb,
    }
    if score is not None:
        item['score'] = round(float(score), 4)
    return item


def _upsert_payload(payload: dict[str, Any]) -> bool:
    """按 job.id 作为主键幂等写入；非已完成或已移入回收站的记录保证从索引移除。"""
    global last_error
    if not enabled():
        return False
    if payload['status'] != 'completed' or payload['deleted_at'] is not None:
        remove_job(payload['id'])
        return False
    text = str(payload['prompt']).strip()
    if not text:
        return False
    vec = _embed_one(text)
    _get_collection().upsert(
        ids=[str(payload['id'])],
        documents=[text],
        embeddings=[vec],
        metadatas=[{'user_id': int(payload['user_id']), 'mode': str(payload['mode'])}],
    )
    last_error = None
    return True


def remove_job(job_id: str) -> None:
    """只删向量索引，不触发 Embedding 模型加载。"""
    if not enabled():
        return
    _get_collection().delete(ids=[str(job_id)])


def safe_remove(job_id: str) -> None:
    global last_error
    try:
        remove_job(job_id)
    except Exception as exc:
        last_error = type(exc).__name__
        log.warning('Vector removal failed for job %s: %s', job_id, type(exc).__name__)


def safe_upsert(job_id: str) -> None:
    """同步安全入口：供 generator 后台任务或线程池调用，内部自行开关数据库会话。"""
    global last_error
    if not enabled():
        return
    try:
        with DB() as db:
            job = db.get(Job, str(job_id))
            if job is None:
                remove_job(str(job_id))
                return
            payload = {
                'id': str(job.id), 'user_id': int(job.user_id), 'mode': str(job.mode),
                'prompt': str(job.prompt), 'status': str(job.status), 'deleted_at': job.deleted_at,
            }
        _upsert_payload(payload)
    except Exception as exc:
        last_error = type(exc).__name__
        log.warning('Vector upsert skipped for job %s: %s', job_id, type(exc).__name__)


def _sync_user_missing(user_id: int) -> None:
    """首次为本用户检索时补齐 MySQL 有而向量库缺的历史作品（上限 500 条）。"""
    with _checked_lock:
        if user_id in _checked_users:
            return
    collection = _get_collection()
    with DB() as db:
        jobs = db.scalars(
            select(Job)
            .where(Job.user_id == user_id, Job.deleted_at.is_(None), Job.status == 'completed')
            .order_by(Job.created_at.desc(), Job.id.desc())
            .limit(MAX_SYNC_PER_USER)
        ).all()
        payloads = [
            {'id': str(j.id), 'user_id': int(j.user_id), 'mode': str(j.mode),
             'prompt': str(j.prompt), 'status': str(j.status), 'deleted_at': j.deleted_at}
            for j in jobs if str(j.prompt).strip()
        ]
    existing = set(collection.get(where={'user_id': int(user_id)}, include=[])['ids'])
    missing = [p for p in payloads if p['id'] not in existing]
    if missing:
        texts = [p['prompt'] for p in missing]
        model = _get_embedder()
        vectors = list(model.embed(texts))
        collection.upsert(
            ids=[p['id'] for p in missing],
            documents=texts,
            embeddings=[v.tolist() if hasattr(v, 'tolist') else list(v) for v in vectors],
            metadatas=[{'user_id': p['user_id'], 'mode': p['mode']} for p in missing],
        )
    with _checked_lock:
        _checked_users.add(user_id)


def _keyword_like_pattern(query: str) -> str:
    """转义 LIKE 通配符，避免用户输入 % 或 _ 导致退化为全表匹配。"""
    escaped = query.strip().replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
    return f'%{escaped}%'


def keyword_search(user_id: int, query: str, mode: str | None = None, top_k: int = 4) -> list[dict[str, Any]]:
    with DB() as db:
        conditions = [
            Job.user_id == int(user_id), Job.deleted_at.is_(None), Job.status == 'completed',
            Job.prompt.like(_keyword_like_pattern(query), escape='\\'),
        ]
        if mode in ('text_to_image', 'image_to_video'):
            conditions.append(Job.mode == mode)
        jobs = db.scalars(
            select(Job).where(*conditions)
            .order_by(Job.created_at.desc(), Job.id.desc()).limit(int(top_k))
        ).all()
        return [public_item(j) for j in jobs]


def _verified_vector_hits(user_id: int, ordered_ids: list[str], distances: list[float],
                          top_k: int) -> list[dict[str, Any]]:
    """向量库只负责召回候选 id，最终以 MySQL 的归属与删除状态复核为准（双重防越权）。"""
    if not ordered_ids:
        return []
    with DB() as db:
        rows = db.scalars(
            select(Job).where(
                Job.id.in_(ordered_ids), Job.user_id == int(user_id),
                Job.deleted_at.is_(None), Job.status == 'completed',
            )
        ).all()
    by_id = {str(j.id): j for j in rows}
    items = []
    for job_id, dist in zip(ordered_ids, distances):
        job = by_id.get(str(job_id))
        if job is not None:
            # Chroma cosine 距离转为直观相似度（0~1），仅供展示参考。
            items.append(public_item(job, score=max(0.0, 1.0 - float(dist))))
        if len(items) >= top_k:
            break
    return items


def search(user_id: int, query: str, mode: str | None = None, top_k: int = 4) -> dict[str, Any]:
    """同步检索入口：优先向量语义检索，向量库异常时自动降级 SQL 关键词检索。"""
    global last_error
    query = query.strip()
    top_k = max(1, min(int(top_k), 8))
    if not query:
        return {'items': [], 'search_mode': 'keyword'}
    if enabled():
        try:
            _sync_user_missing(int(user_id))
            collection = _get_collection()
            qvec = _embed_one(query)
            where: dict[str, Any] = {'user_id': int(user_id)}
            if mode in ('text_to_image', 'image_to_video'):
                where = {'$and': [{'user_id': int(user_id)}, {'mode': mode}]}
            raw = collection.query(
                query_embeddings=[qvec], n_results=max(top_k * 3, 10), where=where,
                include=['distances'],
            )
            ids = raw.get('ids', [[]])[0]
            distances = raw.get('distances', [[]])[0] if raw.get('distances') else [0.0] * len(ids)
            items = _verified_vector_hits(int(user_id), ids, distances, top_k)
            last_error = None
            return {'items': items, 'search_mode': 'vector'}
        except Exception as exc:
            last_error = type(exc).__name__
            log.warning('Vector search degraded to keyword LIKE: %s', type(exc).__name__)
    return {'items': keyword_search(int(user_id), query, mode, top_k), 'search_mode': 'keyword'}


def status() -> dict[str, Any]:
    """状态查询不触发模型下载；只报告配置开关和上次错误。"""
    return {
        'vector_enabled': enabled(),
        'embedding_model': _model_name(),
        'model_loaded': _embedder is not None,
        'last_error': last_error,
    }
