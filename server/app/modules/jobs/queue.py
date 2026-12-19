"""Thao tác hàng đợi trên bảng jobs.

- enqueue(): dùng ở WEB, thêm job vào session hiện tại, KHÔNG commit, để job và dữ liệu
  nghiệp vụ (vd KnowledgeDocument) cùng commit trong 1 transaction.
- Các hàm còn lại dùng ở WORKER, tự mở session ngắn từ session_factory.

Mọi hàm cập nhật job đang chạy đều kiểm tra locked_by == worker_id: nếu job đã bị
thu hồi (worker cũ bị coi là chết) thì worker cũ không ghi đè kết quả của worker mới.
"""

from __future__ import annotations

import random
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.modules.jobs.models import Job, JobStatus, utcnow

NOTIFY_CHANNEL = "jobs_new"
_MAX_ERROR_CHARS = 4000

SessionFactory = async_sessionmaker[AsyncSession]


@dataclass(slots=True, frozen=True)
class ClaimedJob:
    id: uuid.UUID
    kind: str
    payload: dict[str, Any]
    attempts: int
    max_attempts: int


# --------------------------------------------------------------------------- web


async def enqueue(
    session: AsyncSession,
    kind: str,
    payload: dict[str, Any] | None = None,
    *,
    ref_id: str | None = None,
    priority: int = 0,
    max_attempts: int = 3,
    run_after: datetime | None = None,
) -> Job:
    """Thêm job vào session (chưa commit). Commit do nơi gọi quyết định."""
    job = Job(
        kind=kind,
        payload=payload or {},
        ref_id=ref_id,
        priority=priority,
        max_attempts=max_attempts,
        run_after=run_after or utcnow(),
    )
    session.add(job)
    # Postgres: NOTIFY nằm trong transaction, chỉ gửi đi khi COMMIT thành công
    # → worker được đánh thức đúng lúc job đã thật sự tồn tại.
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(text("SELECT pg_notify(:ch, :kind)"), {"ch": NOTIFY_CHANNEL, "kind": kind})
    return job


async def cancel_by_ref(session: AsyncSession, kind: str, ref_id: str) -> int:
    """Huỷ các job đang chờ của một đối tượng (vd khi xoá tài liệu). Không commit.
    Job đang chạy không bị huỷ ở đây: handler tự kiểm tra đối tượng còn tồn tại không."""
    result = await session.execute(
        update(Job)
        .where(Job.kind == kind, Job.ref_id == ref_id, Job.status == JobStatus.QUEUED.value)
        .values(status=JobStatus.CANCELLED.value, finished_at=utcnow())
    )
    return result.rowcount or 0


# ------------------------------------------------------------------------ worker


