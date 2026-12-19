"""Endpoint quản trị hàng đợi (chỉ admin): xem job và chạy lại job lỗi.

Mount trong app/router.py:  api_router.include_router(jobs_router)
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Query
from sqlalchemy import select

from app.core.dependencies import AdminUser, DBSession
from app.core.exceptions import NotFoundException
from app.modules.jobs.models import Job, JobStatus
from app.modules.jobs.queue import retry_failed
from app.modules.jobs.schemas import JobResponse

router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get("", response_model=list[JobResponse])
async def list_jobs(
    session: DBSession,
    _admin: AdminUser,
    status: JobStatus | None = None,
    kind: str | None = None,
    ref_id: str | None = None,
    limit: int = Query(50, ge=1, le=500),
) -> list[Job]:
    stmt = select(Job).order_by(Job.created_at.desc()).limit(limit)
    if status is not None:
        stmt = stmt.where(Job.status == status.value)
    if kind:
        stmt = stmt.where(Job.kind == kind)
    if ref_id:
        stmt = stmt.where(Job.ref_id == ref_id)
    return list(await session.scalars(stmt))


@router.post("/{job_id}/retry", response_model=JobResponse)
async def retry_job(job_id: uuid.UUID, session: DBSession, _admin: AdminUser) -> Job:
    if not await retry_failed(session, job_id):
        raise NotFoundException("Không có job failed/cancelled với id này")
    await session.commit()
    job = await session.get(Job, job_id, populate_existing=True)
    assert job is not None
    return job
