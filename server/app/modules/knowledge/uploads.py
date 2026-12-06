"""Các hàm xử lý file upload, không đụng tới DB.

- ``iter_upload``       : đọc ``UploadFile`` theo từng khúc (không nạp cả file vào RAM).
- ``sanitize_filename`` : làm sạch tên file client gửi, chỉ để HIỂN THỊ.
- ``detect_mime``       : xác định loại file bằng đuôi file + magic bytes,
                          không tin ``content_type`` do client gửi.
- ``build_storage_key`` : sinh đường dẫn lưu file do server quyết định.
"""

from __future__ import annotations

import codecs
import re
import unicodedata
from collections.abc import AsyncIterator
from dataclasses import dataclass
from uuid import UUID

from fastapi import UploadFile

READ_CHUNK_SIZE = 1024 * 1024  # 1 MB mỗi lần đọc
MAX_FILENAME_LENGTH = 255


@dataclass(frozen=True)
class SupportedType:
    mime: str
    ext: str


# Đuôi file được hỗ trợ -> MIME chuẩn. Muốn thêm loại mới: thêm 1 dòng ở đây,
# thêm nhánh kiểm tra trong ``_content_matches`` và thêm loader trong app/ai/rag/loaders.py.
SUPPORTED_TYPES: dict[str, SupportedType] = {
    ".pdf": SupportedType("application/pdf", ".pdf"),
    ".docx": SupportedType(
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document", ".docx"
    ),
    ".txt": SupportedType("text/plain", ".txt"),
    ".md": SupportedType("text/markdown", ".md"),
}
MIME_TO_EXT: dict[str, str] = {t.mime: t.ext for t in SUPPORTED_TYPES.values()}

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


async def iter_upload(upload: UploadFile, chunk_size: int = READ_CHUNK_SIZE) -> AsyncIterator[bytes]:
    """Đọc file upload theo từng khúc ``chunk_size`` byte."""
    await upload.seek(0)
    while chunk := await upload.read(chunk_size):
        yield chunk


def sanitize_filename(raw: str | None) -> str:
    """Làm sạch tên file để lưu vào cột ``documents.file_name`` và hiển thị.

    - Chuẩn hoá Unicode về NFC: tiếng Việt từ macOS thường ở dạng NFD
      ("ệ" bị tách thành "e" + dấu), nếu không chuẩn hoá thì tìm kiếm/so sánh sẽ lệch.
    - Bỏ phần thư mục (cả ``/`` lẫn ``\\``), bỏ ký tự điều khiển.
    - Giới hạn độ dài nhưng giữ lại đuôi file.
    """
    name = unicodedata.normalize("NFC", raw or "")
    name = re.split(r"[\\/]", name)[-1]
    name = _CONTROL_CHARS.sub("", name).strip().strip(".")
    if not name:
        return "unnamed"
    if len(name) > MAX_FILENAME_LENGTH:
        stem, dot, ext = name.rpartition(".")
        if dot and len(ext) <= 10:
            name = stem[: MAX_FILENAME_LENGTH - len(ext) - 1] + "." + ext
        else:
            name = name[:MAX_FILENAME_LENGTH]
    return name


def _file_ext(file_name: str) -> str:
    _, dot, ext = file_name.rpartition(".")
    return f".{ext.lower()}" if dot else ""


def _looks_like_utf8_text(head: bytes) -> bool:
    """Văn bản thuần: không có byte NUL và giải mã được UTF-8.

    Dùng incremental decoder với ``final=False`` vì ``head`` có thể cắt ngang
    giữa một ký tự nhiều byte (vd chữ "ệ" = 3 byte) ở cuối.
    """
    if b"\x00" in head:
        return False
    try:
        codecs.getincrementaldecoder("utf-8")().decode(head, final=False)
    except UnicodeDecodeError:
        return False
    return True


def _content_matches(ext: str, head: bytes) -> bool:
    if ext == ".pdf":
        return head.startswith(b"%PDF-")
    if ext == ".docx":
        # DOCX là file ZIP. Kiểm tra sâu hơn (có word/document.xml không) để loader
        # làm, nếu sai thì document chuyển sang failed với lỗi rõ ràng.
        return head.startswith(b"PK\x03\x04")
    if ext in (".txt", ".md"):
        return _looks_like_utf8_text(head)
    return False


def detect_mime(file_name: str, head: bytes) -> str | None:
    """Trả MIME chuẩn nếu file được hỗ trợ và nội dung khớp đuôi file, ngược lại ``None``."""
    ext = _file_ext(file_name)
    supported = SUPPORTED_TYPES.get(ext)
    if supported is None or not _content_matches(ext, head):
        return None
    return supported.mime


def build_storage_key(kb_id: UUID, document_id: UUID, mime: str) -> str:
    """Đường dẫn lưu file do server sinh: ``<kb_id>/<document_id>.<ext>``."""
    return f"{kb_id}/{document_id}{MIME_TO_EXT[mime]}"
