"""ParentStore: nơi lưu parent chunk (docstore).

app/ai không được import app.modules, nên engine chỉ định nghĩa interface ở đây.
Bản chạy thật (PostgreSQL) nằm ở app/modules/knowledge/parent_store.py.
"""

from __future__ import annotations

from typing import Protocol

from app.ai.rag.types import ParentChunk


class ParentStore(Protocol):
    async def save(self, parents: list[ParentChunk]) -> None: ...

    async def get_many(self, ids: list[str]) -> dict[str, ParentChunk]: ...

    async def delete_document(self, document_id: str) -> None: ...


class InMemoryParentStore:
    """Dùng cho test và thử nghiệm nhanh."""

    def __init__(self) -> None:
        self._data: dict[str, ParentChunk] = {}

    async def save(self, parents: list[ParentChunk]) -> None:
        self._data.update({p.id: p for p in parents})

    async def get_many(self, ids: list[str]) -> dict[str, ParentChunk]:
        return {i: self._data[i] for i in ids if i in self._data}

    async def delete_document(self, document_id: str) -> None:
        self._data = {k: v for k, v in self._data.items() if v.document_id != document_id}
