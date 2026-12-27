"""Job của module knowledge.

- Worker import file này (TASK_MODULES trong app/worker.py) để đăng ký handler.
- Web dùng enqueue_ingest() / cancel_ingest() trong service upload/xoá.
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.modules.jobs.models import Job
from app.modules.jobs.queue import cancel_by_ref, enqueue
from app.modules.jobs.registry import JobContext, registry
from app.modules.knowledge.ingest import ingest_document, init_rag_engine
from app.modules.knowledge.storage import get_file_store

_log = logging.getLogger(__name__)

INGEST_KIND = "knowledge.ingest"


@registry.on_startup
def _init_worker() -> None:
    init_rag_engine()
    get_file_store()
    if getattr(settings, "WORKER_WARMUP_DOCLING", True):
        # Nạp sẵn model Docling lúc khởi động, để job đầu tiên không phải chờ thêm.
        from app.ai.rag.loaders.docling_loader import _get_converter
        from docling.datamodel.base_models import InputFormat

        converter = _get_converter()
        if hasattr(converter, "initialize_pipeline"):
            converter.initialize_pipeline(InputFormat.PDF)
        _log.info("Đã nạp sẵn Docling")


@registry.handler(INGEST_KIND)
async def handle_ingest(ctx: JobContext) -> None:
    document_id = uuid.UUID(ctx.payload["document_id"])
    await ingest_document(document_id)


async def enqueue_ingest(session: AsyncSession, document_id: uuid.UUID, *, priority: int = 0) -> Job:
    """Thêm job nạp tài liệu vào session hiện tại (commit cùng tài liệu)."""
    return await enqueue(
        session,
        INGEST_KIND,
        {"document_id": str(document_id)},
        ref_id=str(document_id),
        priority=priority,
        max_attempts=3,
    )


async def cancel_ingest(session: AsyncSession, document_id: uuid.UUID) -> int:
    return await cancel_by_ref(session, INGEST_KIND, str(document_id))
