"""Lưu file gốc của tài liệu Knowledge.

Thiết kế 2 pha để vừa đọc vừa kiểm tra file mà không nạp cả file vào RAM:

1. ``stage()``  : ghi stream vào file tạm ``.staging/<uuid>.part``, đồng thời tính
                  SHA-256, đếm size và giữ lại vài KB đầu để nhận diện loại file.
                  Vượt quá ``max_size`` thì xoá file tạm và raise ``FileTooLargeError``.
2. ``commit()`` : sau khi service đã kiểm tra xong (loại file, trùng checksum...)
                  thì đổi tên file tạm sang vị trí chính thức (``os.replace`` là atomic).
   ``discard()``: file bị từ chối thì xoá file tạm.

Key lưu file (``storage_path`` trong DB) luôn do server sinh ra, dạng
``<kb_id>/<document_id>.<ext>``. Tên file client gửi lên KHÔNG bao giờ được dùng
làm đường dẫn, để tránh path traversal (vd ``../../etc/passwd``).
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from uuid import uuid4

HEAD_SIZE = 8 * 1024  # số byte đầu giữ lại để sniff loại file


class FileTooLargeError(Exception):
    """File vượt quá dung lượng cho phép."""


@dataclass
class StagedFile:
    """File đã ghi tạm, chờ service quyết định giữ hay bỏ."""

    temp_path: Path
    size: int
    sha256: str
    head: bytes = field(repr=False)


class FileStorage(Protocol):
    async def stage(self, chunks: AsyncIterator[bytes], max_size: int) -> StagedFile: ...
    async def commit(self, staged: StagedFile, key: str) -> str: ...
    async def discard(self, staged: StagedFile) -> None: ...
    async def read_bytes(self, key: str) -> bytes: ...
    async def delete(self, key: str) -> None: ...


class LocalFileStorage:
    """Lưu file trên ổ đĩa (volume ``knowledge_files`` trong docker-compose).

    Sau này đổi sang S3/MinIO chỉ cần viết class mới cùng interface ``FileStorage``.
    """

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()
        self.staging_dir = self.root / ".staging"
        self.staging_dir.mkdir(parents=True, exist_ok=True)

    # ---------- helpers ----------
    def _resolve(self, key: str) -> Path:
        """Đổi key thành đường dẫn tuyệt đối và chắc chắn nó nằm trong ``root``."""
        path = (self.root / key).resolve()
        if self.root not in path.parents:
            raise ValueError(f"Storage key không hợp lệ: {key!r}")
        return path

    # ---------- pha 1: ghi tạm ----------
    async def stage(self, chunks: AsyncIterator[bytes], max_size: int) -> StagedFile:
        temp_path = self.staging_dir / f"{uuid4().hex}.part"
        hasher = hashlib.sha256()
        size = 0
        head = bytearray()

        fh = await asyncio.to_thread(open, temp_path, "wb")
        try:
            async for chunk in chunks:
                size += len(chunk)
                if size > max_size:
                    raise FileTooLargeError(f"File vượt quá {max_size} bytes")
                hasher.update(chunk)
                if len(head) < HEAD_SIZE:
                    head.extend(chunk[: HEAD_SIZE - len(head)])
                # Ghi file là I/O chặn, đẩy sang thread để không khoá event loop.
                await asyncio.to_thread(fh.write, chunk)
        except BaseException:
            await asyncio.to_thread(fh.close)
            await asyncio.to_thread(temp_path.unlink, True)
            raise
        await asyncio.to_thread(fh.close)

        return StagedFile(temp_path=temp_path, size=size, sha256=hasher.hexdigest(), head=bytes(head))

    # ---------- pha 2: giữ hoặc bỏ ----------
    async def commit(self, staged: StagedFile, key: str) -> str:
        final_path = self._resolve(key)
        await asyncio.to_thread(final_path.parent.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(os.replace, staged.temp_path, final_path)
        return key

    async def discard(self, staged: StagedFile) -> None:
        await asyncio.to_thread(staged.temp_path.unlink, True)

    # ---------- dùng sau khi đã lưu ----------
    async def read_bytes(self, key: str) -> bytes:
        return await asyncio.to_thread(self._resolve(key).read_bytes)

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._resolve(key).unlink, True)
