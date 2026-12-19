"""Tiến trình WORKER: chạy job nền từ bảng jobs (cùng codebase với web).

Chạy:
    uv run python -m app.worker                          # mọi loại job
    uv run python -m app.worker --kinds knowledge.ingest # worker chuyên 1 loại
    uv run python -m app.worker --concurrency 2

Vòng đời:
    khởi động → chạy startup hooks của các module tasks → LISTEN jobs_new (Postgres)
    → N consumer: claim (SKIP LOCKED) → chạy handler (timeout + heartbeat) → ghi kết quả
    → reaper định kỳ thu hồi job 'running' của worker đã chết
    SIGTERM/SIGINT → ngừng nhận job mới, chờ job đang chạy tối đa shutdown_grace giây,
    quá hạn thì huỷ và trả job về hàng đợi.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib
import inspect
import logging
import os
import signal
import socket
import traceback
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, async_sessionmaker

from app.modules.jobs import queue
from app.modules.jobs.registry import JobContext, JobRegistry, PermanentJobError, registry

_log = logging.getLogger("app.worker")

# Module khai báo handler (@registry.handler). Thêm module mới vào đây.
TASK_MODULES: list[str] = [
    "app.modules.knowledge.tasks",
]


@dataclass(slots=True)
class WorkerConfig:
    concurrency: int = 1  # số job chạy song song trong 1 process
    poll_interval: float = 5.0  # giây; dự phòng khi không có / mất NOTIFY
    job_timeout: float = 3600.0  # giây; quá hạn → huỷ job, retry sau
    lock_timeout: timedelta = timedelta(minutes=10)  # không heartbeat quá lâu → coi như worker chết
    reap_interval: float = 60.0  # giây giữa 2 lần thu hồi job mồ côi
    shutdown_grace: float = 120.0  # giây chờ job đang chạy khi tắt
    exit_after_timeout: bool = True  # job quá hạn → thoát process để Docker khởi động lại sạch
    kinds: list[str] | None = None  # None = nhận mọi kind đã đăng ký


class Worker:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        job_registry: JobRegistry,
        config: WorkerConfig | None = None,
        *,
        engine: AsyncEngine | None = None,
        worker_id: str | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.registry = job_registry
        self.config = config or WorkerConfig()
        self.engine = engine
        self.worker_id = worker_id or f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"
        self._stopping = asyncio.Event()
        self._wake = asyncio.Event()
        self.processed = 0  # số job đã xử lý xong (thành công hoặc lỗi), tiện cho test/giám sát
        self.hard_exit_required = False  # True khi còn thread không huỷ được (job quá hạn)

    # ------------------------------------------------------------------ vòng đời

    def request_stop(self) -> None:
        if not self._stopping.is_set():
            _log.info("Worker %s nhận lệnh dừng", self.worker_id)
        self._stopping.set()
        self._wake.set()

    async def run(self, install_signal_handlers: bool = True) -> None:
        if install_signal_handlers:
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGTERM, signal.SIGINT):
                with contextlib.suppress(NotImplementedError):  # Windows không hỗ trợ
                    loop.add_signal_handler(sig, self.request_stop)

        for hook in self.registry.startup_hooks:
            result = hook()
            if inspect.isawaitable(result):
                await result

        kinds = self.config.kinds or self.registry.kinds
        _log.info("Worker %s bắt đầu, kinds=%s, concurrency=%d", self.worker_id, kinds, self.config.concurrency)

        listener = await self._start_listener()
        consumers = [
            asyncio.create_task(self._consume(), name=f"consumer-{i}") for i in range(self.config.concurrency)
        ]
        reaper = asyncio.create_task(self._reap_loop(), name="reaper")
        try:
            await self._stopping.wait()
        finally:
            _, pending = await asyncio.wait(consumers, timeout=self.config.shutdown_grace)
            for task in pending:  # hết thời gian chờ: huỷ, job được trả về hàng đợi
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            reaper.cancel()
            await asyncio.gather(reaper, return_exceptions=True)
            await self._stop_listener(listener)
            _log.info("Worker %s đã dừng", self.worker_id)

    # ----------------------------------------------------------------- consumer

    async def _consume(self) -> None:
        kinds = self.config.kinds or self.registry.kinds
        while not self._stopping.is_set():
            try:
                job = await queue.claim_next(self.session_factory, self.worker_id, kinds)
            except Exception:  # noqa: BLE001 — mất kết nối DB tạm thời: chờ rồi thử lại
                _log.exception("Lỗi khi nhận job")
                await self._idle_wait()
                continue
            if job is None:
                await self._idle_wait()
                continue
            await self._execute(job)

    async def _idle_wait(self) -> None:
        """Ngủ tới khi có NOTIFY job mới, có lệnh dừng, hoặc hết poll_interval."""
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._wake.wait(), timeout=self.config.poll_interval)
        if not self._stopping.is_set():
            self._wake.clear()

    async def _execute(self, job: queue.ClaimedJob) -> None:
        handler = self.registry.get(job.kind)
        if handler is None:
            await queue.mark_failed(
                self.session_factory, job, self.worker_id, f"Không có handler cho kind '{job.kind}'", retryable=False
            )
            return

        ctx = JobContext(
            job_id=job.id,
            kind=job.kind,
            payload=job.payload,
            attempt=job.attempts,
            max_attempts=job.max_attempts,
            worker_id=self.worker_id,
        )
        _log.info("Bắt đầu job %s (%s) lần %d/%d", job.id, job.kind, job.attempts, job.max_attempts)
        beat = asyncio.create_task(self._heartbeat_loop(job.id))
        try:
            await asyncio.wait_for(handler(ctx), timeout=self.config.job_timeout)
        except asyncio.CancelledError:
            # Worker bị tắt khi job chưa xong → trả job về hàng đợi, không tính lượt
            await asyncio.shield(queue.release(self.session_factory, job, self.worker_id))
            _log.warning("Job %s bị dừng giữa chừng, đã trả về hàng đợi", job.id)
            raise
        except PermanentJobError as exc:
            await queue.mark_failed(self.session_factory, job, self.worker_id, str(exc), retryable=False)
            _log.warning("Job %s lỗi vĩnh viễn: %s", job.id, exc)
        except asyncio.TimeoutError:
            msg = f"Quá thời gian chạy ({self.config.job_timeout:g}s)"
            retry = await queue.mark_failed(self.session_factory, job, self.worker_id, msg)
            _log.error("Job %s: %s, retry=%s", job.id, msg, retry)
            if self.config.exit_after_timeout:
                # Code đồng bộ chạy trong thread (Docling) không huỷ được: thread vẫn chạy
                # và giữ CPU/RAM. Thoát process để Docker khởi động lại worker sạch sẽ.
                self.hard_exit_required = True
                self.request_stop()
        except Exception as exc:  # noqa: BLE001
            detail = f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=20)}"
            retry = await queue.mark_failed(self.session_factory, job, self.worker_id, detail)
            _log.exception("Job %s lỗi, retry=%s", job.id, retry)
        else:
            await queue.mark_succeeded(self.session_factory, job.id, self.worker_id)
            _log.info("Xong job %s (%s)", job.id, job.kind)
        finally:
            beat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await beat
            self.processed += 1

    async def _heartbeat_loop(self, job_id: uuid.UUID) -> None:
        interval = max(self.config.lock_timeout.total_seconds() / 3, 1.0)
        while True:
            await asyncio.sleep(interval)
            try:
                if not await queue.heartbeat(self.session_factory, job_id, self.worker_id):
                    _log.warning("Job %s không còn thuộc worker này (đã bị thu hồi)", job_id)
                    return
            except Exception:  # noqa: BLE001
                _log.exception("Heartbeat lỗi cho job %s", job_id)

    # ------------------------------------------------------------------- reaper

    async def _reap_loop(self) -> None:
        while not self._stopping.is_set():
            try:
                requeued, failed = await queue.requeue_stale(self.session_factory, self.config.lock_timeout)
                if requeued or failed:
                    _log.warning("Thu hồi job mồ côi: %d đưa lại hàng đợi, %d chuyển failed", requeued, failed)
            except Exception:  # noqa: BLE001
                _log.exception("Reaper lỗi")
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stopping.wait(), timeout=self.config.reap_interval)

    # ----------------------------------------------------------- LISTEN/NOTIFY

    async def _start_listener(self) -> tuple[AsyncConnection, Any] | None:
        """Postgres: LISTEN để được đánh thức ngay khi có job. DB khác: chỉ polling."""
        if self.engine is None or self.engine.dialect.name != "postgresql":
            return None
        try:
            conn = await self.engine.connect()
            raw = await conn.get_raw_connection()
            pg = raw.driver_connection  # asyncpg.Connection

            def _on_notify(*_: Any) -> None:
                self._wake.set()

            await pg.add_listener(queue.NOTIFY_CHANNEL, _on_notify)
            return conn, _on_notify
        except Exception:  # noqa: BLE001
            _log.exception("Không LISTEN được, chuyển sang polling %ss", self.config.poll_interval)
            return None

    async def _stop_listener(self, listener: tuple[AsyncConnection, Any] | None) -> None:
        if listener is None:
            return
        conn, callback = listener
        with contextlib.suppress(Exception):
            raw = await conn.get_raw_connection()
            await raw.driver_connection.remove_listener(queue.NOTIFY_CHANNEL, callback)
        await conn.close()


# --------------------------------------------------------------------- entrypoint


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Worker chạy job nền")
    parser.add_argument("--kinds", default=None, help="Danh sách kind, ngăn cách bởi dấu phẩy")
    parser.add_argument("--concurrency", type=int, default=None)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    from app.core.config import settings
    from app.core.database import AsyncSessionLocal, engine

    logging.basicConfig(
        level=getattr(settings, "LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    for module in TASK_MODULES:
        importlib.import_module(module)  # đăng ký handler + startup hook

    args = _parse_args(argv)
    # getattr để chạy được ngay cả khi Settings chưa khai báo đủ các field WORKER_*
    config = WorkerConfig(
        concurrency=args.concurrency or getattr(settings, "WORKER_CONCURRENCY", 1),
        poll_interval=getattr(settings, "WORKER_POLL_INTERVAL", 5.0),
        job_timeout=getattr(settings, "WORKER_JOB_TIMEOUT", 3600.0),
        lock_timeout=timedelta(seconds=getattr(settings, "WORKER_LOCK_TIMEOUT", 600)),
        shutdown_grace=getattr(settings, "WORKER_SHUTDOWN_GRACE", 120.0),
        kinds=[k.strip() for k in args.kinds.split(",")] if args.kinds else None,
    )
    worker = Worker(AsyncSessionLocal, registry, config, engine=engine)
    # Không dùng asyncio.run(): nó chờ mọi thread của executor kết thúc, mà thread Docling
    # của job quá hạn có thể chạy thêm rất lâu → process không thoát được.
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(worker.run())
    finally:
        if worker.hard_exit_required:
            _log.error("Thoát cứng (exit 3) để bỏ thread còn treo; Docker sẽ khởi động lại worker")
            logging.shutdown()
            os._exit(3)
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()


if __name__ == "__main__":
    main()
