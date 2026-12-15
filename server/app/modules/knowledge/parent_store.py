"""PostgresParentStore: cài đặt ParentStore của RAG engine trên PostgreSQL.

Dùng session_factory riêng (không dùng session của request), vì nó chạy cả trong
background task nạp tài liệu lẫn trong luồng chat.
"""

from __future__ import annotations

import uuid

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.rag.types import ParentChunk
from app.modules.knowledge.models import DocumentChunks


class PostgresParentStore:
    def __init__(self, session_factory) -> None:
        self.session_factory = session_factory

    async def save(self, parents: list[ParentChunk]) -> None:
        if not parents:
            return
        async with self.session_factory() as session:
            session.add_all(
                DocumentChunks(
                    id=uuid.UUID(p.id),
                    document_id=uuid.UUID(p.document_id),
                    kb_id=uuid.UUID(p.knowledge_base_id),
                    chunk_index=p.index,
                    text=p.text,
                    heading_path=p.heading_path,
                    meta=p.metadata,
                )
                for p in parents
            )
            await session.commit()

    async def get_many(self, ids: list[str]) -> dict[str, ParentChunk]:
        if not ids:
            return {}
        async with self.session_factory() as session:
            rows = await session.scalars(
                select(DocumentChunks).where(DocumentChunks.id.in_([uuid.UUID(i) for i in ids]))
            )
            return {
                str(r.id): ParentChunk(
                    id=str(r.id),
                    document_id=str(r.document_id),
                    knowledge_base_id=str(r.knowledge_base_id),
                    index=r.index,
                    text=r.text,
                    heading_path=list(r.heading_path or []),
                    metadata=dict(r.meta or {}),
                )
                for r in rows
            }

    async def delete_document(self, document_id: str) -> None:
        async with self.session_factory() as session:
            await session.execute(
                delete(DocumentChunks).where(DocumentChunks.document_id == uuid.UUID(document_id))
            )
            await session.commit()
