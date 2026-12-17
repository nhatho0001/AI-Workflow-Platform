"""Kiểu dữ liệu dùng chung của RAG engine.

Không phụ thuộc SQLAlchemy hay app.modules: module knowledge chuyển dữ liệu của nó
sang các dataclass này rồi mới gọi vào engine.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

# Namespace cố định để sinh id chunk ổn định (cùng tài liệu + cùng vị trí → cùng id)
_CHUNK_NS = uuid.UUID("6f1c2b8e-3a4d-4e7f-9b1a-2c3d4e5f6a7b")


def make_chunk_id(document_id: str, kind: str, index: int) -> str:
    """Sinh UUID ổn định cho chunk, để index lại tài liệu không tạo bản trùng."""
    return str(uuid.uuid5(_CHUNK_NS, f"{document_id}:{kind}:{index}"))


@dataclass(slots=True)
class DocumentMeta:
    """Thông tin tài liệu mà module knowledge truyền vào engine."""

    document_id: str
    knowledge_base_id: str
    title: str  # thường là tên file, dùng cho trích nguồn
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ParentChunk:
    """Đoạn lớn (theo mục), là phần trả về cho LLM đọc."""

    id: str
    document_id: str
    knowledge_base_id: str
    index: int
    text: str
    heading_path: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ChildChunk:
    """Đoạn nhỏ, là phần được embed và tìm kiếm."""

    id: str
    parent_id: str
    document_id: str
    knowledge_base_id: str
    index: int
    text: str
    heading_path: list[str] = field(default_factory=list)
    context: str = ""  # câu ngữ cảnh do LLM viết (Contextual Retrieval), có thể rỗng
    metadata: dict[str, Any] = field(default_factory=dict)

    def embedding_text(self, title: str) -> str:
        """Chuỗi thực sự đem đi embed + BM25: tên tài liệu > mục, ngữ cảnh, nội dung."""
        breadcrumb = " > ".join([title, *self.heading_path]) if title else " > ".join(self.heading_path)
        parts = [breadcrumb, self.context, self.text]
        return "\n\n".join(p for p in parts if p)


@dataclass(slots=True)
class SparseVec:
    """Vector thưa (BM25): chỉ số token và trọng số."""

    indices: list[int]
    values: list[float]


@dataclass(slots=True)
class RetrievedChild:
    """Một child tìm được từ Qdrant."""

    id: str
    parent_id: str
    document_id: str
    knowledge_base_id: str
    title: str
    text: str
    heading_path: list[str]
    score: float
    context: str = ""


@dataclass(slots=True)
class Source:
    """Một nguồn (parent) đưa vào prompt, đánh số [n] để LLM trích dẫn."""

    number: int
    parent: ParentChunk
    title: str
    score: float
    matched_child_ids: list[str] = field(default_factory=list)

    @property
    def heading(self) -> str:
        return " > ".join(self.parent.heading_path)
