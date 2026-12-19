"""Registry: ánh xạ kind → hàm xử lý job.

Module nghiệp vụ khai báo handler trong file tasks.py của nó:

    @registry.handler("knowledge.ingest")
    async def handle_ingest(ctx: JobContext) -> None: ...

Worker import các module tasks (xem TASK_MODULES trong app/worker.py) để handler
được đăng ký. Web không cần import tasks, chỉ cần enqueue theo kind.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any


class PermanentJobError(Exception):
    """Lỗi không thể khắc phục bằng chạy lại (file mất, định dạng không hỗ trợ...).
    Job bị đánh dấu failed ngay, không retry."""


@dataclass(slots=True)
class JobContext:
    job_id: uuid.UUID
    kind: str
    payload: dict[str, Any]
    attempt: int  # lần chạy hiện tại, bắt đầu từ 1
    max_attempts: int
    worker_id: str
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def is_last_attempt(self) -> bool:
        return self.attempt >= self.max_attempts


JobHandler = Callable[[JobContext], Awaitable[None]]


StartupHook = Callable[[], Awaitable[None] | None]


class JobRegistry:
    def __init__(self) -> None:
        self._handlers: dict[str, JobHandler] = {}
        self.startup_hooks: list[StartupHook] = []

    def on_startup(self, fn: StartupHook) -> StartupHook:
        """Hàm chạy 1 lần khi worker khởi động (khởi tạo engine, nạp sẵn model...)."""
        self.startup_hooks.append(fn)
        return fn

    def handler(self, kind: str) -> Callable[[JobHandler], JobHandler]:
        def decorator(fn: JobHandler) -> JobHandler:
            if kind in self._handlers:
                raise ValueError(f"Job kind '{kind}' đã được đăng ký")
            self._handlers[kind] = fn
            return fn

        return decorator

    def get(self, kind: str) -> JobHandler | None:
        return self._handlers.get(kind)

    @property
    def kinds(self) -> list[str]:
        return sorted(self._handlers)


registry = JobRegistry()  # registry dùng chung toàn app
