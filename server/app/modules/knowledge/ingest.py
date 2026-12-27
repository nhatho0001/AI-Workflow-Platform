"""Vòng đời RagEngine + chạy nạp tài liệu nền cho module knowledge.

Chưa có Celery/Redis nên dùng FastAPI BackgroundTasks: endpoint upload trả về ngay
(status=pending), việc convert + embed chạy sau. Khi thêm Celery chỉ cần chuyển
ingest_document() thành task, phần còn lại giữ nguyên.

TODO khi gắn vào code thật (đánh dấu # ADAPT):
- Tên sessionmaker trong app/core/database.py
- Các field cấu hình RAG trong app/core/config.py
- Tên model/cột của KnowledgeDocument
"""

from __future__ import annotations

import logging
import uuid
from pathlib import Path

from app.ai.rag import DocumentMeta, RagEngine, RagSettings, build_rag_engine
from app.core.config import settings  # ADAPT
from app.core.database import AsyncSessionLocal  # ADAPT: tên async_sessionmaker của bạn
from app.modules.knowledge.models import Documents ,  DocumentStatus # ADAPT
from app.modules.knowledge.parent_store import PostgresParentStore
from app.modules.knowledge.storage import get_file_store

_log = logging.getLogger(__name__)
_engine: RagEngine | None = None


def init_rag_engine() -> RagEngine:
    """Gọi 1 lần trong lifespan của FastAPI (app/main.py)."""
    global _engine
    rag_settings = RagSettings(
        qdrant_url=settings.QDRANT_URL,  # ADAPT
        qdrant_api_key=settings.QDRANT_API_KEY,
        embedding_provider=settings.RAG_EMBEDDING_PROVIDER,
        embedding_model=settings.RAG_EMBEDDING_MODEL,
        use_contextual=settings.RAG_USE_CONTEXTUAL,
        use_reranker=settings.RAG_USE_RERANKER,
    )
    # context_model: chat model rẻ cho Contextual Retrieval, lấy từ AI service nếu bật
    _engine = build_rag_engine(rag_settings, PostgresParentStore(AsyncSessionLocal))
    return _engine


def get_rag_engine() -> RagEngine:
    if _engine is None:
        raise RuntimeError("RagEngine chưa được khởi tạo, gọi init_rag_engine() trong lifespan")
    return _engine


async def ingest_document(document_id: uuid.UUID) -> None:
    """Background task: file → markdown → chunk → Qdrant + Postgres. Cập nhật status."""
    engine = get_rag_engine()
    file_store =  get_file_store()
    async with AsyncSessionLocal() as session:
        doc = await session.get(Documents, document_id)
        if doc is None:
            return
        doc.status = DocumentStatus.Pending
        doc.error = None
        await session.commit()

        try:
            result = await engine.indexer.index_file(
                DocumentMeta(
                    document_id=str(doc.id),
                    knowledge_base_id=str(doc.kb_id),
                    title=doc.file_name,
                ),
                file_path=file_store.resolve(doc.storage_path),
                work_dir=Path(settings.STORAGE_DIR) / "parsed" / str(doc.id),  # ADAPT
                describe_image=None,  # hoặc make_langchain_describer(<vision chat model>)
            )
            doc.status = DocumentStatus.Ready
            doc.chunk_count = result.n_children
        except Exception as exc:  # noqa: BLE001
            _log.exception("Nạp tài liệu %s thất bại", document_id)
            doc.status = DocumentStatus.Failed
            doc.error = str(exc)[:1000]
            await session.commit()
            raise
        await session.commit()


async def delete_document_index(document_id: uuid.UUID) -> None:
    """Gọi trước khi xoá KnowledgeDocument (xoá vector trong Qdrant; parent bị CASCADE)."""
    await get_rag_engine().indexer.delete(str(document_id))
