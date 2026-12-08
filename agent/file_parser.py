"""File parsing utilities for importing documents and university course schedules."""

from __future__ import annotations

import csv
import io
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import openpyxl
import xlrd
from docx import Document
from pypdf import PdfReader

SUPPORTED_EXTENSIONS = {".txt", ".md", ".csv", ".json", ".log", ".pdf", ".docx", ".xls", ".xlsx"}
MAX_TEXT_CHARS = 15000

PERIOD_START = {
    1: "08:00", 2: "08:50", 3: "10:00", 4: "10:50",
    5: "13:30", 6: "14:20", 7: "15:20", 8: "16:10",
    9: "18:30", 10: "19:20", 11: "20:10", 12: "21:00",
}
PERIOD_END = {
    1: "08:45", 2: "09:35", 3: "10:45", 4: "11:35",
    5: "14:15", 6: "15:05", 7: "16:05", 8: "16:55",
    9: "19:15", 10: "20:05", 11: "20:55", 12: "21:45",
}


class _HTMLTableParser(HTMLParser):
    """Lightweight HTML table extractor for .xls files exported as HTML."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._in_row = False
        self._in_cell = False
        self._current_row: list[str] = []
        self._current_cell: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "tr":
            self._in_row = True
            self._current_row = []
        elif t in ("td", "th") and self._in_row:
            self._in_cell = True
            self._current_cell = []

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._current_cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._in_cell:
            self._in_cell = False
            self._current_row.append("".join(self._current_cell).strip())
        elif t == "tr" and self._in_row:
            self._in_row = False
            if any(cell for cell in self._current_row):
                self.rows.append(self._current_row)


def _decode_text_bytes(raw_bytes: bytes) -> str:
    for encoding in ("utf-8", "utf-8-sig", "gbk", "gb2312", "latin-1"):
        try:
            return raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("无法识别文件编码，请转换为 UTF-8 后重试。")


def parse_weeks_spec(weeks_str: str) -> set[int]:
    """Parse Chinese university week specs like '1-9周', '2-8周,14-15周,17周', '1-17双周'."""
    if not weeks_str:
        return set()
    active: set[int] = set()
    tokens = re.split(r"[,，、;；]+", weeks_str)
    for tok in tokens:
        tok = tok.strip()
        if not tok:
            continue
        odd_only = "单" in tok
        even_only = "双" in tok
        m_range = re.search(r"(\d+)\s*[-~～到至—–]\s*(\d+)", tok)
        if m_range:
            s_w, e_w = int(m_range.group(1)), int(m_range.group(2))
            for w in range(min(s_w, e_w), max(s_w, e_w) + 1):
                if odd_only and w % 2 == 0:
                    continue
                if even_only and w % 2 == 1:
                    continue
                active.add(w)
        else:
            for m_single in re.finditer(r"\d+", tok):
                active.add(int(m_single.group(0)))
    return active


def _periods_to_slot(start_p: int | None, end_p: int | None) -> tuple[str, float]:
    if start_p is None or end_p is None:
        return "08:00–09:35", 1.5
    s_str = PERIOD_START.get(start_p, "08:00")
    e_str = PERIOD_END.get(end_p, "11:35")
    sh, sm = map(int, s_str.split(":"))
    eh, em = map(int, e_str.split(":"))
    hours = max(0.5, round(((eh * 60 + em) - (sh * 60 + sm)) / 60.0, 1))
    return f"{s_str}–{e_str}", hours


def _extract_table_rows(ext: str, raw_bytes: bytes) -> list[list[str]]:
    if ext == ".csv":
        text = _decode_text_bytes(raw_bytes)
        return [[c.strip() for c in row] for row in csv.reader(io.StringIO(text)) if any(row)]

    if ext == ".xlsx":
        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True)
        ws = wb.active
        rows: list[list[str]] = []
        for row in ws.iter_rows(values_only=True):
            vals = ["" if v is None else str(v).strip() for v in row]
            if any(vals):
                rows.append(vals)
        return rows

    if ext == ".xls":
        head = raw_bytes[:512].lstrip().lower()
        if b"<html" in head or b"<table" in head or b"<!doctype" in head:
            parser = _HTMLTableParser()
            parser.feed(_decode_text_bytes(raw_bytes))
            return parser.rows

        wb = xlrd.open_workbook(file_contents=raw_bytes)
        sheet = wb.sheet_by_index(0)
        rows = []
        for r in range(sheet.nrows):
            vals = [str(sheet.cell_value(r, c)).strip() for c in range(sheet.ncols)]
            if any(vals):
                rows.append(vals)
        return rows

    return []


def _format_if_course_schedule(rows: list[list[str]]) -> str | None:
    """Detect university course schedule tables and format them cleanly by weekday & time."""
    if len(rows) < 2:
        return None

    header_idx = -1
    col_map: dict[str, int] = {}
    for idx, row in enumerate(rows[:5]):
        normalized = [re.sub(r"\s+", "", c) for c in row]
        if any("课程名" in c for c in normalized) and any("星期" in c for c in normalized):
            header_idx = idx
            for c_i, col_name in enumerate(normalized):
                if "课程名" in col_name:
                    col_map["course"] = c_i
                elif "星期" in col_name:
                    col_map["weekday"] = c_i
                elif "开始节次" in col_name:
                    col_map["start_p"] = c_i
                elif "结束节次" in col_name:
                    col_map["end_p"] = c_i
                elif "周次" in col_name:
                    col_map["weeks"] = c_i
                elif "教室" in col_name or "地点" in col_name:
                    col_map["room"] = c_i
            break

    if header_idx == -1 or "course" not in col_map or "weekday" not in col_map:
        return None

    entries: list[str] = [
        "【已识别为高校教务课表（导入后请将本周课程设为 category='fixed' 固定事项，并在空余时段安排其他任务）】",
        "",
    ]
    for row in rows[header_idx + 1 :]:
        course = row[col_map["course"]] if col_map["course"] < len(row) else ""
        weekday = row[col_map["weekday"]] if col_map["weekday"] < len(row) else ""
        if not course or not weekday:
            continue

        start_p = end_p = None
        if "start_p" in col_map and col_map["start_p"] < len(row):
            try:
                start_p = int(float(row[col_map["start_p"]]))
            except ValueError:
                pass
        if "end_p" in col_map and col_map["end_p"] < len(row):
            try:
                end_p = int(float(row[col_map["end_p"]]))
            except ValueError:
                pass

        slot, hours = _periods_to_slot(start_p, end_p)
        weeks = row[col_map["weeks"]] if "weeks" in col_map and col_map["weeks"] < len(row) else ""
        room = row[col_map["room"]] if "room" in col_map and col_map["room"] < len(row) else ""
        period_desc = f"第{start_p}-{end_p}节" if start_p and end_p else ""

        parts = [f"- {weekday} {slot}（{hours}h）｜{course}"]
        if period_desc:
            parts.append(period_desc)
        if weeks:
            parts.append(f"周次:{weeks}")
        if room:
            parts.append(f"教室:{room}")
        entries.append(" ".join(parts))

    return "\n".join(entries) if len(entries) > 2 else None


def extract_text_from_bytes(filename: str, raw_bytes: bytes) -> str:
    """Extract readable text from uploaded TXT/MD/CSV/JSON/PDF/DOCX/XLS/XLSX bytes."""
    ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(
            f"不支持的文件格式 `{ext or '未知'}`，目前支持：{', '.join(sorted(SUPPORTED_EXTENSIONS))}"
        )

    if ext == ".pdf":
        reader = PdfReader(io.BytesIO(raw_bytes))
        pages = [page.extract_text() or "" for page in reader.pages]
        text = "\n\n".join(p.strip() for p in pages if p.strip())
        # Clean fragmented single-char spacing common in Chinese university PDF schedules
        text = re.sub(r"(?<=[\d\-])\s+(?=[\d\-])", "", text)
    elif ext == ".docx":
        doc = Document(io.BytesIO(raw_bytes))
        parts = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                if row_text:
                    parts.append(row_text)
        text = "\n".join(parts)
    elif ext in (".xls", ".xlsx", ".csv"):
        try:
            rows = _extract_table_rows(ext, raw_bytes)
        except Exception as exc:
            raise ValueError(f"表格解析失败（{exc}），建议确认文件未加密或另存为 .xlsx / .csv 后重试。") from exc
        structured = _format_if_course_schedule(rows)
        if structured:
            text = structured
        else:
            text = "\n".join(" | ".join(r) for r in rows)
    else:
        text = _decode_text_bytes(raw_bytes)

    text = text.strip()
    if not text:
        raise ValueError("文件内容为空或未能提取到有效文字（如果是扫描版图片 PDF，暂不支持 OCR）。")

    if len(text) > MAX_TEXT_CHARS:
        text = text[:MAX_TEXT_CHARS] + f"\n\n...[内容过长，已自动截取前 {MAX_TEXT_CHARS} 字]"
    return text
