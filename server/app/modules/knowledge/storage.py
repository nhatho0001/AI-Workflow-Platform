"""Storage dùng chung giữa web và worker (cùng 1 volume Docker, mount ở STORAGE_DIR).

    STORAGE_DIR/
      uploads/<knowledge_base_id>/<document_id>.<ext>   # file gốc (web ghi)
      parsed/<document_id>/<tên>.md + images/            # kết quả Docling (worker ghi)
"""

from __future__ import annotations

import asyncio
import shutil
import uuid
from pathlib import Path

from fastapi import HTTPException, UploadFile, status
from app.core.storage import LocalFileStorage
from app.core.config import settings

ALLOWED_EXTENSIONS = {".pdf", ".docx", ".xlsx", ".pptx", ".png", ".jpg", ".jpeg", ".tif", ".tiff"}
LEGACY_EXTENSIONS = {".doc": ".docx", ".xls": ".xlsx", ".ppt": ".pptx"}
_CHUNK_BYTES = 1024 * 1024
_file_store : LocalFileStorage | None = None
def init_file_store() -> LocalFileStorage:
    global _file_store
    _file_store = LocalFileStorage(settings.KNOWLEDGE_STORAGE_DIR)
    return _file_store

def get_file_store() -> LocalFileStorage : 
    return _file_store

def storage_root() -> Path:
    return Path(getattr(settings, "STORAGE_DIR", "./storage")).resolve()


def upload_path(knowledge_base_id: uuid.UUID, document_id: uuid.UUID, ext: str) -> Path:
    return storage_root() / "uploads" / str(knowledge_base_id) / f"{document_id}{ext}"


def parsed_dir(document_id: uuid.UUID) -> Path:
    return storage_root() / "parsed" / str(document_id)


def validate_extension(filename: str | None) -> str:
    ext = Path(filename or "").suffix.lower()
    if ext in LEGACY_EXTENSIONS:
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            f"Định dạng {ext} cũ không hỗ trợ, hãy lưu lại thành {LEGACY_EXTENSIONS[ext]}",
        )
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, f"Không hỗ trợ định dạng '{ext}'")
    return ext


async def save_upload(file: UploadFile, dest: Path, max_bytes: int) -> int:
    """Ghi file theo từng khối 1MB, chặn file quá lớn. Ghi ra .part rồi đổi tên một lần,
    nên worker không bao giờ đọc phải file ghi dở."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    size = 0
    try:
        with tmp.open("wb") as fh:
            while chunk := await file.read(_CHUNK_BYTES):
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(
                        status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        f"File vượt quá {max_bytes // (1024 * 1024)} MB",
                    )
                await asyncio.to_thread(fh.write, chunk)
        tmp.replace(dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return size


def remove_document_files(file_path: str | Path, document_id: uuid.UUID) -> None:
    Path(file_path).unlink(missing_ok=True)
    shutil.rmtree(parsed_dir(document_id), ignore_errors=True)
