"""File parsing utilities for importing documents into the Task Planning Agent."""

from __future__ import annotations

import io
from pathlib import Path

from docx import Document
from pypdf import PdfReader

SUPPORTED_EXTENSIONS = {".txt", ".md", ".csv", ".json", ".log", ".pdf", ".docx"}
MAX_TEXT_CHARS = 12000


def extract_text_from_bytes(filename: str, raw_bytes: bytes) -> str:
    """Extract readable text from uploaded TXT/MD/CSV/JSON/PDF/DOCX bytes."""
    ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(
            f"不支持的文件格式 `{ext or '未知'}`，目前支持：{', '.join(sorted(SUPPORTED_EXTENSIONS))}"
        )

    if ext == ".pdf":
        reader = PdfReader(io.BytesIO(raw_bytes))
        pages = [page.extract_text() or "" for page in reader.pages]
        text = "\n\n".join(p.strip() for p in pages if p.strip())
    elif ext == ".docx":
        doc = Document(io.BytesIO(raw_bytes))
        parts = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                if row_text:
                    parts.append(row_text)
        text = "\n".join(parts)
    else:
        text = None
        for encoding in ("utf-8", "utf-8-sig", "gbk", "gb2312", "latin-1"):
            try:
                text = raw_bytes.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise ValueError("无法识别文本文件编码，请转换为 UTF-8 后重试。")

    text = text.strip()
    if not text:
        raise ValueError("文件内容为空或未能提取到有效文字（如果是扫描版图片 PDF，暂不支持 OCR）。")

    if len(text) > MAX_TEXT_CHARS:
        text = text[:MAX_TEXT_CHARS] + f"\n\n...[内容过长，已自动截取前 {MAX_TEXT_CHARS} 字]"
    return text