async def claim_next(
    session_factory: SessionFactory,
    worker_id: str,
    kinds: list[str] | None = None,
) -> ClaimedJob | None:
    """Nhận 1 job đến hạn. FOR UPDATE SKIP LOCKED: dòng đang bị worker khác khoá thì bỏ qua."""
    now = utcnow()
    async with session_factory() as session:
        stmt = (
            select(Job.id, Job.kind, Job.payload, Job.attempts, Job.max_attempts)
            .where(Job.status == JobStatus.QUEUED.value, Job.run_after <= now)
            .order_by(Job.priority.desc(), Job.created_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if kinds:
            stmt = stmt.where(Job.kind.in_(kinds))
        row = (await session.execute(stmt)).first()
        if row is None:
            return None
        # Cập nhật có điều kiện status='queued': lớp bảo vệ thứ 2 ngoài khoá dòng.
        # Postgres đã chặn bằng SKIP LOCKED; DB không có khoá dòng (SQLite khi test)
        # thì chỉ 1 worker cập nhật được, worker kia thấy rowcount=0 và bỏ qua.
        result = await session.execute(
            update(Job)
            .where(Job.id == row.id, Job.status == JobStatus.QUEUED.value)
            .values(
                status=JobStatus.RUNNING.value,
                attempts=Job.attempts + 1,
                locked_at=now,
                locked_by=worker_id,
                started_at=now,
            )
        )
        if result.rowcount != 1:
            await session.rollback()
            return None
        await session.commit()
        return ClaimedJob(row.id, row.kind, dict(row.payload or {}), row.attempts + 1, row.max_attempts)


def _owned(job_id: uuid.UUID, worker_id: str) -> Any:
    return and_(Job.id == job_id, Job.status == JobStatus.RUNNING.value, Job.locked_by == worker_id)


async def heartbeat(session_factory: SessionFactory, job_id: uuid.UUID, worker_id: str) -> bool:
    """Gia hạn khoá cho job chạy lâu. Trả False nếu job không còn thuộc worker này."""
    async with session_factory() as session:
        result = await session.execute(update(Job).where(_owned(job_id, worker_id)).values(locked_at=utcnow()))
        await session.commit()
        return bool(result.rowcount)


async def mark_succeeded(session_factory: SessionFactory, job_id: uuid.UUID, worker_id: str) -> None:
    async with session_factory() as session:
        await session.execute(
            update(Job)
            .where(_owned(job_id, worker_id))
            .values(status=JobStatus.SUCCEEDED.value, finished_at=utcnow(), locked_at=None, last_error=None)
        )
        await session.commit()


def retry_delay(attempt: int, base_seconds: float = 30, max_seconds: float = 1800) -> timedelta:
    """Exponential backoff có jitter: ~30s, 60s, 120s... tối đa 30 phút."""
    delay = min(base_seconds * 2 ** max(attempt - 1, 0), max_seconds)
    return timedelta(seconds=delay * random.uniform(0.8, 1.2))


async def mark_failed(
    session_factory: SessionFactory,
    job: ClaimedJob,
    worker_id: str,
    error: str,
    *,
    retryable: bool = True,
) -> bool:
    """Ghi lỗi. Còn lượt và lỗi tạm thời → đưa lại hàng đợi sau backoff. Trả True nếu sẽ retry."""
    will_retry = retryable and job.attempts < job.max_attempts
    values: dict[str, Any] = {"last_error": error[:_MAX_ERROR_CHARS], "locked_at": None, "locked_by": None}
    if will_retry:
        values |= {"status": JobStatus.QUEUED.value, "run_after": utcnow() + retry_delay(job.attempts)}
    else:
        values |= {"status": JobStatus.FAILED.value, "finished_at": utcnow()}
    async with session_factory() as session:
        await session.execute(update(Job).where(_owned(job.id, worker_id)).values(**values))
        await session.commit()
    return will_retry


async def release(session_factory: SessionFactory, job: ClaimedJob, worker_id: str) -> None:
    """Trả job về hàng đợi khi worker tắt giữa chừng; không tính lần chạy dở này."""
    async with session_factory() as session:
        await session.execute(
            update(Job)
            .where(_owned(job.id, worker_id))
            .values(
                status=JobStatus.QUEUED.value,
                attempts=Job.attempts - 1,
                locked_at=None,
                locked_by=None,
                run_after=utcnow(),
            )
        )
        await session.commit()


async def requeue_stale(session_factory: SessionFactory, lock_timeout: timedelta) -> tuple[int, int]:
    """Thu hồi job 'running' mà quá lâu không có heartbeat (worker chết, container bị kill).

    Trả (số job đưa lại hàng đợi, số job chuyển failed vì đã hết lượt).
    """
    deadline = utcnow() - lock_timeout
    stale = and_(Job.status == JobStatus.RUNNING.value, Job.locked_at < deadline)
    async with session_factory() as session:
        failed = await session.execute(
            update(Job)
            .where(stale, Job.attempts >= Job.max_attempts)
            .values(
                status=JobStatus.FAILED.value,
                finished_at=utcnow(),
                locked_at=None,
                locked_by=None,
                last_error="Worker mất liên lạc (không heartbeat) ở lần chạy cuối",
            )
        )
        requeued = await session.execute(
            update(Job)
            .where(stale)
            .values(status=JobStatus.QUEUED.value, locked_at=None, locked_by=None, run_after=utcnow())
        )
        await session.commit()
        return requeued.rowcount or 0, failed.rowcount or 0


async def retry_failed(session: AsyncSession, job_id: uuid.UUID) -> bool:
    """Admin chạy lại job failed/cancelled: reset lượt, đưa về hàng đợi. Không commit."""
    result = await session.execute(
        update(Job)
        .where(Job.id == job_id, Job.status.in_([JobStatus.FAILED.value, JobStatus.CANCELLED.value]))
        .values(status=JobStatus.QUEUED.value, attempts=0, run_after=utcnow(), finished_at=None)
    )
    return bool(result.rowcount)
