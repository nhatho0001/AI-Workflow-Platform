# server/app/ai/rag/loaders/docling_loader.py
"""Chuyển PDF / ảnh / DOCX / XLSX / PPTX sang Markdown + tách ảnh.

Ảnh nhúng (trong DOCX, PPTX, XLSX và vùng hình của PDF) được xử lý giống nhau:
lưu PNG, OCR chữ bên trong và (tùy chọn) nhờ VLM mô tả, rồi chèn kết quả vào
Markdown ngay dưới link ảnh, để chunk/embedding của RAG không bỏ sót nội dung ảnh.

Lý do tự làm bước này thay vì dùng option có sẵn của Docling:
- DOCX/XLSX/PPTX đi qua SimplePipeline: chỉ đọc XML, không có bước OCR.
- Enrichment (picture description) trên SimplePipeline còn lỗi ở một số bản
  (docling issue #3867), nên không dựa vào đó.
- Với PDF, chữ nằm trong vùng hình thường cũng không được xuất ra Markdown.
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import EasyOcrOptions, PdfPipelineOptions
from docling.document_converter import (
    DocumentConverter,
    ImageFormatOption,
    PdfFormatOption,
)
from docling_core.types.doc import DoclingDocument, ImageRefMode, PictureItem
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage
from PIL import Image

_log = logging.getLogger(__name__)

PLACEHOLDER = "<!-- image -->"
_MD_TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$", re.MULTILINE)
MIN_IMAGE_SIDE = 64  # bỏ qua icon, bullet, logo nhỏ (px)
OCR_LANGS = ["vi", "en"]
MIN_OCR_CONFIDENCE = 0.4  # dòng OCR dưới ngưỡng này thường là rác (nét vẽ, hoa văn)
MAX_OCR_CHARS = 4000  # trần chữ OCR cho 1 ảnh
DESCRIBE_PROMPT = (
    "Mô tả ngắn gọn hình này bằng tiếng Việt cho mục đích tra cứu (phần mô tả tối đa 120 từ). "
    "Nếu là biểu đồ/sơ đồ: nêu tiêu đề, các nhãn và số liệu chính. "
    "Nếu hình là ảnh chụp một BẢNG: chép lại thành bảng Markdown, bắt đầu ở dòng mới, "
    "dòng đầu là tên cột."
)

# Hàm mô tả ảnh do lớp AI service truyền vào, để loader không phụ thuộc provider.
DescribeImageFn = Callable[[Image.Image], Awaitable[str]]


@dataclass
class ParsedImage:
    path: Path
    ocr_text: str = ""
    description: str = ""


@dataclass
class ParsedDocument:
    markdown_path: Path
    images: list[ParsedImage] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Khởi tạo converter + OCR reader (load lazy, dùng chung cả process)
# ---------------------------------------------------------------------------

_converter: DocumentConverter | None = None
_ocr_reader: Any = None
_lock = asyncio.Semaphore(1)  # Docling/EasyOCR nặng CPU-RAM → chạy tuần tự


def _get_converter() -> DocumentConverter:
    global _converter
    if _converter is None:
        opts = PdfPipelineOptions()
        opts.do_ocr = True  # hybrid: OCR vùng bitmap; trang scan → OCR cả trang
        opts.ocr_options = EasyOcrOptions(lang=OCR_LANGS)
        opts.do_table_structure = True
        opts.generate_picture_images = True  # PDF cần cờ này mới crop được ảnh
        opts.images_scale = 2.0
        _converter = DocumentConverter(
            allowed_formats=[
                InputFormat.PDF,
                InputFormat.IMAGE,
                InputFormat.DOCX,
                InputFormat.XLSX,
                InputFormat.PPTX,
            ],
            format_options={
                InputFormat.PDF: PdfFormatOption(pipeline_options=opts),
                InputFormat.IMAGE: ImageFormatOption(pipeline_options=opts),
            },
        )
    return _converter


def _get_ocr_reader() -> Any:
    """EasyOCR reader riêng cho ảnh nhúng. Dùng chung thư mục model offline với Docling."""
    global _ocr_reader
    if _ocr_reader is None:
        import easyocr

        kwargs: dict[str, Any] = {}
        artifacts = os.environ.get("DOCLING_ARTIFACTS_PATH")
        if artifacts:
            kwargs = {
                "model_storage_directory": str(Path(artifacts) / "EasyOcr"),
                "download_enabled": False,
            }
        _ocr_reader = easyocr.Reader(OCR_LANGS, gpu=False, **kwargs)
    return _ocr_reader


# ---------------------------------------------------------------------------
# Các bước đồng bộ (chạy trong thread)
# ---------------------------------------------------------------------------


def _convert_and_collect(
    src: Path, img_dir: Path
) -> tuple[DoclingDocument, list[tuple[Path, Image.Image | None]]]:
    """Convert tài liệu và lấy ảnh theo đúng thứ tự đọc (khớp thứ tự placeholder)."""
    doc = _get_converter().convert(src).document
    img_dir.mkdir(parents=True, exist_ok=True)

    pictures: list[tuple[Path, Image.Image | None]] = []
    for item, _level in doc.iterate_items():
        if not isinstance(item, PictureItem):
            continue
        idx = len(pictures) + 1
        path = img_dir / f"{src.stem}-img-{idx:03d}.png"
        img = item.get_image(doc)  # None nếu ảnh không đọc được (vd: EMF/WMF)
        if img is not None:
            img = img.convert("RGB")
            img.save(path, "PNG")
        # Vẫn append khi img None để giữ khớp thứ tự với placeholder
        pictures.append((path, img))
    return doc, pictures


def _ocr(img: Image.Image) -> str:
    """OCR ảnh nhúng: bỏ dòng tin cậy thấp / quá ngắn, sắp theo thứ tự đọc, giới hạn độ dài."""
    if min(img.size) < MIN_IMAGE_SIDE:
        return ""
    # detail=1, paragraph=False → mỗi kết quả là (bbox, text, confidence)
    results = _get_ocr_reader().readtext(np.array(img), detail=1, paragraph=False)
    # Sắp theo dòng (y, gom nhóm 12px) rồi theo x: trên xuống, trái sang phải
    results.sort(key=lambda r: (round(r[0][0][1] / 12), r[0][0][0]))
    lines = [
        text.strip()
        for _bbox, text, conf in results
        if conf >= MIN_OCR_CONFIDENCE and len(text.strip()) >= 2
    ]
    out = "\n".join(lines)
    if len(out) > MAX_OCR_CHARS:  # ảnh "dày chữ": cắt bớt, phần chính nên lấy từ mô tả VLM
        out = out[:MAX_OCR_CHARS].rsplit("\n", 1)[0] + "\n… (đã cắt bớt chữ OCR)"
    return out


def _render_image_block(img: ParsedImage, md_dir: Path, idx: int) -> str:
    parts: list[str] = []
    if img.path.exists():
        parts.append(f"![Hình {idx}]({img.path.relative_to(md_dir).as_posix()})")
    if img.description:
        parts.append(f"*Mô tả hình {idx}:* {img.description}")
    if img.ocr_text:
        quoted = "\n".join(f"> {line}" for line in img.ocr_text.splitlines())
        parts.append(f"*Chữ trong hình {idx}:*\n\n{quoted}")
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# API chính
# ---------------------------------------------------------------------------


async def convert_to_markdown(
    src: Path,
    out_dir: Path,
    describe_image: DescribeImageFn | None = None,
) -> ParsedDocument:
    """Convert 1 file → Markdown (kèm OCR + mô tả cho mọi ảnh nhúng)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    img_dir = out_dir / "images"

    # 1) Bước nặng CPU: convert + OCR ảnh, giới hạn 1 job một lúc
    async with _lock:
        doc, pictures = await asyncio.to_thread(_convert_and_collect, src, img_dir)
        md: str = await asyncio.to_thread(
            doc.export_to_markdown,
            image_mode=ImageRefMode.PLACEHOLDER,
            image_placeholder=PLACEHOLDER,
        )
        images: list[ParsedImage] = []
        for path, img in pictures:
            parsed = ParsedImage(path=path)
            if img is not None:
                parsed.ocr_text = await asyncio.to_thread(_ocr, img)
            images.append(parsed)

    # 2) Bước gọi mạng: mô tả ảnh bằng VLM (lỗi thì bỏ qua, không làm hỏng cả file)
    if describe_image is not None:
        for parsed, (_path, img) in zip(images, pictures, strict=True):
            if img is None or min(img.size) < MIN_IMAGE_SIDE:
                continue
            try:
                parsed.description = (await describe_image(img)).strip()
                # VLM đã chép ảnh thành bảng Markdown → bỏ chữ OCR (trùng và kém chính xác hơn)
                if _MD_TABLE_ROW_RE.search(parsed.description):
                    parsed.ocr_text = ""
            except Exception:  # noqa: BLE001
                _log.warning("Mô tả ảnh thất bại: %s", parsed.path, exc_info=True)

    # 3) Chèn lần lượt: placeholder thứ i ↔ ảnh thứ i (cùng thứ tự đọc)
    for i, parsed in enumerate(images, start=1):
        block = _render_image_block(parsed, out_dir, i)
        if PLACEHOLDER in md:
            md = md.replace(PLACEHOLDER, block, 1)
        elif block:
            md += f"\n\n{block}"  # phòng hờ lệch thứ tự: không làm mất ảnh
    md = md.replace(PLACEHOLDER, "")

    md_path = out_dir / f"{src.stem}.md"
    md_path.write_text(md, encoding="utf-8")
    return ParsedDocument(markdown_path=md_path, images=images)


def make_langchain_describer(chat_model: BaseChatModel) -> DescribeImageFn:
    """Tạo hàm mô tả ảnh từ chat model đa phương thức của AI service (GPT-4o, Claude, Gemini...)."""

    async def _describe(img: Image.Image) -> str:
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode()
        msg = HumanMessage(
            content=[
                {"type": "text", "text": DESCRIBE_PROMPT},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
            ]
        )
        result = await chat_model.ainvoke([msg])
        return result.content if isinstance(result.content, str) else str(result.content)

    return _describe
