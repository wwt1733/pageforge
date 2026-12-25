"""File to ordered, bounded text units. Keep heavyweight imports in a child process."""

import math
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

SUPPORTED = frozenset({"pdf", "docx", "pptx", "xlsx", "txt", "png", "jpg", "jpeg"})
MAX_UNITS = 500
MAX_TEXT = 500_000
MAX_PIXELS = 20_000_000
MAX_EXPANDED = 100 * 1024**2


class InvalidDocument(Exception):
    """A non-retryable, safe-to-display parser error code."""


@dataclass(frozen=True)
class Unit:
    number: int
    total: int
    title: str
    text: str
    method: str


def validate_container(path: Path, kind: str) -> None:
    with path.open("rb") as f:
        magic = f.read(16)
    if kind not in SUPPORTED:
        raise InvalidDocument("unsupported_format")
    if not magic:
        raise InvalidDocument("empty_file")
    signatures = {
        "pdf": b"%PDF-",
        "png": b"\x89PNG\r\n\x1a\n",
        "jpg": b"\xff\xd8\xff",
        "jpeg": b"\xff\xd8\xff",
    }
    if kind in signatures and not magic.startswith(signatures[kind]):
        raise InvalidDocument("format_mismatch")
    if kind == "txt" and (
        magic.startswith(b"PK\x03\x04") or b"\x00" in magic or magic.startswith(b"%PDF-")
    ):
        raise InvalidDocument("format_mismatch")
    main = {"docx": "word/document.xml", "pptx": "ppt/presentation.xml", "xlsx": "xl/workbook.xml"}
    if kind not in main:
        return
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            if main[kind] not in names or "[Content_Types].xml" not in names:
                raise InvalidDocument("format_mismatch")
            items = z.infolist()
            if (
                len(items) > 3000
                or len(names) != len(items)
                or sum(i.file_size for i in items) > MAX_EXPANDED
            ):
                raise InvalidDocument("archive_limits")
            for item in items:
                parts = PurePosixPath(item.filename.replace("\\", "/"))
                if (
                    item.flag_bits & 1
                    or parts.is_absolute()
                    or ".." in parts.parts
                    or item.filename.lower().endswith("vbaproject.bin")
                ):
                    raise InvalidDocument("unsafe_archive")
                if item.file_size > max(1024**2, item.compress_size * 250):
                    raise InvalidDocument("archive_limits")
    except zipfile.BadZipFile as exc:
        raise InvalidDocument("invalid_archive") from exc


def check_count(n: int):
    if not 1 <= n <= MAX_UNITS:
        raise InvalidDocument("unit_limit")


def clean(text: str) -> str:
    if len(text) > MAX_TEXT:
        raise InvalidDocument("text_limit")
    return text.replace("\x00", "").replace("\r\n", "\n").strip()


def table(rows):
    buf = []
    size = 0
    for row in rows:
        if len(row) > 200 or len(buf) >= 10000:
            raise InvalidDocument("table_limit")
        cells = [
            str(v if v is not None else "").strip().replace("|", r"\|").replace("\n", " ") for v in row
        ]
        line = "| " + " | ".join(cells) + " |"
        size += len(line)
        if size > MAX_TEXT:
            raise InvalidDocument("text_limit")
        if not buf:
            buf += [line, "| " + " | ".join(["---"] * len(cells)) + " |"]
        else:
            buf.append(line)
    return "\n".join(buf)


class Reader:
    def __init__(self):
        self.model = None

    def __call__(self, image) -> str:
        try:
            import numpy as np
            from rapidocr_onnxruntime import RapidOCR
        except ImportError as e:
            raise InvalidDocument("ocr_dependency_missing") from e
        if self.model is None:
            self.model = RapidOCR(intra_op_num_threads=1, inter_op_num_threads=1)
        frame = np.ascontiguousarray(np.asarray(image.convert("RGB"))[:, :, ::-1])
        result, _ = self.model(frame)
        return clean("\n".join(line[1] for line in result or []))


def pdf_pages(path: Path, ocr: bool, reader: Callable) -> Iterator[Unit]:
    import pypdfium2 as pdfium

    with pdfium.PdfDocument(path) as doc:
        check_count(len(doc))
        for idx in range(len(doc)):
            page = doc[idx]
            try:
                layer = page.get_textpage()
                try:
                    text = clean(layer.get_text_bounded())
                finally:
                    layer.close()
                method = "pdf-text" if text else "blank"
                if not text and ocr:
                    w, h = page.get_size()
                    if not (w > 0 and h > 0 and math.isfinite(w * h)):
                        raise InvalidDocument("invalid_dimensions")
                    scale = min(2.2, math.sqrt(MAX_PIXELS / (w * h)), 8192 / max(w, h))
                    if scale < 0.01:
                        raise InvalidDocument("image_limit")
                    bitmap = page.render(scale=scale)
                    try:
                        text = reader(bitmap.to_pil())
                    finally:
                        bitmap.close()
                    method = "ocr" if text else "blank"
                yield Unit(idx + 1, len(doc), f"第 {idx + 1} 页", text, method)
            finally:
                page.close()


def office(path: Path, kind: str) -> Iterator[Unit]:
    if kind == "docx":
        from docx import Document
        from docx.table import Table

        chunks = []
        for item in Document(path).iter_inner_content():
            if isinstance(item, Table):
                chunks.append(table([c.text for c in r.cells] for r in item.rows))
            elif item.text.strip():
                chunks.append(item.text)
        yield Unit(1, 1, "文档正文", clean("\n\n".join(chunks)), "docx")
    elif kind == "pptx":
        from pptx import Presentation

        slides = Presentation(path).slides
        check_count(len(slides))
        for n, slide in enumerate(slides, 1):
            chunks = []
            for shape in slide.shapes:
                if shape.has_table:
                    chunks.append(table([c.text for c in row.cells] for row in shape.table.rows))
                elif shape.has_text_frame:
                    chunks.append(shape.text)
            yield Unit(n, len(slides), f"幻灯片 {n}", clean("\n\n".join(chunks)), "pptx")
    else:
        from openpyxl import load_workbook

        with path.open("rb") as f:
            book = load_workbook(f, read_only=True, data_only=True, keep_links=False)
            try:
                check_count(len(book.worksheets))
                for n, sheet in enumerate(book.worksheets, 1):
                    if (sheet.max_row or 0) > 10000 or (sheet.max_column or 0) > 200:
                        raise InvalidDocument("table_limit")
                    content = table(sheet.iter_rows(values_only=True))
                    yield Unit(n, len(book.worksheets), sheet.title, clean(content), "xlsx")
            finally:
                book.close()


def parse(path: Path, kind: str, ocr: bool = False) -> Iterator[Unit]:
    validate_container(path, kind)
    read = Reader()
    if kind == "pdf":
        yield from pdf_pages(path, ocr, read)
    elif kind in {"docx", "pptx", "xlsx"}:
        yield from office(path, kind)
    elif kind == "txt":
        try:
            text = path.read_text("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise InvalidDocument("invalid_utf8") from exc
        parts = text.split("\f")
        check_count(len(parts))
        for n, part in enumerate(parts, 1):
            yield Unit(n, len(parts), f"文本段 {n}", clean(part), "text")
    else:
        if not ocr:
            raise InvalidDocument("ocr_required")
        from PIL import Image, ImageOps

        with Image.open(path) as image:
            if image.width * image.height > MAX_PIXELS or max(image.size) > 12000:
                raise InvalidDocument("image_limit")
            text = read(ImageOps.exif_transpose(image))
            yield Unit(1, 1, "图像识别", text, "ocr" if text else "blank")
