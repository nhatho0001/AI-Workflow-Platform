"""Bảng jobs: hàng đợi việc nền dùng chính PostgreSQL (không cần Redis).

Web ghi job (cùng transaction với dữ liệu nghiệp vụ), worker nhận job bằng
SELECT ... FOR UPDATE SKIP LOCKED nên nhiều worker chạy song song không giành nhau.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from sqlalchemy import JSON, DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class JobStatus(str, Enum):
    QUEUED = "queued"  # chờ chạy (kể cả chờ retry, xem run_after)
    RUNNING = "running"  # đang có worker giữ
    SUCCEEDED = "succeeded"
    FAILED = "failed"  # hết lượt retry hoặc lỗi vĩnh viễn
    CANCELLED = "cancelled"


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_claim", "status", "run_after"),  # phục vụ câu claim
        Index("ix_jobs_kind_ref", "kind", "ref_id"),  # tìm/huỷ job theo đối tượng
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(100))  # vd "knowledge.ingest"
    # Id đối tượng nghiệp vụ (vd document_id) để huỷ/tra cứu job mà không phải query JSON
    ref_id: Mapped[str | None] = mapped_column(String(64), default=None)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    status: Mapped[str] = mapped_column(String(16), default=JobStatus.QUEUED.value)
    priority: Mapped[int] = mapped_column(Integer, default=0)  # lớn hơn chạy trước
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    locked_by: Mapped[str | None] = mapped_column(String(100), default=None)
    last_error: Mapped[str | None] = mapped_column(Text, default=None)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
