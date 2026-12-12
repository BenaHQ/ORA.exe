"""Documenti Office: creazione (Word, Excel, PowerPoint), lettura come testo e anteprima HTML.

Il modello descrive il contenuto in forme semplici (Markdown per Word, righe per Excel, elenco di
diapositive per PowerPoint); qui diventano file curati, con stili coerenti, pronti da aprire in Office.
"""
from __future__ import annotations

import base64
import contextvars
import datetime as dt
import html
import io
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

OFFICE_EXT = {".docx", ".xlsx", ".xlsm", ".pptx"}
PREVIEW_EXT = OFFICE_EXT | {".eml", ".ics"}
MAX_PREVIEW_ROWS = 300
MAX_PREVIEW_COLS = 40
MAX_TEXT_ROWS = 400
MAX_TEXT_COLS = 40
MAX_IMAGE = 12 * 1024 * 1024

ImageResolver = Callable[[str], Path]


class OfficeError(ValueError):
    pass


# ---------------------------------------------------------------- stile aziendale
HEX_COLOR = re.compile(r"#?([0-9A-Fa-f]{6})")
LOGO_EXT = {".png", ".jpg", ".jpeg"}
_FONT: contextvars.ContextVar[str] = contextvars.ContextVar("office_font", default="Calibri")


@dataclass(frozen=True)
class Brand:
    company: str = ""
    accent: str = ""
    font: str = ""
    footer: str = ""
    logo: Path | None = None
    theme: str = ""


def _hex(value: Any) -> str:
    m = HEX_COLOR.fullmatch(str(value or "").strip())
    return m.group(1).upper() if m else ""


def _mix(color: str, other: str, amount: float) -> str:
    """Mescola due colori esadecimali (amount = quota di other)."""
    a = [int(color[i:i + 2], 16) for i in (0, 2, 4)]
    b = [int(other[i:i + 2], 16) for i in (0, 2, 4)]
    return "".join(f"{round(x + (y - x) * amount):02X}" for x, y in zip(a, b))


def brand_from(settings: dict | None) -> Brand | None:
    """Stile aziendale dalle impostazioni; None se non è configurato nulla."""
    s = settings or {}
    logo = None
    raw_logo = str(s.get("logo") or "").strip()
    if raw_logo:
        candidate = Path(raw_logo)
        if candidate.suffix.lower() in LOGO_EXT and candidate.is_file() and candidate.stat().st_size <= MAX_IMAGE:
            logo = candidate
    brand = Brand(company=str(s.get("company") or "").strip()[:120], accent=_hex(s.get("accent")),
                  font=re.sub(r"[^\w .-]", "", str(s.get("font") or "")).strip()[:60],
                  footer=str(s.get("footer") or "").strip()[:200], logo=logo,
                  theme=str(s.get("theme") or "").strip().lower())
    return brand if any((brand.company, brand.accent, brand.font, brand.footer, brand.logo, brand.theme)) else None


# ---------------------------------------------------------------- Markdown in linea
INLINE = re.compile(r"(\*\*[^*]+\*\*|__[^_]+__|\*[^*\s][^*]*\*|_[^_\s][^_]*_|`[^`]+`|\[[^\]]+\]\([^)\s]+\))")


def inline_runs(text: str) -> list[dict]:
    """Divide una riga Markdown in segmenti con grassetto, corsivo, codice e collegamenti."""
    out = []
    for part in INLINE.split(text):
        if not part:
            continue
        if (part.startswith("**") and part.endswith("**")) or (part.startswith("__") and part.endswith("__")):
            out.append({"text": part[2:-2], "bold": True})
        elif part.startswith("`") and part.endswith("`") and len(part) > 1:
            out.append({"text": part[1:-1], "code": True})
        elif part.startswith("[") and "](" in part and part.endswith(")"):
            label, url = part[1:-1].split("](", 1)
            out.append({"text": label, "url": url})
        elif len(part) > 2 and part[0] in "*_" and part[-1] == part[0]:
            out.append({"text": part[1:-1], "italic": True})
        else:
            out.append({"text": part})
    return out


def _plain(text: str) -> str:
    return "".join(r["text"] for r in inline_runs(text))


# ---------------------------------------------------------------- Markdown a blocchi
BULLET = re.compile(r"^(\s*)[-*+•]\s+(.*)$")
NUMBER = re.compile(r"^(\s*)\d+[.)]\s+(.*)$")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
IMAGE = re.compile(r"^!\[([^\]]*)\]\(([^)\s]+)\)\s*$")
RULE = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
PAGEBREAK = re.compile(r"^\s*(?:<!--\s*pagebreak\s*-->|\\pagebreak|\[interruzione di pagina\])\s*$", re.I)


def _table_cells(line: str) -> list[str]:
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [c.strip() for c in line.split("|")]


def _is_separator(line: str) -> bool:
    cells = _table_cells(line)
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c) and any(cells)


def markdown_blocks(text: str) -> list[dict]:
    lines = text.replace("\r\n", "\n").split("\n")
    blocks: list[dict] = []
    para: list[str] = []
    i = 0

    def flush() -> None:
        if para:
            blocks.append({"type": "paragraph", "text": " ".join(s.strip() for s in para)})
            para.clear()

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if stripped.startswith("```"):
            flush()
            lang = stripped[3:].strip().lower()
            code = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i])
                i += 1
            kind = "chart" if lang in ("chart", "grafico", "graph") else "code"
            blocks.append({"type": kind, "text": "\n".join(code)})
            i += 1
            continue
        if not stripped:
            flush()
            i += 1
            continue
        if PAGEBREAK.match(stripped):
            flush()
            blocks.append({"type": "pagebreak"})
        elif m := HEADING.match(stripped):
            flush()
            blocks.append({"type": "heading", "level": len(m.group(1)), "text": m.group(2)})
        elif RULE.match(stripped):
            flush()
            blocks.append({"type": "rule"})
        elif m := IMAGE.match(stripped):
            flush()
            blocks.append({"type": "image", "alt": m.group(1), "path": m.group(2)})
        elif stripped.startswith("|") and i + 1 < len(lines) and _is_separator(lines[i + 1]):
            flush()
            header = _table_cells(stripped)
            rows = []
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(_table_cells(lines[i]))
                i += 1
            blocks.append({"type": "table", "header": header, "rows": rows})
            continue
        elif stripped.startswith(">"):
            flush()
            quote = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote.append(lines[i].strip()[1:].strip())
                i += 1
            blocks.append({"type": "quote", "text": " ".join(quote)})
            continue
        elif (m := BULLET.match(line)) or (m := NUMBER.match(line)):
            flush()
            indent = len(m.group(1).replace("\t", "    "))
            blocks.append({"type": "item", "ordered": bool(NUMBER.match(line)), "level": min(indent // 2, 2),
                           "text": m.group(2)})
        else:
            para.append(line)
        i += 1
    flush()
    return blocks


# ---------------------------------------------------------------- Word
def _docx_runs(paragraph, text: str, *, base_bold: bool = False) -> None:
    from docx.shared import RGBColor
    for run in inline_runs(text):
        r = paragraph.add_run(run["text"])
        r.bold = base_bold or run.get("bold") or None
        if run.get("italic"):
            r.italic = True
        if run.get("code"):
            r.font.name = "Consolas"
        if run.get("url"):
            r.underline = True
            r.font.color.rgb = RGBColor(0x1F, 0x5F, 0xBF)


def _docx_border(paragraph) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    p_pr = paragraph._p.get_or_add_pPr()
    borders = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    for key, value in (("w:val", "single"), ("w:sz", "6"), ("w:space", "1"), ("w:color", "BFC5CF")):
        bottom.set(qn(key), value)
    borders.append(bottom)
    p_pr.append(borders)


def _docx_shade(cell, color: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    shading = OxmlElement("w:shd")
    shading.set(qn("w:val"), "clear")
    shading.set(qn("w:color"), "auto")
    shading.set(qn("w:fill"), color)
    cell._tc.get_or_add_tcPr().append(shading)


def _docx_header(section, brand: Brand) -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
    from docx.shared import Cm, Pt, RGBColor
    if not (brand.logo or brand.company):
        return
    p = section.header.paragraphs[0]
    p.paragraph_format.tab_stops.add_tab_stop(section.page_width - section.left_margin - section.right_margin,
                                              WD_TAB_ALIGNMENT.RIGHT)
    if brand.logo:
        p.add_run().add_picture(str(brand.logo), height=Cm(1.0))
    if brand.company:
        if brand.logo:
            p.add_run("\t")
        else:
            p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        r = p.add_run(brand.company)
        r.font.size = Pt(9)
        r.font.color.rgb = RGBColor.from_string(brand.accent or "5A6472")
        r.bold = True
    _docx_border(p)


def _docx_page_number(section, text: str = "") -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    if text:
        r = footer.add_run(f"{text}  ·  ")
        r.font.size = Pt(8.5)
        r.font.color.rgb = RGBColor(0x6B, 0x72, 0x80)
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), "PAGE")
    run = OxmlElement("w:r")
    text = OxmlElement("w:t")
    text.text = "1"
    run.append(text)
    field.append(run)
    footer._p.append(field)


def build_docx(content: str, *, title: str | None = None, subtitle: str | None = None,
               resolve_image: ImageResolver | None = None, brand: Brand | None = None) -> bytes:
    import docx
    from docx.enum.text import WD_BREAK
    from docx.shared import Cm, Pt, RGBColor

    if not (content or "").strip() and not title:
        raise OfficeError("Il documento è vuoto: scrivi il contenuto in Markdown.")
    brand = brand or Brand()
    font = brand.font or "Calibri"
    accent = brand.accent or "1F3A5F"
    d = docx.Document()
    normal = d.styles["Normal"]
    normal.font.name = font
    normal.font.size = Pt(11)
    normal.paragraph_format.space_after = Pt(6)
    normal.paragraph_format.line_spacing = 1.15
    for name, size in (("Title", 26), ("Heading 1", 16), ("Heading 2", 13), ("Heading 3", 12)):
        style = d.styles[name]
        style.font.name = font
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor.from_string(accent)
    section = d.sections[0]
    section.page_height, section.page_width = Cm(29.7), Cm(21)
    for side in ("left_margin", "right_margin"):
        setattr(section, side, Cm(2.3))
    section.top_margin = section.bottom_margin = Cm(2.2)
    if brand.company:
        d.core_properties.author = brand.company
    _docx_header(section, brand)
    _docx_page_number(section, brand.footer)
    if title:
        d.add_heading(_plain(title), 0)
        d.core_properties.title = _plain(title)
    if subtitle:
        p = d.add_paragraph()
        r = p.add_run(_plain(subtitle))
        r.italic = True
        r.font.color.rgb = RGBColor(0x5A, 0x64, 0x72)
    for block in markdown_blocks(content or ""):
        kind = block["type"]
        if kind == "heading":
            level = block["level"]
            if level == 1 and title is None and not d.core_properties.title:
                d.add_heading(_plain(block["text"]), 0)
                d.core_properties.title = _plain(block["text"])
                continue
            heading = d.add_heading("", min(level, 4))
            _docx_runs(heading, block["text"])
        elif kind == "paragraph":
            _docx_runs(d.add_paragraph(), block["text"])
        elif kind == "item":
            base = "List Number" if block["ordered"] else "List Bullet"
            style = base if block["level"] == 0 else f"{base} {block['level'] + 1}"
            _docx_runs(d.add_paragraph(style=style), block["text"])
        elif kind == "quote":
            _docx_runs(d.add_paragraph(style="Quote"), block["text"])
        elif kind == "code":
            for line in block["text"].split("\n") or [""]:
                p = d.add_paragraph()
                p.paragraph_format.space_after = Pt(0)
                r = p.add_run(line or " ")
                r.font.name = "Consolas"
                r.font.size = Pt(9.5)
        elif kind == "chart":
            p = d.add_paragraph()
            p.alignment = 1  # centrato
            _docx_add_chart(d.part, p, block["text"], accent, font)
        elif kind == "rule":
            _docx_border(d.add_paragraph())
        elif kind == "pagebreak":
            d.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
        elif kind == "table":
            columns = max([len(block["header"])] + [len(r) for r in block["rows"]])
            table = d.add_table(rows=1, cols=columns)
            table.style = "Table Grid"
            for idx in range(columns):
                cell = table.rows[0].cells[idx]
                cell.text = ""
                _docx_runs(cell.paragraphs[0], block["header"][idx] if idx < len(block["header"]) else "", base_bold=True)
                _docx_shade(cell, _mix(accent, "FFFFFF", 0.85))
            for row in block["rows"]:
                cells = table.add_row().cells
                for idx in range(columns):
                    cells[idx].text = ""
                    _docx_runs(cells[idx].paragraphs[0], row[idx] if idx < len(row) else "")
            d.add_paragraph()
        elif kind == "image":
            if resolve_image is None:
                raise OfficeError("Le immagini non sono disponibili qui.")
            path = resolve_image(block["path"])
            if not path.is_file():
                raise OfficeError(f"Immagine non trovata: {block['path']}")
            d.add_picture(str(path), width=Cm(15))
            if block["alt"]:
                caption = d.add_paragraph()
                r = caption.add_run(block["alt"])
                r.italic = True
                r.font.size = Pt(9)
    buffer = io.BytesIO()
    d.save(buffer)
    return buffer.getvalue()


# ---------------------------------------------------------------- Excel
NUMERIC = re.compile(r"-?\d+(?:\.\d+)?")
COMMA_DECIMAL = re.compile(r"-?\d+,\d+")
THOUSANDS_IT = re.compile(r"-?\d{1,3}(?:\.\d{3})+(?:,\d+)?")
PERCENT = re.compile(r"(-?\d+(?:[.,]\d+)?)\s*%")
CURRENCY = re.compile(r"(?:€\s*)?(-?\d{1,3}(?:[.\s]\d{3})*(?:,\d+)?|-?\d+(?:[.,]\d+)?)\s*(?:€|EUR)?", re.I)
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
IT_DATE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")
INVALID_SHEET = re.compile(r"[\[\]:*?/\\]")


def _cell_value(value: Any) -> tuple[Any, str | None]:
    """Converte i valori scritti come testo in numeri, percentuali e date, con il formato adatto."""
    if not isinstance(value, str):
        return value, None
    s = value.strip()
    if not s or s.startswith("="):
        return (s or None), None
    if THOUSANDS_IT.fullmatch(s) and "," not in s:
        # Convenzione italiana: «9.100» sono novemilacento.
        return int(s.replace(".", "")), "#,##0"
    if NUMERIC.fullmatch(s):
        number = float(s)
        return (int(number) if number.is_integer() and "." not in s else number), None
    if COMMA_DECIMAL.fullmatch(s):
        return float(s.replace(",", ".")), None
    if THOUSANDS_IT.fullmatch(s):
        return float(s.replace(".", "").replace(",", ".")), "#,##0.00" if "," in s else "#,##0"
    if m := PERCENT.fullmatch(s):
        return float(m.group(1).replace(",", ".")) / 100, "0.0%"
    if ("€" in s or s.upper().endswith("EUR")) and (m := CURRENCY.fullmatch(s)):
        raw = m.group(1).replace(" ", "")
        raw = raw.replace(".", "").replace(",", ".") if "," in raw or THOUSANDS_IT.fullmatch(raw) else raw
        try:
            return float(raw), '#,##0.00 "€"'
        except ValueError:
            return value, None
    if ISO_DATE.fullmatch(s):
        try:
            return dt.date.fromisoformat(s), "dd/mm/yyyy"
        except ValueError:
            return value, None
    if m := IT_DATE.fullmatch(s):
        try:
            return dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1))), "dd/mm/yyyy"
        except ValueError:
            return value, None
    return value, None


def _sheet_name(name: Any, used: set[str], index: int) -> str:
    base = INVALID_SHEET.sub(" ", str(name or f"Foglio{index}")).strip().strip("'")[:31] or f"Foglio{index}"
    candidate, n = base, 2
    while candidate.lower() in used:
        suffix = f" ({n})"
        candidate = base[:31 - len(suffix)] + suffix
        n += 1
    used.add(candidate.lower())
    return candidate


def _column_index(ref: Any, header: list[str]) -> int | None:
    """Colonna indicata come lettera (B), numero (2, da 1) o intestazione."""
    from openpyxl.utils import column_index_from_string
    if isinstance(ref, int) and ref >= 1:
        return ref
    text = str(ref or "").strip()
    if not text:
        return None
    lowered = [str(h).strip().lower() for h in header]
    if text.lower() in lowered:
        return lowered.index(text.lower()) + 1
    if re.fullmatch(r"[A-Za-z]{1,3}", text):
        return column_index_from_string(text.upper())
    if text.isdigit():
        return int(text)
    return None


NO_GROUPING = re.compile(r"(?i)\b(anno|year|codice|code|cap|id|matricola|telefono|n\.|num\.?|numero|ordine)\b")
FIRST_REF = re.compile(r"(?<![A-Za-z!'])\$?([A-Z]{1,3})\$?(\d+)")


def _harmonize_formats(ws, header: list[str], first: int, last: int, width: int) -> None:
    """Formati coerenti per colonna: un solo formato numerico, separatori delle migliaia dove servono,
    e le formule prendono il formato della prima cella che citano."""
    from collections import Counter
    from openpyxl.utils import column_index_from_string
    for c in range(1, width + 1):
        cells = [ws.cell(r, c) for r in range(first, last + 1)]
        numbers = [x for x in cells if isinstance(x.value, (int, float)) and not isinstance(x.value, bool)]
        if not numbers:
            continue
        formats = Counter(x.number_format for x in numbers if x.number_format != "General")
        title = header[c - 1] if c - 1 < len(header) else ""
        if formats:
            chosen = formats.most_common(1)[0][0]
        elif NO_GROUPING.search(title):
            continue
        elif any(isinstance(x.value, float) and not x.value.is_integer() for x in numbers):
            chosen = "#,##0.00"
        elif max(abs(x.value) for x in numbers) >= 1000:
            chosen = "#,##0"
        else:
            continue
        if chosen == "#,##0" and any(isinstance(x.value, float) and not x.value.is_integer() for x in numbers):
            chosen = "#,##0.00"
        for x in numbers:
            x.number_format = chosen
    for r in range(first, last + 1):
        for c in range(1, width + 1):
            cell = ws.cell(r, c)
            if isinstance(cell.value, str) and cell.value.startswith("=") and cell.number_format == "General":
                m = FIRST_REF.search(cell.value)
                if m:
                    source = ws.cell(int(m.group(2)), column_index_from_string(m.group(1)))
                    if source.number_format != "General":
                        cell.number_format = source.number_format


def build_xlsx(sheets: list[dict], *, brand: Brand | None = None) -> bytes:
    from openpyxl import Workbook

    if not isinstance(sheets, list) or not sheets:
        raise OfficeError("Indica almeno un foglio con le sue righe.")
    wb = Workbook()
    wb.remove(wb.active)
    used: set[str] = set()
    for index, spec in enumerate(sheets, start=1):
        _write_sheet(wb, spec, index, used, brand)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _write_sheet(wb, spec: dict, index: int, used: set[str], brand: Brand | None) -> None:
    from openpyxl.chart import BarChart, LineChart, PieChart, Reference
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    thin = Side(style="thin", color="D0D7E2")
    brand = brand or Brand()
    accent = brand.accent or "1F3A5F"
    font_name = brand.font or "Calibri"
    header_fill = PatternFill("solid", fgColor=accent)
    total_fill = PatternFill("solid", fgColor=_mix(accent, "FFFFFF", 0.9))
    if not isinstance(spec, dict):
        raise OfficeError("Ogni foglio deve essere un oggetto con name, columns e rows.")
    ws = wb.create_sheet(_sheet_name(spec.get("name"), used, index))
    header = [str(h) for h in (spec.get("columns") or [])]
    rows = spec.get("rows") or []
    if not isinstance(rows, list) or any(not isinstance(r, list) for r in rows):
        raise OfficeError(f"Le righe del foglio {ws.title} devono essere liste di valori.")
    start = 1
    if spec.get("title"):
        ws.cell(1, 1, str(spec["title"])).font = Font(name=font_name, bold=True, size=14, color=accent)
        start = 3
    width = max([len(header)] + [len(r) for r in rows] + [1])
    widths = [len(h) + 2 for h in header] + [0] * (width - len(header))
    if header:
        for col, value in enumerate(header, start=1):
            cell = ws.cell(start, col, value)
            cell.font = Font(name=font_name, bold=True, color="FFFFFF")
            cell.fill = header_fill
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            cell.border = Border(bottom=thin)
        ws.row_dimensions[start].height = 22
    first = start + (1 if header else 0)
    numeric = [False] * width
    for r, row in enumerate(rows):
        for c, raw in enumerate(row):
            value, fmt = _cell_value(raw)
            cell = ws.cell(first + r, c + 1, value)
            if fmt:
                cell.number_format = fmt
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                numeric[c] = True
            elif isinstance(value, str) and value.startswith("=") and not value.upper().startswith(("=CONCAT", "=TEXT", "=TESTO")):
                numeric[c] = True
            cell.border = Border(bottom=thin)
            if brand.font:
                cell.font = Font(name=font_name)
            shown = len(f"{value:,.2f}") if isinstance(value, float) else len(str(value or ""))
            if isinstance(value, dt.date):
                shown = 10
            if isinstance(value, str) and value.startswith("="):
                shown = 12
            widths[c] = max(widths[c], min(shown + 2, 60))
    last = first + len(rows) - 1
    _harmonize_formats(ws, header, first, last, width)
    if spec.get("totals") and rows:
        total_row = last + 1
        label_col = next((c for c in range(width) if not numeric[c]), None)
        if label_col is not None:
            ws.cell(total_row, label_col + 1, "Totale")
        for c in range(width):
            if numeric[c] and c != label_col:
                letter = get_column_letter(c + 1)
                ws.cell(total_row, c + 1, f"=SUM({letter}{first}:{letter}{last})")
                above = ws.cell(last, c + 1).number_format
                if above != "General":
                    ws.cell(total_row, c + 1).number_format = above
        for c in range(width):
            cell = ws.cell(total_row, c + 1)
            cell.font = Font(name=font_name, bold=True)
            cell.fill = total_fill
            cell.border = Border(top=Side(style="thin", color=accent))
    for key, fmt in (spec.get("number_formats") or {}).items():
        col = _column_index(key, header)
        if col and isinstance(fmt, str):
            for r in range(first, last + 2 if spec.get("totals") else last + 1):
                ws.cell(r, col).number_format = fmt
            widths[col - 1] = max(widths[col - 1], 14)
    explicit = spec.get("column_widths") or {}
    for c in range(width):
        letter = get_column_letter(c + 1)
        chosen = explicit.get(letter) or explicit.get(header[c] if c < len(header) else "")
        ws.column_dimensions[letter].width = float(chosen) if isinstance(chosen, (int, float)) else max(widths[c], 8)
    if header and rows:
        if spec.get("freeze_header", True):
            ws.freeze_panes = ws.cell(first, 1)
        if spec.get("filter", True):
            ws.auto_filter.ref = f"A{start}:{get_column_letter(width)}{last}"
    chart_spec = spec.get("chart")
    if isinstance(chart_spec, dict) and rows and header:
        kind = str(chart_spec.get("type") or "column").lower()
        chart = {"pie": PieChart, "torta": PieChart, "line": LineChart, "linee": LineChart}.get(kind, BarChart)()
        if isinstance(chart, BarChart):
            chart.type = "bar" if kind in ("bar", "barre_orizzontali", "horizontal") else "col"
        if chart_spec.get("title"):
            chart.title = str(chart_spec["title"])  # un titolo vuoto verrebbe riletto da openpyxl come «None»
        cat = _column_index(chart_spec.get("categories") or 1, header) or 1
        values = chart_spec.get("values") or [i + 1 for i in range(width) if numeric[i] and i + 1 != cat][:4]
        for ref in values if isinstance(values, list) else [values]:
            col = _column_index(ref, header)
            if col:
                chart.add_data(Reference(ws, min_col=col, min_row=start, max_row=last), titles_from_data=True)
        chart.set_categories(Reference(ws, min_col=cat, min_row=first, max_row=last))
        if not isinstance(chart, PieChart):
            # openpyxl nasconde gli assi per impostazione predefinita: senza etichette il grafico non si legge.
            chart.x_axis.delete = False
            chart.y_axis.delete = False
            if isinstance(chart, BarChart) and len(chart.series) == 1:
                chart.varyColors = False
                chart.legend = None
            if isinstance(chart, BarChart) and chart.type == "bar":
                chart.x_axis.scaling.orientation = "maxMin"  # barre orizzontali nello stesso ordine della tabella
                chart.y_axis.crosses = "max"  # e l'asse dei valori resta in basso
        chart.width, chart.height = 18, 9
        ws.add_chart(chart, chart_spec.get("anchor") or f"{get_column_letter(width + 2)}{start}")


# ---------------------------------------------------------------- PowerPoint
THEMES = {
    "chiaro": {"bg": "FFFFFF", "text": "1E2733", "muted": "5A6472", "accent": "2F6FDE", "accent2": "E8EEF9", "title_bg": "1F3A5F", "title_text": "FFFFFF", "highlight": "6FA8FF"},
    "scuro": {"bg": "151A22", "text": "F2F4F7", "muted": "A9B2C0", "accent": "4FD1C5", "accent2": "222A36", "title_bg": "0D1117", "title_text": "FFFFFF", "highlight": "4FD1C5"},
    "aziendale": {"bg": "FFFFFF", "text": "1C2430", "muted": "5F6B7A", "accent": "0B3D91", "accent2": "EAF0F8", "title_bg": "0B3D91", "title_text": "FFFFFF", "highlight": "7FB2FF"},
    "caldo": {"bg": "FFFBF5", "text": "2B2118", "muted": "7A6A5A", "accent": "D9612B", "accent2": "FBEADF", "title_bg": "3A2A1E", "title_text": "FFF6EC", "highlight": "F08A4B"},
    "verde": {"bg": "FFFFFF", "text": "18261F", "muted": "5B6B62", "accent": "1E8E5A", "accent2": "E6F4EC", "title_bg": "14532D", "title_text": "FFFFFF", "highlight": "5FD39A"},
}
LAYOUTS = ("title", "section", "content", "two_columns", "table", "image", "chart", "quote", "stats", "closing")


def _rgb(value: str):
    from pptx.dml.color import RGBColor
    return RGBColor.from_string(value)


def _fill(shape, color: str) -> None:
    shape.fill.solid()
    shape.fill.fore_color.rgb = _rgb(color)
    shape.line.fill.background()
    shape.shadow.inherit = False


def _textbox(slide, left, top, width, height, *, wrap: bool = True):
    from pptx.enum.text import MSO_ANCHOR
    box = slide.shapes.add_textbox(left, top, width, height)
    frame = box.text_frame
    frame.word_wrap = wrap
    frame.vertical_anchor = MSO_ANCHOR.TOP
    for side in ("margin_left", "margin_right", "margin_top", "margin_bottom"):
        setattr(frame, side, 0)
    return frame


def _write_runs(paragraph, text: str, *, size: float, color: str, bold: bool = False) -> None:
    from pptx.util import Pt
    for run in inline_runs(text) or [{"text": ""}]:
        r = paragraph.add_run()
        r.text = run["text"]
        r.font.size = Pt(size)
        r.font.color.rgb = _rgb(color)
        r.font.bold = bold or bool(run.get("bold"))
        r.font.italic = bool(run.get("italic"))
        r.font.name = "Consolas" if run.get("code") else _FONT.get()


def _bullet_items(items: Any) -> list[tuple[int, str]]:
    out = []
    for item in items if isinstance(items, list) else str(items or "").split("\n"):
        if isinstance(item, dict):
            out.append((0, str(item.get("text") or "")))
            out += [(1, str(s)) for s in item.get("children") or item.get("sub") or []]
            continue
        raw = str(item)
        if not raw.strip():
            continue
        indent = len(raw) - len(raw.lstrip(" \t"))
        text = re.sub(r"^[-*•]\s+", "", raw.strip())
        out.append((min(indent // 2, 2), text))
    return out


def _bullets(slide, items, left, top, width, height, theme: dict, *, base: float | None = None) -> None:
    from pptx.util import Pt
    entries = _bullet_items(items)
    if not entries:
        return
    length = sum(len(t) for _, t in entries)
    size = base or (24 if len(entries) <= 4 and length < 220 else 20 if len(entries) <= 6 and length < 420 else 16 if length < 800 else 13)
    frame = _textbox(slide, left, top, width, height)
    for index, (level, text) in enumerate(entries):
        p = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        p.level = level
        p.space_after = Pt(size * 0.55)
        marker = "•" if level == 0 else "–"
        bullet = p.add_run()
        bullet.text = ("    " * level) + marker + "  "
        bullet.font.size = Pt(size - 2 * level)
        bullet.font.color.rgb = _rgb(theme["accent"])
        bullet.font.bold = True
        _write_runs(p, text, size=size - 2 * level, color=theme["text"] if level == 0 else theme["muted"])


def _slide_title(slide, text: str, theme: dict, width, *, top=None) -> None:
    from pptx.util import Emu
    left = Emu(int(width * 0.06))
    top = top if top is not None else Emu(int(width * 0.04))
    frame = _textbox(slide, left, top, Emu(int(width * 0.88)), Emu(int(width * 0.08)))
    _write_runs(frame.paragraphs[0], text, size=32 if len(text) < 50 else 26, color=theme["text"], bold=True)
    bar = slide.shapes.add_shape(1, left, Emu(top + int(width * 0.058)), Emu(int(width * 0.06)), Emu(int(width * 0.004)))
    _fill(bar, theme["accent"])


def _picture(slide, path: Path, left, top, max_w, max_h):
    from PIL import Image
    with Image.open(path) as image:
        w, h = image.size
    scale = min(max_w / w, max_h / h)
    pw, ph = int(w * scale), int(h * scale)
    return slide.shapes.add_picture(str(path), left + (max_w - pw) // 2, top + (max_h - ph) // 2, pw, ph)


CHART_TYPES = {"column": "COLUMN_CLUSTERED", "colonne": "COLUMN_CLUSTERED", "istogramma": "COLUMN_CLUSTERED",
               "bar": "BAR_CLUSTERED", "barre": "BAR_CLUSTERED", "line": "LINE_MARKERS", "linee": "LINE_MARKERS",
               "pie": "PIE", "torta": "PIE", "doughnut": "DOUGHNUT", "anello": "DOUGHNUT", "area": "AREA",
               "stacked": "COLUMN_STACKED", "colonne_impilate": "COLUMN_STACKED"}


def _chart_series(spec: dict) -> tuple[list[str], list[tuple[str, list[float]]]]:
    """Categorie e serie di un grafico: {categories, series: [{name, values}]} oppure {categories, values}."""
    categories = [str(c) for c in spec.get("categories") or spec.get("labels") or []]
    raw = spec.get("series")
    if raw is None and spec.get("values") is not None:
        raw = [{"name": spec.get("name") or spec.get("title") or "Valori", "values": spec["values"]}]
    if isinstance(raw, dict):
        raw = [{"name": k, "values": v} for k, v in raw.items()]
    series = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        values = []
        for v in item.get("values") or item.get("data") or []:
            parsed, _ = _cell_value(v) if isinstance(v, str) else (v, None)
            values.append(float(parsed) if isinstance(parsed, (int, float)) and not isinstance(parsed, bool) else None)
        series.append((str(item.get("name") or f"Serie {len(series) + 1}"), values))
    if not categories or not series:
        raise OfficeError("Il grafico richiede chart: {type, categories: [etichette], series: [{name, values: [numeri]}]}.")
    n = len(categories)
    series = [(name, (values + [None] * n)[:n]) for name, values in series[:8]]
    return categories[:60], series


def _chart_data(spec: Any):
    """Tipo di grafico e dati (CategoryChartData) da {type, categories, series, number_format}."""
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    if not isinstance(spec, dict):
        raise OfficeError("chart deve essere un oggetto {type, categories, series}.")
    categories, series = _chart_series(spec)
    kind = str(spec.get("type") or "column").strip().lower()
    chart_type = getattr(XL_CHART_TYPE, CHART_TYPES.get(kind, "COLUMN_CLUSTERED"))
    pie = chart_type in (XL_CHART_TYPE.PIE, XL_CHART_TYPE.DOUGHNUT)
    fmt = str(spec.get("number_format") or "#,##0")
    data = CategoryChartData(number_format=fmt)
    data.categories = categories
    for name, values in (series[:1] if pie else series):
        data.add_series(name, values)
    return chart_type, data, categories, series, fmt, pie


def _slide_chart(slide, spec: dict, left, top, width, height, palette: dict):
    """Grafico vero di PowerPoint (modificabile, con i dati in un foglio incorporato) nei colori del tema."""
    chart_type, data, categories, series, fmt, pie = _chart_data(spec)
    chart = slide.shapes.add_chart(chart_type, left, top, width, height, data).chart
    _style_chart(chart, chart_type, spec, categories, series, fmt, pie, palette, size=14)
    return chart


def _style_chart(chart, chart_type, spec: dict, categories, series, fmt: str, pie: bool, palette: dict, *, size: float) -> None:
    from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
    from pptx.util import Pt
    colors = [palette["accent"], palette["highlight"], _mix(palette["accent"], "000000", 0.35), palette["muted"],
              "F08A4B", "1E8E5A", "8B5CF6", "E5484D"]
    chart.font.size = Pt(size)
    chart.font.color.rgb = _rgb(palette["text"])
    chart.font.name = _FONT.get()
    chart.has_title = bool(spec.get("title"))
    if chart.has_title:
        chart.chart_title.text_frame.text = str(spec["title"])
    chart.has_legend = pie or len(series) > 1
    if chart.has_legend:
        chart.legend.position = XL_LEGEND_POSITION.RIGHT if pie else XL_LEGEND_POSITION.BOTTOM
        chart.legend.include_in_layout = False
    plot = chart.plots[0]
    if pie:
        for i, point in enumerate(plot.series[0].points):
            point.format.fill.solid()
            point.format.fill.fore_color.rgb = _rgb(colors[i % len(colors)])
    else:
        plot.vary_by_categories = False
        for i, s in enumerate(plot.series):
            color = _rgb(colors[i % len(colors)])
            if chart_type == XL_CHART_TYPE.LINE_MARKERS:
                s.format.line.color.rgb = color
                s.format.line.width = Pt(2.75)
                s.smooth = False
            else:
                s.format.fill.solid()
                s.format.fill.fore_color.rgb = color
        if hasattr(plot, "gap_width"):
            plot.gap_width = 60
        axis = chart.value_axis
        axis.has_major_gridlines = True
        axis.major_gridlines.format.line.color.rgb = _rgb(_mix(palette["muted"], palette["bg"], 0.75))
        axis.format.line.fill.background()
        axis.tick_labels.number_format = fmt
        axis.tick_labels.number_format_is_linked = False
        axis.tick_labels.font.size = Pt(size - 2)
        chart.category_axis.tick_labels.font.size = Pt(size - 2)
        if chart_type == XL_CHART_TYPE.BAR_CLUSTERED:
            from pptx.oxml.ns import qn
            chart.category_axis.reverse_order = True  # stesso ordine dei dati, dall'alto
            crosses = chart.value_axis._element.find(qn("c:crosses"))
            if crosses is not None:
                crosses.set("val", "max")  # e l'asse dei valori resta in basso
    show_labels = spec.get("labels", spec.get("data_labels", len(categories) <= 12 and (pie or len(series) == 1)))
    if show_labels:
        plot.has_data_labels = True
        labels = plot.data_labels
        labels.font.size = Pt(size - 2)
        if pie:
            labels.number_format, labels.number_format_is_linked = "0%", False
            labels.show_percentage, labels.show_value = True, False
            labels.font.color.rgb = _rgb("FFFFFF")
            labels.font.bold = True
        else:
            labels.number_format, labels.number_format_is_linked = fmt, False


def _slide_brand(slide, brand: Brand, W, H, *, dark: bool, palette: dict, cover: bool) -> None:
    """Logo in alto a destra e testo di piè di pagina in basso a sinistra."""
    from pptx.util import Emu
    if brand.logo:
        height = Emu(int(H * (0.11 if cover else 0.065)))
        try:
            from PIL import Image
            with Image.open(brand.logo) as image:
                w, h = image.size
            width = Emu(int(height * w / h))
            slide.shapes.add_picture(str(brand.logo), Emu(int(W * 0.94) - width), Emu(int(H * 0.05)), width, height)
        except OSError:
            pass
    text = brand.footer or brand.company
    if text and not cover:
        frame = _textbox(slide, Emu(int(W * 0.06)), Emu(int(H * 0.93)), Emu(int(W * 0.6)), Emu(int(H * 0.04)))
        _write_runs(frame.paragraphs[0], text, size=11, color="C9D3E0" if dark else palette["muted"])


def build_pptx(slides: list[dict], *, title: str | None = None, theme: str | None = None,
               resolve_image: ImageResolver | None = None, brand: Brand | None = None) -> bytes:
    brand = brand or Brand()
    token = _FONT.set(brand.font or "Calibri")
    try:
        return _build_pptx(slides, title=title, theme=theme or brand.theme or None, resolve_image=resolve_image, brand=brand)
    finally:
        _FONT.reset(token)


def _brand_palette(base: dict, accent: str) -> dict:
    light = int(base["bg"][:2], 16) > 128
    palette = dict(base)
    palette.update(accent=accent, highlight=_mix(accent, "FFFFFF", 0.45), accent2=_mix(accent, base["bg"], 0.88))
    if light:
        palette["title_bg"] = _mix(accent, "000000", 0.25)
    return palette


def _build_pptx(slides: list[dict], *, title: str | None, theme: str | None, resolve_image: ImageResolver | None,
                brand: Brand) -> bytes:
    from pptx import Presentation
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    from pptx.util import Emu, Inches, Pt

    if not isinstance(slides, list) or not slides:
        raise OfficeError("Indica almeno una diapositiva.")
    palette = THEMES.get(str(theme or "chiaro").lower(), THEMES["chiaro"])
    if brand.accent:
        palette = _brand_palette(palette, brand.accent)
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    W, H = prs.slide_width, prs.slide_height
    blank = prs.slide_layouts[6]
    if title:
        prs.core_properties.title = _plain(title)
    # Segno per le modifiche successive: le nuove diapositive useranno lo stesso tema.
    prs.core_properties.keywords = "lumen:" + next((k for k, v in THEMES.items() if v is THEMES.get(str(theme or "chiaro").lower())), "chiaro")
    total = len(slides)
    for number, spec in enumerate(slides, start=1):
        if not isinstance(spec, dict):
            raise OfficeError("Ogni diapositiva deve essere un oggetto con layout, title e contenuto.")
        layout = str(spec.get("layout") or ("title" if number == 1 and not spec.get("bullets") else "content")).lower()
        if layout not in LAYOUTS:
            layout = "content"
        slide = prs.slides.add_slide(blank)
        dark = layout in ("title", "section", "closing")
        background = slide.background.fill
        background.solid()
        background.fore_color.rgb = _rgb(palette["title_bg"] if dark else palette["bg"])
        heading = str(spec.get("title") or "")
        margin = Emu(int(W * 0.06))
        inner = Emu(int(W * 0.88))
        body_top = Emu(int(H * 0.24))
        body_h = Emu(int(H * 0.66))
        if layout in ("title", "closing", "section"):
            accent = slide.shapes.add_shape(1, margin, Emu(int(H * (0.36 if layout != "section" else 0.40))),
                                            Emu(int(W * 0.08)), Emu(int(H * 0.012)))
            _fill(accent, palette["highlight"])
            frame = _textbox(slide, margin, Emu(int(H * 0.40 if layout != "section" else 0.44)), inner, Emu(int(H * 0.25)))
            frame.vertical_anchor = MSO_ANCHOR.TOP
            size = 46 if layout != "section" else 40
            _write_runs(frame.paragraphs[0], heading or _plain(title or ""), size=size if len(heading) < 45 else size - 10,
                        color=palette["title_text"], bold=True)
            sub = spec.get("subtitle") or spec.get("text")
            if sub:
                p = frame.add_paragraph()
                p.space_before = Pt(14)
                _write_runs(p, str(sub), size=20, color=palette["muted"] if palette["title_bg"] == palette["bg"] else "C9D3E0")
        elif layout == "two_columns":
            _slide_title(slide, heading, palette, W)
            gap = Emu(int(W * 0.04))
            col_w = Emu(int((inner - gap) / 2))
            for offset, side in ((0, "left"), (1, "right")):
                left = Emu(margin + offset * (col_w + gap))
                col = spec.get(side) or {}
                if isinstance(col, list):
                    col = {"bullets": col}
                top = body_top
                if col.get("title"):
                    panel = slide.shapes.add_shape(1, left, top, col_w, Emu(int(H * 0.07)))
                    _fill(panel, palette["accent2"])
                    tf = panel.text_frame
                    tf.margin_left = Emu(int(W * 0.012))
                    tf.paragraphs[0].alignment = PP_ALIGN.LEFT
                    _write_runs(tf.paragraphs[0], str(col["title"]), size=18, color=palette["accent"], bold=True)
                    top = Emu(top + int(H * 0.10))
                _bullets(slide, col.get("bullets") or [], left, top, col_w, Emu(body_h - (top - body_top)), palette)
        elif layout == "table":
            _slide_title(slide, heading, palette, W)
            data = spec.get("table") or {}
            header = [str(h) for h in data.get("columns") or []] if isinstance(data, dict) else []
            rows = (data.get("rows") if isinstance(data, dict) else data) or []
            cols = max([len(header)] + [len(r) for r in rows if isinstance(r, list)] + [1])
            count = len(rows) + (1 if header else 0)
            if count:
                row_h = min(int(H * 0.08), int(body_h / max(count, 1)))
                shape = slide.shapes.add_table(count, cols, margin, body_top, inner, Emu(row_h * count))
                table = shape.table
                size = 16 if count <= 7 else 13 if count <= 12 else 11
                for r in range(count):
                    values = header if header and r == 0 else rows[r - (1 if header else 0)]
                    for c in range(cols):
                        cell = table.cell(r, c)
                        cell.text = ""
                        is_head = bool(header) and r == 0
                        cell.fill.solid()
                        cell.fill.fore_color.rgb = _rgb(palette["accent"] if is_head else (palette["accent2"] if r % 2 == 0 else palette["bg"]))
                        text = str(values[c]) if isinstance(values, list) and c < len(values) and values[c] is not None else ""
                        _write_runs(cell.text_frame.paragraphs[0], text, size=size,
                                    color="FFFFFF" if is_head else palette["text"], bold=is_head)
            if spec.get("caption"):
                frame = _textbox(slide, margin, Emu(int(H * 0.91)), inner, Emu(int(H * 0.05)))
                _write_runs(frame.paragraphs[0], str(spec["caption"]), size=12, color=palette["muted"])
        elif layout == "image":
            _slide_title(slide, heading, palette, W)
            image = spec.get("image")
            has_text = bool(spec.get("bullets"))
            img_w = Emu(int(inner * (0.55 if has_text else 1)))
            if image:
                if resolve_image is None:
                    raise OfficeError("Le immagini non sono disponibili qui.")
                path = resolve_image(str(image))
                if not path.is_file():
                    raise OfficeError(f"Immagine non trovata: {image}")
                _picture(slide, path, margin if has_text else margin, body_top, img_w, Emu(int(body_h * 0.92)))
            if has_text:
                left = Emu(margin + img_w + int(W * 0.03))
                _bullets(slide, spec.get("bullets"), left, body_top, Emu(inner - img_w - int(W * 0.03)), body_h, palette)
            if spec.get("caption"):
                frame = _textbox(slide, margin, Emu(int(H * 0.91)), img_w, Emu(int(H * 0.05)))
                _write_runs(frame.paragraphs[0], str(spec["caption"]), size=12, color=palette["muted"])
        elif layout == "chart":
            _slide_title(slide, heading, palette, W)
            has_text = bool(spec.get("bullets"))
            chart_w = Emu(int(inner * (0.62 if has_text else 1)))
            _slide_chart(slide, spec.get("chart") or {}, margin, body_top, chart_w, Emu(int(body_h * 0.95)), palette)
            if has_text:
                left = Emu(margin + chart_w + int(W * 0.03))
                _bullets(slide, spec.get("bullets"), left, body_top, Emu(inner - chart_w - int(W * 0.03)), body_h, palette)
            if spec.get("caption"):
                frame = _textbox(slide, margin, Emu(int(H * 0.91)), chart_w, Emu(int(H * 0.05)))
                _write_runs(frame.paragraphs[0], str(spec["caption"]), size=12, color=palette["muted"])
        elif layout == "quote":
            mark = _textbox(slide, margin, Emu(int(H * 0.12)), Emu(int(W * 0.1)), Emu(int(H * 0.2)))
            _write_runs(mark.paragraphs[0], "“", size=120, color=palette["accent"], bold=True)
            frame = _textbox(slide, Emu(int(W * 0.12)), Emu(int(H * 0.30)), Emu(int(W * 0.76)), Emu(int(H * 0.4)))
            quote = str(spec.get("quote") or spec.get("text") or heading)
            _write_runs(frame.paragraphs[0], quote, size=32 if len(quote) < 140 else 24, color=palette["text"])
            if spec.get("author"):
                p = frame.add_paragraph()
                p.space_before = Pt(18)
                _write_runs(p, f"— {spec['author']}", size=18, color=palette["muted"])
        elif layout == "stats":
            _slide_title(slide, heading, palette, W)
            stats = [s for s in spec.get("stats") or [] if isinstance(s, dict)][:4]
            if stats:
                gap = Emu(int(W * 0.025))
                card_w = Emu(int((inner - gap * (len(stats) - 1)) / len(stats)))
                for i, stat in enumerate(stats):
                    left = Emu(margin + i * (card_w + gap))
                    card = slide.shapes.add_shape(1, left, Emu(int(H * 0.32)), card_w, Emu(int(H * 0.38)))
                    _fill(card, palette["accent2"])
                    frame = card.text_frame
                    frame.vertical_anchor = MSO_ANCHOR.MIDDLE
                    frame.word_wrap = True
                    value = str(stat.get("value") or "")
                    p = frame.paragraphs[0]
                    p.alignment = PP_ALIGN.CENTER
                    _write_runs(p, value, size=48 if len(value) <= 6 else 34, color=palette["accent"], bold=True)
                    p = frame.add_paragraph()
                    p.alignment = PP_ALIGN.CENTER
                    _write_runs(p, str(stat.get("label") or ""), size=16, color=palette["text"])
                    if stat.get("detail"):
                        p = frame.add_paragraph()
                        p.alignment = PP_ALIGN.CENTER
                        _write_runs(p, str(stat["detail"]), size=12, color=palette["muted"])
            if spec.get("bullets"):
                _bullets(slide, spec["bullets"], margin, Emu(int(H * 0.75)), inner, Emu(int(H * 0.18)), palette, base=16)
        else:
            _slide_title(slide, heading, palette, W)
            _bullets(slide, spec.get("bullets") or spec.get("text") or [], margin, body_top, inner, body_h, palette)
        if layout not in ("title", "closing") and total > 1:
            footer = _textbox(slide, Emu(int(W * 0.88)), Emu(int(H * 0.93)), Emu(int(W * 0.08)), Emu(int(H * 0.04)))
            footer.paragraphs[0].alignment = PP_ALIGN.RIGHT
            _write_runs(footer.paragraphs[0], f"{number} / {total}", size=11,
                        color="C9D3E0" if dark else palette["muted"])
        _slide_brand(slide, brand, W, H, dark=dark, palette=palette, cover=layout in ("title", "closing"))
        notes = spec.get("notes")
        if notes:
            slide.notes_slide.notes_text_frame.text = str(notes)
    buffer = io.BytesIO()
    prs.save(buffer)
    return buffer.getvalue()


# ---------------------------------------------------------------- calcolo delle formule semplici
# I file creati da Lumen (openpyxl) non contengono i risultati delle formule finché Excel non li ricalcola.
# Per anteprima e lettura calcoliamo le formule più comuni; il resto resta mostrato come formula.
FORMULA_TOKEN = re.compile(r"""\s*(?:
    (?P<num>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)
  | (?P<str>"(?:[^"]|"")*")
  | (?P<colref>(?:(?:'[^']+'|[A-Za-z_][\w.]*)!)?\$?[A-Za-z]{1,3}:\$?[A-Za-z]{1,3}(?![\w(]))
  | (?P<ref>(?:(?:'[^']+'|[A-Za-z_][\w.]*)!)?\$?[A-Za-z]{1,3}\$?\d+(?::\$?[A-Za-z]{1,3}\$?\d+)?)
  | (?P<name>[A-Za-z_][\w.]*)
  | (?P<op><=|>=|<>|[-+*/^&=<>(),;:%])
)""", re.X)
DIV0 = "#DIV/0!"
ERRORS = (DIV0, "#VALUE!", "#NUM!", "#N/A", "#REF!")


def _serial(value: Any) -> Any:
    """Date come numeri di serie di Excel (giorni dal 30/12/1899), il resto invariato."""
    if isinstance(value, dt.datetime):
        return (value - dt.datetime(1899, 12, 30)).total_seconds() / 86400
    if isinstance(value, dt.date):
        return (value - dt.date(1899, 12, 30)).days
    return value


def _comparable(left: Any, right: Any) -> tuple[Any, Any]:
    """Come Excel: le date sono numeri, una cella vuota vale "" o 0, i testi si confrontano senza maiuscole."""
    left, right = _serial(left), _serial(right)
    if left is None:
        left = "" if isinstance(right, str) else 0
    if right is None:
        right = "" if isinstance(left, str) else 0
    if isinstance(left, str) and isinstance(right, str):
        return left.lower(), right.lower()
    if isinstance(left, str) != isinstance(right, str):
        # In Excel il testo è sempre «maggiore» di un numero: lo rendiamo confrontabile senza errori.
        return (1, left) if isinstance(left, str) else (0, left), (1, right) if isinstance(right, str) else (0, right)
    return left, right


class _Unsupported(Exception):
    pass


class FormulaEvaluator:
    def __init__(self, values, formulas, *, max_depth: int = 60) -> None:
        self.values, self.formulas, self.max_depth = values, formulas, max_depth
        self.cache: dict[tuple[str, int, int], Any] = {}
        self.active: set[tuple[str, int, int]] = set()

    def value(self, sheet: str, row: int, col: int) -> Any:
        key = (sheet, row, col)
        if key in self.cache:
            return self.cache[key]
        cached = self.values[sheet].cell(row, col).value
        formula = self.formulas[sheet].cell(row, col).value
        if cached is not None:
            return cached
        if not (isinstance(formula, str) and formula.startswith("=")):
            return formula
        if key in self.active or len(self.active) > self.max_depth:
            raise _Unsupported("riferimento circolare")
        self.active.add(key)
        try:
            result = _FormulaParser(self, sheet, formula[1:]).parse()
        finally:
            self.active.discard(key)
        self.cache[key] = result
        return result

    def expression(self, sheet: str, text: str) -> Any:
        """Valore di una formula non scritta in una cella (per esempio una regola di formattazione condizionale)."""
        try:
            return _FormulaParser(self, sheet, text.lstrip("=")).parse()
        except (_Unsupported, KeyError, ValueError, TypeError, OverflowError, RecursionError, ZeroDivisionError):
            return None

    def evaluate(self, sheet: str, row: int, col: int) -> Any:
        """Valore calcolato della cella, o None se la formula usa funzioni non supportate."""
        try:
            return self.value(sheet, row, col)
        except (_Unsupported, KeyError, ValueError, TypeError, OverflowError, RecursionError):
            return None


class _FormulaParser:
    FUNCTIONS = {
        "SUM": "sum", "SOMMA": "sum", "AVERAGE": "avg", "MEDIA": "avg", "MIN": "min", "MAX": "max",
        "COUNT": "count", "CONTA.NUMERI": "count", "COUNTA": "counta", "CONTA.VALORI": "counta",
        "PRODUCT": "product", "PRODOTTO": "product", "ROUND": "round", "ARROTONDA": "round", "ABS": "abs",
        "IF": "if", "SE": "if", "IFERROR": "iferror", "SE.ERRORE": "iferror",
        "SUMIF": "sumif", "SOMMA.SE": "sumif", "COUNTIF": "countif", "CONTA.SE": "countif",
        "AVERAGEIF": "averageif", "MEDIA.SE": "averageif",
        "SUMIFS": "sumifs", "SOMMA.PIÙ.SE": "sumifs", "COUNTIFS": "countifs", "CONTA.PIÙ.SE": "countifs",
        "AVERAGEIFS": "averageifs", "MEDIA.PIÙ.SE": "averageifs",
        "MAXIFS": "maxifs", "MAX.PIÙ.SE": "maxifs", "MINIFS": "minifs", "MIN.PIÙ.SE": "minifs",
        "_XLFN.MAXIFS": "maxifs", "_XLFN.MINIFS": "minifs",
        "AND": "and", "E": "and", "OR": "or", "O": "or", "NOT": "not", "NON": "not", "TODAY": "today", "OGGI": "today",
        "ISNUMBER": "isnumber", "VAL.NUMERO": "isnumber", "ISBLANK": "isblank", "VAL.VUOTO": "isblank",
        "LEN": "len", "LUNGHEZZA": "len", "SEARCH": "search", "RICERCA": "search",
        "LARGE": "large", "GRANDE": "large", "SMALL": "small", "PICCOLO": "small",
        "INT": "int", "DATE": "date", "DATA": "date",
    }
    CONDITIONAL = {"sumif", "countif", "averageif", "sumifs", "countifs", "averageifs", "maxifs", "minifs"}

    def __init__(self, ev: FormulaEvaluator, sheet: str, text: str) -> None:
        self.ev, self.sheet = ev, sheet
        self.tokens = []
        pos = 0
        while pos < len(text):
            m = FORMULA_TOKEN.match(text, pos)
            if not m or m.end() == pos:
                if text[pos:].strip():
                    raise _Unsupported(text[pos:])
                break
            kind = m.lastgroup
            self.tokens.append((kind, m.group(kind)))
            pos = m.end()
        self.i = 0

    def peek(self) -> tuple[str, str] | None:
        return self.tokens[self.i] if self.i < len(self.tokens) else None

    def take(self, value: str | None = None) -> tuple[str, str]:
        token = self.peek()
        if token is None or (value is not None and token[1] != value):
            raise _Unsupported(f"atteso {value}")
        self.i += 1
        return token

    def parse(self) -> Any:
        result = self.compare()
        if self.peek() is not None:
            raise _Unsupported("formula non riconosciuta")
        return self.scalar(result)

    def compare(self) -> Any:
        left = self.concat()
        token = self.peek()
        if token and token[1] in ("=", "<>", "<", ">", "<=", ">="):
            op = self.take()[1]
            right = self.scalar(self.concat())
            left, right = _comparable(self.scalar(left), right)
            ops = {"=": lambda a, b: a == b, "<>": lambda a, b: a != b, "<": lambda a, b: a < b,
                   ">": lambda a, b: a > b, "<=": lambda a, b: a <= b, ">=": lambda a, b: a >= b}
            return ops[op](left, right)
        return left

    def concat(self) -> Any:
        left = self.additive()
        while (token := self.peek()) and token[1] == "&":
            self.take()
            left = f"{self.text(left)}{self.text(self.additive())}"
        return left

    def additive(self) -> Any:
        left = self.term()
        while (token := self.peek()) and token[1] in "+-" and token[0] == "op":
            op = self.take()[1]
            right = self.number(self.term())
            left = self.number(left)
            left = left + right if op == "+" else left - right
        return left

    def term(self) -> Any:
        left = self.power()
        while (token := self.peek()) and token[1] in "*/" and token[0] == "op":
            op = self.take()[1]
            right = self.number(self.power())
            left = self.number(left)
            if op == "/" and right == 0:
                return DIV0
            left = left * right if op == "*" else left / right
        return left

    def power(self) -> Any:
        left = self.unary()
        while (token := self.peek()) and token[1] == "^":
            self.take()
            left = self.number(left) ** self.number(self.unary())
        return left

    def unary(self) -> Any:
        token = self.peek()
        if token and token[1] in "+-" and token[0] == "op":
            self.take()
            value = self.number(self.unary())
            return -value if token[1] == "-" else value
        value = self.primary()
        if (token := self.peek()) and token[1] == "%":
            self.take()
            value = self.number(value) / 100
        return value

    def primary(self) -> Any:
        kind, text = self.take()
        if kind == "num":
            return float(text) if any(c in text for c in ".eE") else int(text)
        if kind == "str":
            return text[1:-1].replace('""', '"')
        if kind == "ref":
            return self.reference(text)
        if kind == "colref":
            return self.columns(text)
        if kind == "name":
            upper = text.upper()
            if upper in ("TRUE", "VERO"):
                return True
            if upper in ("FALSE", "FALSO"):
                return False
            if (token := self.peek()) and token[1] == "(":
                return self.call(upper)
            raise _Unsupported(text)
        if text == "(":
            value = self.compare()
            self.take(")")
            return value
        raise _Unsupported(text)

    def reference(self, text: str) -> Any:
        from openpyxl.utils import column_index_from_string
        sheet = self.sheet
        if "!" in text:
            sheet, text = text.rsplit("!", 1)
            sheet = sheet.strip("'")
        cells = text.replace("$", "").split(":")
        coords = []
        for cell in cells:
            m = re.fullmatch(r"([A-Za-z]{1,3})(\d+)", cell)
            if not m:
                raise _Unsupported(cell)
            coords.append((int(m.group(2)), column_index_from_string(m.group(1).upper())))
        if len(coords) == 1:
            return self.ev.value(sheet, *coords[0])
        (r1, c1), (r2, c2) = coords
        if (abs(r2 - r1) + 1) * (abs(c2 - c1) + 1) > 100_000:
            raise _Unsupported("intervallo troppo grande")
        return [self.ev.value(sheet, r, c) for r in range(min(r1, r2), max(r1, r2) + 1)
                for c in range(min(c1, c2), max(c1, c2) + 1)]

    def columns(self, text: str) -> list[Any]:
        """Colonne intere (A:A, 'Foglio'!$B:$C): le righe fino all'ultima usata del foglio."""
        from openpyxl.utils import column_index_from_string
        sheet = self.sheet
        if "!" in text:
            sheet, text = text.rsplit("!", 1)
            sheet = sheet.strip("'")
        first, last = (column_index_from_string(c.upper()) for c in text.replace("$", "").split(":"))
        rows = self.ev.formulas[sheet].max_row
        if rows * (abs(last - first) + 1) > 100_000:
            raise _Unsupported("intervallo troppo grande")
        return [self.ev.value(sheet, r, c) for r in range(1, rows + 1)
                for c in range(min(first, last), max(first, last) + 1)]

    @staticmethod
    def matches(value: Any, criterion: Any) -> bool:
        """Criterio di SOMMA.PIÙ.SE / CONTA.PIÙ.SE: 100, "x", ">100", "<>x", "a*", "?b"."""
        if isinstance(criterion, (int, float)) and not isinstance(criterion, bool):
            return isinstance(value, (int, float)) and not isinstance(value, bool) and value == criterion
        if criterion is not None and not isinstance(criterion, str):
            return value == criterion
        text ="" if criterion is None else str(criterion)
        op = ""
        for candidate in ("<=", ">=", "<>", "<", ">", "="):
            if text.startswith(candidate):
                op, text = candidate, text[len(candidate):]
                break
        try:
            number = float(text.replace(",", ".")) if text.strip() else None
        except ValueError:
            number = None
        is_num = isinstance(value, (int, float)) and not isinstance(value, bool)
        if op in ("<", ">", "<=", ">="):
            if number is None or not is_num:
                return False
            return {"<": value < number, ">": value > number, "<=": value <= number, ">=": value >= number}[op]
        if number is not None and is_num:
            equal = value == number
        elif text == "":
            equal = value in (None, "")
        else:
            pattern = "".join(".*" if ch == "*" else "." if ch == "?" else re.escape(ch) for ch in text)
            equal = value is not None and re.fullmatch(pattern, _cell_text(value), re.I | re.S) is not None
        return not equal if op == "<>" else equal

    def conditional(self, fn: str, values: list[Any]) -> Any:
        def as_list(v: Any) -> list[Any]:
            return v if isinstance(v, list) else [v]
        if fn in ("sumif", "countif", "averageif"):
            crit_range, criterion = as_list(values[0]), self.scalar(values[1])
            target = as_list(values[2]) if len(values) > 2 else crit_range
            pairs = [(crit_range, criterion)]
        else:
            if fn == "countifs":
                target, rest = None, values
            else:
                target, rest = as_list(values[0]), values[1:]
            if len(rest) < 2 or len(rest) % 2:
                raise _Unsupported("criteri")
            pairs = [(as_list(rest[i]), self.scalar(rest[i + 1])) for i in range(0, len(rest), 2)]
        size = len(pairs[0][0])
        if any(len(r) != size for r, _ in pairs) or (target is not None and len(target) != size):
            raise _Unsupported("intervalli di dimensioni diverse")
        hits = [i for i in range(size) if all(self.matches(r[i], c) for r, c in pairs)]
        if fn in ("countif", "countifs"):
            return len(hits)
        numbers = [target[i] for i in hits if isinstance(target[i], (int, float)) and not isinstance(target[i], bool)]
        if fn in ("sumif", "sumifs"):
            return sum(numbers)
        if fn in ("averageif", "averageifs"):
            return sum(numbers) / len(numbers) if numbers else DIV0
        if fn == "maxifs":
            return max(numbers) if numbers else 0
        return min(numbers) if numbers else 0

    def args(self) -> list[Any]:
        self.take("(")
        out = []
        if (token := self.peek()) and token[1] == ")":
            self.take()
            return out
        while True:
            out.append(self.compare())
            token = self.take()
            if token[1] == ")":
                return out
            if token[1] not in (",", ";"):
                raise _Unsupported("argomenti")

    def call(self, name: str) -> Any:
        fn = self.FUNCTIONS.get(name)
        if fn is None:
            raise _Unsupported(name)
        if fn == "iferror":
            start = self.i
            try:
                values = self.args()
                return values[1] if values[0] in ERRORS else values[0]
            except (_Unsupported, ZeroDivisionError):
                self.i = start
                raise
        values = self.args()
        if fn in self.CONDITIONAL:
            return self.conditional(fn, values)
        flat = [v for a in values for v in (a if isinstance(a, list) else [a])]
        if DIV0 in flat and fn not in ("counta", "if", "isnumber", "isblank"):
            return DIV0
        if fn in ("and", "or", "not"):
            truth = [bool(self.number(v)) if not isinstance(v, str) else v.upper() in ("TRUE", "VERO")
                     for v in flat if v not in (None, "")]
            if fn == "not":
                return not (truth[0] if truth else False)
            return all(truth) if fn == "and" else any(truth)
        if fn == "today":
            return dt.date.today()
        if fn == "int":
            import math
            return math.floor(self.number(values[0]))
        if fn == "date":
            y, m, d = (int(self.number(v)) for v in values[:3])
            return dt.date(y, 1, 1) + dt.timedelta(days=d - 1) if m == 1 else dt.date(y + (m - 1) // 12, (m - 1) % 12 + 1, 1) + dt.timedelta(days=d - 1)
        if fn == "isnumber":
            value = self.scalar(values[0])
            return isinstance(value, (int, float, dt.date)) and not isinstance(value, bool)
        if fn == "isblank":
            return self.scalar(values[0]) in (None, "")
        if fn == "len":
            return len(self.text(values[0]))
        if fn == "search":
            needle, hay = self.text(values[0]), self.text(values[1])
            start = int(self.number(values[2])) - 1 if len(values) > 2 else 0
            pattern = "".join(".*?" if ch == "*" else "." if ch == "?" else re.escape(ch) for ch in needle)
            m = re.compile(pattern, re.I | re.S).search(hay, max(start, 0))
            return m.start() + 1 if m else "#VALUE!"
        if fn in ("large", "small"):
            k = int(self.number(values[1])) if len(values) > 1 else 1
            ordered = sorted((_serial(v) for v in (values[0] if isinstance(values[0], list) else [values[0]])
                              if isinstance(v, (int, float, dt.date)) and not isinstance(v, bool)), reverse=fn == "large")
            return ordered[k - 1] if 1 <= k <= len(ordered) else "#NUM!"
        numbers = [v for v in flat if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if fn == "sum":
            return sum(numbers)
        if fn == "avg":
            return sum(numbers) / len(numbers) if numbers else DIV0
        if fn == "min":
            return min(numbers) if numbers else 0
        if fn == "max":
            return max(numbers) if numbers else 0
        if fn == "count":
            return len(numbers)
        if fn == "counta":
            return sum(1 for v in flat if v not in (None, ""))
        if fn == "product":
            result = 1
            for v in numbers:
                result *= v
            return result
        if fn == "round":
            return round(self.number(values[0]), int(self.number(values[1])) if len(values) > 1 else 0)
        if fn == "abs":
            return abs(self.number(values[0]))
        if fn == "if":
            cond = self.scalar(values[0])
            return (values[1] if len(values) > 1 else True) if cond else (values[2] if len(values) > 2 else False)
        raise _Unsupported(name)

    @staticmethod
    def scalar(value: Any) -> Any:
        if isinstance(value, list):
            if len(value) != 1:
                raise _Unsupported("intervallo in un'espressione")
            return value[0]
        return value

    def number(self, value: Any) -> float:
        value = self.scalar(value)
        if value is None or value == "":
            return 0
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, (int, float)):
            return value
        if isinstance(value, dt.date):
            return _serial(value)
        if value == DIV0:
            raise _Unsupported(DIV0)
        try:
            return float(str(value).replace(",", "."))
        except ValueError as e:
            raise _Unsupported("testo in un calcolo") from e

    def text(self, value: Any) -> str:
        value = self.scalar(value)
        if value is None:
            return ""
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value)


def format_number(value: Any, fmt: str | None) -> str:
    """Numero scritto come lo mostrerebbe Excel in italiano (separatori, decimali, %, €)."""
    if isinstance(value, bool):
        return "VERO" if value else "FALSO"
    if not isinstance(value, (int, float)):
        return _cell_text(value)
    section = (fmt or "General").split(";")[0]
    if section == "General":
        if isinstance(value, float) and not value.is_integer():
            return f"{value:.10g}".replace(".", ",")
        return str(int(value))
    decimals = 0
    if m := re.search(r"0\.(0+)", section):
        decimals = len(m.group(1))
    percent = "%" in re.sub(r'"[^"]*"|\\.', "", section)  # un % tra virgolette è solo testo
    shown = value * 100 if percent else value
    grouped = "," in section.split(".")[0] or "#,##" in section
    text = f"{abs(shown):,.{decimals}f}" if grouped else f"{abs(shown):.{decimals}f}"
    text = text.replace(",", "\u0001").replace(".", ",").replace("\u0001", ".")
    if shown < 0:
        text = "-" + text
    if percent:
        text += "%"
    if '"' in section:
        # Testo tra virgolette nel formato (es. #,##0 "k€", "N. "0): prima o dopo il numero, come in Excel.
        masked = re.sub(r'"[^"]*"', lambda m: "\0" * len(m.group(0)), section)
        digits = [i for i, ch in enumerate(masked) if ch in "0#?"]
        if digits:
            def literal(raw: str) -> str:
                # Il testo tra virgolette resta com'è; fuori, % (già applicato), _x e *x (spazi) non si vedono.
                out = []
                for quoted, plain in re.findall(r'"([^"]*)"|([^"]+)', raw):
                    out.append(quoted or re.sub(r"\\(.)", r"\1", re.sub(r"[_*].|%", "", plain)))
                return "".join(out)
            head, tail = literal(section[:digits[0]]), literal(section[digits[-1] + 1:])
            return f"{head}{text[:-1] if percent else text}{tail}{'%' if percent else ''}"
    if "€" in section:
        text = f"{text} €" if section.rstrip().endswith(('"€"', "€", '€"')) or section.find("€") > section.find("0") else f"€ {text}"
    return text


# ---------------------------------------------------------------- lettura come testo
def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.10g}"
    if isinstance(value, dt.datetime):
        return value.strftime("%d/%m/%Y %H:%M") if value.time() != dt.time() else value.strftime("%d/%m/%Y")
    if isinstance(value, dt.date):
        return value.strftime("%d/%m/%Y")
    return str(value).replace("\n", " ").replace("|", "\\|")


def _workbooks(path: Path):
    from openpyxl import load_workbook
    values = load_workbook(path, data_only=True, read_only=False)
    formulas = load_workbook(path, data_only=False, read_only=False)
    return values, formulas


def xlsx_text(path: Path) -> str:
    from openpyxl.utils import get_column_letter
    values, formulas = _workbooks(path)
    calc = FormulaEvaluator(values, formulas)
    parts = []
    for ws in values.worksheets:
        fws = formulas[ws.title]
        rows, cols = ws.max_row, ws.max_column
        parts.append(f"## Foglio «{ws.title}» ({rows} righe × {cols} colonne)")
        if rows <= 1 and cols <= 1 and ws.cell(1, 1).value is None:
            parts.append("(vuoto)")
            continue
        shown_cols = min(cols, MAX_TEXT_COLS)
        parts.append("| | " + " | ".join(get_column_letter(c) for c in range(1, shown_cols + 1)) + " |")
        parts.append("|" + "---|" * (shown_cols + 1))
        for r in range(1, min(rows, MAX_TEXT_ROWS) + 1):
            cells = []
            for c in range(1, shown_cols + 1):
                value = ws.cell(r, c).value
                formula = fws.cell(r, c).value
                if value is None and isinstance(formula, str) and formula.startswith("="):
                    value = calc.evaluate(ws.title, r, c)
                text = _cell_text(value)
                if isinstance(formula, str) and formula.startswith("="):
                    text = f"{text} ({formula})" if text else formula
                cells.append(text)
            if any(cells):
                parts.append(f"| {r} | " + " | ".join(cells) + " |")
        if rows > MAX_TEXT_ROWS or cols > MAX_TEXT_COLS:
            parts.append(f"…[mostrate {min(rows, MAX_TEXT_ROWS)} righe e {shown_cols} colonne su {rows}×{cols}]")
    return "\n".join(parts)


def _shape_texts(shape) -> list[str]:
    out = []
    if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
        for p in shape.text_frame.paragraphs:
            text = "".join(r.text for r in p.runs).strip()
            if text:
                out.append(("  " * p.level) + text)
    if getattr(shape, "has_table", False) and shape.has_table:
        for row in shape.table.rows:
            out.append(" | ".join(c.text.strip() for c in row.cells))
    if shape.shape_type == 6:  # gruppo
        for child in shape.shapes:
            out += _shape_texts(child)
    return out


def pptx_text(path: Path) -> str:
    from pptx import Presentation
    prs = Presentation(str(path))
    parts = []
    for number, slide in enumerate(prs.slides, start=1):
        parts.append(f"## Diapositiva {number}")
        for shape in slide.shapes:
            parts += _shape_texts(shape)
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                parts.append(f"Note del relatore: {notes}")
    return "\n".join(parts)


def extract_text(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in (".xlsx", ".xlsm"):
        return xlsx_text(path)
    if ext == ".pptx":
        return pptx_text(path)
    raise OfficeError(f"Formato non supportato: {ext}")


# ---------------------------------------------------------------- anteprima HTML
PREVIEW_CSS = """
:root{color-scheme:light}*{box-sizing:border-box}body{margin:0;background:#eef1f5;font:14px/1.5 Calibri,'Segoe UI',system-ui,sans-serif;color:#1e2733}
.page{background:#fff;max-width:820px;margin:18px auto;padding:56px 64px;box-shadow:0 1px 4px rgba(0,0,0,.12);border-radius:2px}
.page h1.title{font-size:28px;color:#1f3a5f;margin:0 0 14px}.page h1{font-size:21px;color:#1f3a5f;margin:22px 0 8px}
.page h2{font-size:17px;color:#1f3a5f;margin:18px 0 6px}.page h3,.page h4{font-size:15px;color:#1f3a5f;margin:14px 0 4px}
.page p{margin:0 0 8px}.page table{border-collapse:collapse;margin:8px 0 14px;width:100%}.page td,.page th{border:1px solid #c8d0db;padding:4px 8px;vertical-align:top}
.page th,.page tr.head td{background:#dce6f2;font-weight:600}.page blockquote{border-left:3px solid #9fb3cc;margin:8px 0;padding:2px 12px;color:#4b5563;font-style:italic}
.page img{max-width:100%}.page li{margin:2px 0}.page hr{border:0;border-top:1px solid #c8d0db;margin:14px 0}.pb{border-top:1px dashed #b7c0cc;margin:24px -64px;position:relative}
.pb:after{content:'interruzione di pagina';position:absolute;right:8px;top:-9px;font-size:10px;color:#8a94a3;background:#fff;padding:0 4px}
nav{position:sticky;top:0;background:#f7f8fa;border-bottom:1px solid #d5dbe3;padding:6px 10px;display:flex;gap:6px;flex-wrap:wrap;z-index:2}
nav a{font-size:12px;text-decoration:none;color:#1f3a5f;background:#fff;border:1px solid #cfd6e0;border-radius:4px;padding:2px 10px}
.sheet{margin:0 0 24px}.sheet h2{font-size:13px;margin:14px 12px 6px;color:#1f3a5f}.grid{overflow:auto;margin:0 12px;background:#fff;border:1px solid #d5dbe3}
.grid table{border-collapse:collapse;font-size:12px;font-family:Calibri,'Segoe UI',sans-serif}.grid td,.grid th{border:1px solid #e1e5eb;padding:2px 6px;white-space:nowrap;max-width:320px;overflow:hidden;text-overflow:ellipsis}
.grid th{background:#f1f3f6;color:#5a6472;font-weight:500;position:sticky;top:0}.grid td.rn{background:#f1f3f6;color:#5a6472;text-align:right;position:sticky;left:0}
.grid td.num{text-align:right}.grid td.f{color:#1f5fbf}.grid td.calc{background:#f7fbff}.more{font-size:11px;color:#6b7280;margin:6px 12px}
.deck{padding:14px;display:flex;flex-direction:column;gap:14px;align-items:center}.slide-wrap{width:100%;max-width:960px}
.slide-no{font-size:11px;color:#6b7280;margin:0 0 4px}.slide{position:relative;width:100%;aspect-ratio:var(--ratio);overflow:hidden;container-type:inline-size;box-shadow:0 1px 4px rgba(0,0,0,.18);background:#fff}
.slide .sh{position:absolute;overflow:hidden;display:flex;flex-direction:column}.slide .sh p{margin:0;white-space:pre-wrap;line-height:1.15}
.slide .sh img{width:100%;height:100%;object-fit:contain}.slide table{border-collapse:collapse;width:100%;height:100%}.slide td{border:1px solid rgba(0,0,0,.15);padding:.3cqw .6cqw;vertical-align:top}
.charts{display:flex;flex-wrap:wrap;gap:12px;margin:10px 12px}.charts svg.chart{width:100%;max-width:640px;height:auto;border:1px solid #d5dbe3;border-radius:8px}
.doc-chart{max-width:600px;aspect-ratio:16/9;margin:8px auto}
.chart-missing{display:flex;align-items:center;justify-content:center;height:100%;font-size:1.4cqw;color:#6b7280;border:1px dashed #b7c0cc}
.notes{font-size:12px;color:#4b5563;background:#fff;border:1px solid #e1e5eb;border-radius:4px;padding:6px 10px;margin-top:6px;white-space:pre-wrap}
"""


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _page(body: str, title: str) -> str:
    return (f"<!DOCTYPE html><html lang=\"it\"><head><meta charset=\"utf-8\"><title>{_esc(title)}</title>"
            f"<style>{PREVIEW_CSS}</style></head><body>{body}</body></html>")


def _docx_run_html(run) -> str:
    text = _esc(run.text)
    if not text:
        return ""
    if run.bold:
        text = f"<b>{text}</b>"
    if run.italic:
        text = f"<i>{text}</i>"
    if run.underline:
        text = f"<u>{text}</u>"
    if run.font is not None and run.font.strike:
        text = f"<s>{text}</s>"
    if run.font is not None and run.font.name in ("Consolas", "Courier New", "Cascadia Mono"):
        text = f"<code>{text}</code>"
    try:
        color = run.font.color.rgb if run.font is not None and run.font.color is not None and run.font.color.type == 1 else None
    except (AttributeError, ValueError):
        color = None
    if color is not None:
        text = f'<span style="color:#{color}">{text}</span>'
    return text


def paragraph_text(paragraph) -> str:
    """Testo del paragrafo come appare accettando le revisioni (python-docx ignora il testo dentro w:ins)."""
    from docx.oxml.ns import qn
    p = paragraph._p if hasattr(paragraph, "_p") else paragraph
    skip = {qn("w:del"), qn("w:txbxContent"), qn("w:pPr"), qn("w:rPr"), qn("w:moveFrom")}
    out = []
    for node in p.iter(qn("w:t"), qn("w:tab"), qn("w:br"), qn("w:cr")):
        parent, hidden = node.getparent(), False
        while parent is not None and parent is not p:
            if parent.tag in skip:
                hidden = True
                break
            parent = parent.getparent()
        if hidden:
            continue
        if node.tag == qn("w:t"):
            out.append(node.text or "")
        elif node.tag == qn("w:tab"):
            out.append("\t")
        elif node.get(qn("w:type")) in (None, "textWrapping"):
            out.append("\n")
    return "".join(out)


def docx_comments(doc) -> list[dict]:
    """Commenti a margine con autore, testo e frase del documento a cui si riferiscono."""
    from docx.oxml.ns import qn
    try:
        comments = list(doc.comments)
    except Exception:  # noqa: BLE001 - documenti senza parte commenti o con parte non valida
        return []
    if not comments:
        return []
    anchors: dict[str, list[str]] = {}
    active: set[str] = set()
    for node in doc.element.body.iter(qn("w:commentRangeStart"), qn("w:commentRangeEnd"), qn("w:t")):
        if node.tag == qn("w:commentRangeStart"):
            active.add(node.get(qn("w:id")))
        elif node.tag == qn("w:commentRangeEnd"):
            active.discard(node.get(qn("w:id")))
        else:
            for cid in active:
                anchors.setdefault(cid, []).append(node.text or "")
    out = []
    for c in comments:
        text = "\n".join(p.text for p in c.paragraphs).strip()
        out.append({"id": str(c.comment_id), "author": c.author or "", "text": text,
                    "anchor": " ".join("".join(anchors.get(str(c.comment_id), [])).split())})
    return out


def comments_text(doc) -> str:
    items = docx_comments(doc)
    if not items:
        return ""
    lines = ["", "Commenti a margine:"]
    for c in items:
        lines.append(f"- {c['author'] or 'Commento'} su «{c['anchor'][:80]}»: {c['text']}")
    return "\n".join(lines)


def _visible_runs(paragraph) -> list:
    """Run del paragrafo che si vedono accettando le revisioni, compresi quelli in link e testi aggiunti."""
    from docx.oxml.ns import qn
    from docx.text.run import Run
    p = paragraph._p
    skip = {qn("w:del"), qn("w:txbxContent"), qn("w:moveFrom")}
    runs = []
    for r in p.iter(qn("w:r")):
        parent, hidden = r.getparent(), False
        while parent is not None and parent is not p:
            if parent.tag in skip:
                hidden = True
                break
            parent = parent.getparent()
        if not hidden:
            runs.append(Run(r, paragraph))
    return runs


def paragraph_deleted(paragraph) -> bool:
    """Paragrafo eliminato come revisione (segno di paragrafo cancellato e nessun testo rimasto)."""
    from docx.oxml.ns import qn
    p = paragraph._p if hasattr(paragraph, "_p") else paragraph
    mark = p.find(qn("w:pPr") + "/" + qn("w:rPr") + "/" + qn("w:del"))
    return mark is not None and not paragraph_text(p).strip()


def _docx_para_html(paragraph) -> str:
    """Testo del paragrafo con le revisioni di Word: aggiunte sottolineate in blu, eliminazioni barrate in rosso."""
    from docx.oxml.ns import qn
    from docx.text.run import Run

    def deleted(element) -> str:
        text = "".join(t.text or "" for t in element.iter(qn("w:delText")))
        return f'<del style="color:#C0392B">{_esc(text)}</del>' if text else ""

    out, marks = [], 0
    for child in paragraph._p.iterchildren():
        if child.tag == qn("w:r"):
            out.append(_docx_run_html(Run(child, paragraph)))
        elif child.tag == qn("w:ins"):
            inner = "".join(_docx_run_html(Run(r, paragraph)) for r in child.iter(qn("w:r")))
            if inner:
                out.append(f'<ins style="color:#1D6FD1">{inner}</ins>')
        elif child.tag == qn("w:del"):
            out.append(deleted(child))
        elif child.tag == qn("w:commentRangeStart"):
            out.append('<mark style="background:#FFF2B3">')
            marks += 1
        elif child.tag == qn("w:commentRangeEnd") and marks:
            out.append("</mark>")
            marks -= 1
        elif child.tag in (qn("w:hyperlink"), qn("w:smartTag"), qn("w:sdt")):
            out.append("".join(_docx_run_html(Run(r, paragraph)) for r in child.iter(qn("w:r"))))
    return "".join(out) + "</mark>" * marks


CT_CHART = "application/vnd.openxmlformats-officedocument.drawingml.chart+xml"
CT_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
RT_CHART = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart"
RT_PACKAGE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/package"
CHART_EXAMPLE = ('```chart\n{"type": "column", "title": "Fatturato", "categories": ["T1", "T2"], '
                 '"series": [{"name": "2026", "values": [120, 135]}], "number_format": "#,##0 \\"€\\""}\n```')


def _chart_spec(text: Any) -> dict:
    import json
    if isinstance(text, dict):
        return text
    try:
        spec = json.loads(str(text or "").strip())
    except ValueError as e:
        raise OfficeError(f"Il blocco del grafico deve contenere JSON valido, per esempio:\n{CHART_EXAMPLE}") from e
    if not isinstance(spec, dict):
        raise OfficeError(f"Il blocco del grafico deve essere un oggetto JSON, per esempio:\n{CHART_EXAMPLE}")
    return spec


def _docx_add_chart(doc_part, paragraph, text: Any, accent: str, font: str | None) -> None:
    """Grafico vero di Word (modificabile, con i dati in un foglio incorporato) in linea nel paragrafo."""
    from docx.opc.packuri import PackURI
    from docx.opc.part import Part
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls
    from docx.shared import Cm
    from lxml import etree
    from pptx.chart.chart import Chart
    from pptx.oxml import parse_xml as chart_xml
    spec = _chart_spec(text)
    chart_type, data, categories, series, fmt, pie = _chart_data(spec)
    space = chart_xml(data.xml_bytes(chart_type))
    palette = {"accent": accent, "highlight": _mix(accent, "FFFFFF", 0.45), "muted": "5A6472", "text": "1E2733", "bg": "FFFFFF"}
    token = _FONT.set(font or _FONT.get())
    try:
        _style_chart(Chart(space, None), chart_type, spec, categories, series, fmt, pie, palette, size=10)
    finally:
        _FONT.reset(token)
    package = doc_part.package
    used = {str(part.partname) for part in package.iter_parts()}
    n = 1
    while f"/word/charts/chart{n}.xml" in used or f"/word/embeddings/Microsoft_Excel_Sheet{n}.xlsx" in used:
        n += 1
    workbook = Part(PackURI(f"/word/embeddings/Microsoft_Excel_Sheet{n}.xlsx"), CT_XLSX, data.xlsx_blob, package)
    chart_part = Part(PackURI(f"/word/charts/chart{n}.xml"), CT_CHART, b"", package)
    external = etree.SubElement(space, "{http://schemas.openxmlformats.org/drawingml/2006/chart}externalData")
    external.set("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id",
                 chart_part.relate_to(workbook, RT_PACKAGE))
    etree.SubElement(external, "{http://schemas.openxmlformats.org/drawingml/2006/chart}autoUpdate").set("val", "0")
    chart_part._blob = etree.tostring(space, xml_declaration=True, encoding="UTF-8", standalone=True)
    rid = doc_part.relate_to(chart_part, RT_CHART)
    ids = [int(x) for x in doc_part.element.xpath("//wp:docPr/@id") if str(x).isdigit()]
    shape_id = max(ids, default=0) + 1
    width = Cm(float(spec.get("width_cm") or 15.5))
    height = Cm(float(spec.get("height_cm") or (8.5 if not pie else 8)))
    drawing = parse_xml(
        f'<w:drawing {nsdecls("w", "wp", "a", "r")}><wp:inline distT="0" distB="0" distL="0" distR="0">'
        f'<wp:extent cx="{int(width)}" cy="{int(height)}"/><wp:effectExtent l="0" t="0" r="0" b="0"/>'
        f'<wp:docPr id="{shape_id}" name="Grafico {shape_id}"/><wp:cNvGraphicFramePr/>'
        '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart">'
        f'<c:chart xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" r:id="{rid}"/>'
        '</a:graphicData></a:graphic></wp:inline></w:drawing>')
    paragraph.add_run()._r.append(drawing)


def _docx_charts(paragraph, doc) -> str:
    """Grafici di Word disegnati per l'anteprima."""
    from pptx.chart.chart import Chart
    from pptx.oxml import parse_xml as chart_xml
    out = []
    for ref in paragraph._p.xpath(".//c:chart"):
        rid = ref.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
        part = doc.part.related_parts.get(rid) if rid else None
        if part is None:
            continue
        try:
            svg = _pptx_chart_svg(Chart(chart_xml(part.blob), None))
        except Exception:  # noqa: BLE001 - un grafico illeggibile non blocca l'anteprima
            svg = '<div class="chart-missing">Grafico: aprilo in Word per vederlo</div>'
        out.append(f'<div class="doc-chart">{svg}</div>')
    return "".join(out)


def _docx_images(paragraph, doc) -> str:
    out = []
    for blip in paragraph._p.xpath(".//a:blip"):
        rid = blip.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed")
        part = doc.part.related_parts.get(rid) if rid else None
        if part is not None and len(part.blob) <= MAX_IMAGE:
            mime = getattr(part, "content_type", "image/png")
            out.append(f'<img alt="" src="data:{mime};base64,{base64.b64encode(part.blob).decode()}">')
    return "".join(out)


def docx_html(path: Path) -> str:
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    d = docx.Document(str(path))
    parts: list[str] = []
    open_list: str | None = None

    def close_list() -> None:
        nonlocal open_list
        if open_list:
            parts.append(f"</{open_list}>")
            open_list = None

    for child in d.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            p = Paragraph(child, d)
            style = (p.style.name if p.style is not None else "") or ""
            content = _docx_para_html(p) + _docx_images(p, d) + _docx_charts(p, d)
            if 'w:br w:type="page"' in child.xml.replace("'", '"') and not content.strip():
                close_list()
                parts.append('<div class="pb"></div>')
                continue
            if style.startswith("List"):
                kind = "ol" if "Number" in style else "ul"
                if open_list != kind:
                    close_list()
                    parts.append(f"<{kind}>")
                    open_list = kind
                depth = re.search(r"(\d)$", style)
                indent = (int(depth.group(1)) - 1) * 18 if depth else 0
                parts.append(f'<li style="margin-left:{indent}px">{content}</li>')
                continue
            close_list()
            if style == "Title":
                parts.append(f'<h1 class="title">{content}</h1>')
            elif style.startswith("Heading"):
                level = re.search(r"(\d)", style)
                n = min(int(level.group(1)) if level else 1, 4)
                parts.append(f"<h{n}>{content}</h{n}>")
            elif style in ("Quote", "Intense Quote"):
                parts.append(f"<blockquote>{content}</blockquote>")
            elif "w:pBdr" in child.xml and not content.strip():
                parts.append("<hr>")
            else:
                parts.append(f"<p>{content or '&nbsp;'}</p>")
        elif tag == "tbl":
            close_list()
            table = Table(child, d)
            rows = []
            for index, row in enumerate(table.rows):
                cells = "".join(f"<td>{'<br>'.join(_docx_para_html(p) for p in cell.paragraphs)}</td>" for cell in row.cells)
                rows.append(f'<tr class="{"head" if index == 0 else ""}">{cells}</tr>')
            parts.append(f"<table>{''.join(rows)}</table>")
    close_list()
    notes = docx_comments(d)
    if notes:
        items = "".join(
            f'<li><b>{_esc(c["author"] or "Commento")}</b>'
            + (f' su <i>«{_esc(c["anchor"][:120])}»</i>' if c["anchor"] else "")
            + f'<br>{_esc(c["text"])}</li>' for c in notes)
        parts.append('<div style="margin-top:26px;border-top:1px solid #D0D7E2;padding-top:10px">'
                     f'<h3>Commenti ({len(notes)})</h3><ul style="padding-left:18px">{items}</ul></div>')
    return _page(f'<div class="page">{"".join(parts)}</div>', path.name)


def xlsx_html(path: Path) -> str:
    from openpyxl.utils import get_column_letter
    values, formulas = _workbooks(path)
    calc = FormulaEvaluator(values, formulas)
    nav, sheets = [], []
    for index, ws in enumerate(values.worksheets):
        fws = formulas[ws.title]
        anchor = f"s{index}"
        nav.append(f'<a href="#{anchor}">{_esc(ws.title)}</a>')
        rows, cols = min(ws.max_row, MAX_PREVIEW_ROWS), min(ws.max_column, MAX_PREVIEW_COLS)
        head = "<tr><th></th>" + "".join(f"<th>{get_column_letter(c)}</th>" for c in range(1, cols + 1)) + "</tr>"
        dynamic = _conditional_css(fws, calc, rows, cols)
        body = []
        for r in range(1, rows + 1):
            cells = []
            for c in range(1, cols + 1):
                cell = ws.cell(r, c)
                formula = fws.cell(r, c).value
                value = cell.value
                is_formula = isinstance(formula, str) and formula.startswith("=")
                if value is None and is_formula:
                    value = calc.evaluate(ws.title, r, c)
                if value is None and is_formula:
                    text, cls = formula, "f"
                else:
                    numeric = isinstance(value, (int, float)) and not isinstance(value, bool)
                    text = format_number(value, cell.number_format) if numeric else _cell_text(value).replace("\\|", "|")
                    cls = ("num" if numeric else "") + (" calc" if is_formula else "")
                css = _static_css(cell)
                if (r, c) in dynamic:
                    css.update(dynamic[(r, c)])
                if "bar" in css:
                    pct = css.pop("bar")
                    css["background"] = (f"linear-gradient(90deg,#{css.pop('barcolor')}55 {pct:.0f}%,"
                                         f"{css.get('background', 'transparent')} {pct:.0f}%)")
                style = (' style="' + ";".join(f"{k}:{v}" for k, v in css.items()) + '"') if css else ""
                title = f' title="{_esc(formula)}"' if is_formula else ""
                cells.append(f'<td class="{cls}"{style}{title}>{_esc(text)}</td>')
            body.append(f'<tr><td class="rn">{r}</td>{"".join(cells)}</tr>')
        more = ""
        if ws.max_row > MAX_PREVIEW_ROWS or ws.max_column > MAX_PREVIEW_COLS:
            more = f'<div class="more">Anteprima di {rows} righe e {cols} colonne su {ws.max_row}×{ws.max_column}.</div>'
        drawn = []
        for chart in getattr(fws, "_charts", [])[:6]:
            try:
                drawn.append(_xlsx_chart_svg(chart, calc, formulas))
            except Exception:  # noqa: BLE001 - un grafico illeggibile non blocca l'anteprima
                drawn.append('<div class="more">Grafico: aprilo in Excel per vederlo.</div>')
        chart_note = f'<div class="charts">{"".join(drawn)}</div>' if drawn else ""
        sheets.append(f'<section class="sheet" id="{anchor}"><h2>{_esc(ws.title)}</h2>'
                      f'<div class="grid"><table>{head}{"".join(body)}</table></div>{more}{chart_note}</section>')
    nav_html = f"<nav>{''.join(nav)}</nav>" if len(nav) > 1 else ""
    return _page(nav_html + "".join(sheets), path.name)


def _rgb_of(color) -> str | None:
    """Colore esplicito (ARGB) di openpyxl come esadecimale RGB; i colori del tema restano a Excel."""
    try:
        if color is not None and color.type == "rgb" and isinstance(color.rgb, str) and len(color.rgb) >= 6:
            return color.rgb[-6:].upper()
    except (AttributeError, TypeError):
        return None
    return None


def _static_css(cell) -> dict[str, str]:
    css: dict[str, str] = {}
    font = cell.font
    if font is not None and font.bold:
        css["font-weight"] = "600"
    fill = cell.fill
    if fill is not None and fill.fill_type == "solid":
        bg = _rgb_of(fill.fgColor)
        if bg and bg != "000000":
            css["background"] = f"#{bg}"
    if font is not None and (fg := _rgb_of(font.color)):
        css["color"] = f"#{fg}"
    return css


def _rule_formula(rule, origin: str) -> str | None:
    """Formula booleana equivalente alla regola (relativa alla prima cella dell'intervallo)."""
    if rule.type == "expression" and rule.formula:
        return rule.formula[0]
    if rule.type == "cellIs" and rule.formula:
        ops = {"greaterThan": ">", "lessThan": "<", "greaterThanOrEqual": ">=", "lessThanOrEqual": "<=",
               "equal": "=", "notEqual": "<>"}
        if rule.operator in ops:
            return f"{origin}{ops[rule.operator]}{rule.formula[0]}"
        if rule.operator in ("between", "notBetween") and len(rule.formula) > 1:
            inside = f"AND({origin}>={rule.formula[0]},{origin}<={rule.formula[1]})"
            return inside if rule.operator == "between" else f"NOT({inside})"
    if rule.type == "containsText" and rule.text:
        text = rule.text.replace('"', '""')
        return f'ISNUMBER(SEARCH("{text}",{origin}))'
    if rule.type == "notContainsText" and rule.text:
        return f'NOT(ISNUMBER(SEARCH("{rule.text.replace(chr(34), chr(34) * 2)}",{origin})))'
    return None


def _scale_color(colors: list[str], t: float) -> str:
    if len(colors) == 2:
        return _mix(colors[0], colors[1], t)
    return _mix(colors[0], colors[1], t * 2) if t <= 0.5 else _mix(colors[1], colors[2], (t - 0.5) * 2)


def _conditional_css(fws, calc, rows: int, cols: int) -> dict[tuple[int, int], dict[str, str]]:
    """Formattazione condizionale calcolata per l'anteprima: regole a formula, «il valore è», «contiene»,
    scale di colori e barre dei dati. La prima regola (per priorità) che colpisce una proprietà vince."""
    out: dict[tuple[int, int], dict[str, str]] = {}
    try:
        entries = [(rule.priority or 0, cf.sqref, rule) for cf in fws.conditional_formatting for rule in cf.rules]
    except (AttributeError, TypeError):
        return out
    entries.sort(key=lambda e: e[0])
    for _, sqref, rule in entries[:60]:
        for rng in getattr(sqref, "ranges", []):
            r1, c1 = rng.min_row, rng.min_col
            r2, c2 = min(rng.max_row, rows), min(rng.max_col, cols)
            if r1 > r2 or c1 > c2:
                continue
            cells = [(r, c) for r in range(r1, r2 + 1) for c in range(c1, c2 + 1)]
            if rule.type in ("colorScale", "dataBar"):
                nums = {}
                for r, c in cells:
                    v = calc.evaluate(fws.title, r, c)
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        nums[(r, c)] = v
                if not nums:
                    continue
                lo, hi = min(nums.values()), max(nums.values())
                span = (hi - lo) or 1
                if rule.type == "colorScale":
                    colors = [_rgb_of(x) for x in (rule.colorScale.color if rule.colorScale else [])]
                    if len(colors) < 2 or None in colors:
                        continue
                    for key, v in nums.items():
                        out.setdefault(key, {}).setdefault("background", f"#{_scale_color(colors, (v - lo) / span)}")
                else:
                    color = _rgb_of(rule.dataBar.color) if rule.dataBar else None
                    for key, v in nums.items():
                        css = out.setdefault(key, {})
                        if "bar" not in css:
                            css["bar"] = max(0.0, (v - min(lo, 0)) / ((hi - min(lo, 0)) or 1) * 100)
                            css["barcolor"] = color or "638EC6"
                continue
            origin = f"{_col_letter(c1)}{r1}"
            formula = _rule_formula(rule, origin)
            dxf = rule.dxf
            if not formula or dxf is None:
                continue
            bg = None
            if dxf.fill is not None:
                bg = _rgb_of(dxf.fill.bgColor) or _rgb_of(dxf.fill.fgColor)
            fg = _rgb_of(dxf.font.color) if dxf.font is not None else None
            bold = dxf.font is not None and dxf.font.b
            if not (bg or fg or bold):
                continue
            for r, c in cells:
                if r > fws.max_row:
                    continue
                try:
                    text = _translate(formula, origin, r - r1, c - c1)
                except Exception:  # noqa: BLE001 - formula che il traduttore non capisce
                    break
                if calc.expression(fws.title, text) is not True:
                    continue
                css = out.setdefault((r, c), {})
                if bg:
                    css.setdefault("background", f"#{bg}")
                if fg:
                    css.setdefault("color", f"#{fg}")
                if bold:
                    css.setdefault("font-weight", "600")
    return out


def _col_letter(c: int) -> str:
    from openpyxl.utils import get_column_letter
    return get_column_letter(c)


def _color(fill) -> str | None:
    try:
        if fill.type == 1:  # MSO_FILL.SOLID
            return str(fill.fore_color.rgb)
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    return None


def _pptx_chart_svg(chart) -> str:
    from . import chart_svg
    try:
        name = str(chart.chart_type).upper()
        kind = next((k for key, k in (("DOUGHNUT", "doughnut"), ("PIE", "pie"), ("BAR", "bar"), ("LINE", "line"),
                                      ("AREA", "area")) if key in name), "column")
        plot = chart.plots[0]
        categories = [str(c) for c in plot.categories]
        series = [(s.name, list(s.values)) for p in chart.plots for s in p.series]
        title = chart.chart_title.text_frame.text if chart.has_title else ""
        fmt, nf = None, None
        if kind not in ("pie", "doughnut"):
            try:
                nf = chart.value_axis.tick_labels.number_format
            except (AttributeError, ValueError):
                nf = None
            if (not nf or nf == "General") and plot.has_data_labels:
                nf = plot.data_labels.number_format
        if nf and nf != "General":
            fmt = lambda v: format_number(v, nf)  # noqa: E731
        colors = []
        for s in plot.series if kind not in ("pie", "doughnut") else []:
            try:
                fill = s.format.line.color if kind == "line" else s.format.fill.fore_color
                colors.append(str(fill.rgb))
            except (AttributeError, TypeError, ValueError):
                colors.append("")
        if kind in ("pie", "doughnut"):
            for point in plot.series[0].points:
                try:
                    colors.append(str(point.format.fill.fore_color.rgb))
                except (AttributeError, TypeError, ValueError, IndexError):
                    colors.append("")
        svg = chart_svg.render(kind, categories, series, title=title, fmt=fmt, colors=colors)
    except Exception:  # noqa: BLE001 - un grafico che non sappiamo leggere non blocca l'anteprima
        return '<div class="chart-missing">Grafico: aprilo in PowerPoint per vederlo</div>'
    return svg.replace('class="chart"', 'class="chart" style="width:100%;height:100%"', 1)


def _xlsx_ref(calc, ref: str) -> list:
    """Valori calcolati di un riferimento di grafico come 'Foglio'!$B$2:$B$9."""
    from openpyxl.utils.cell import range_boundaries
    if "!" not in ref:
        return []
    sheet, rng = ref.rsplit("!", 1)
    sheet = sheet.strip("'").replace("''", "'")
    c1, r1, c2, r2 = range_boundaries(rng.replace("$", ""))
    if (r2 - r1 + 1) * (c2 - c1 + 1) > 2000:
        return []
    return [calc.evaluate(sheet, r, c) for r in range(r1, r2 + 1) for c in range(c1, c2 + 1)]


def _chart_title(chart) -> str:
    try:
        title = "".join(r.t or "" for p in chart.title.tx.rich.p for r in (p.r or []))
    except AttributeError:
        return ""
    return "" if title == "None" else title


def _fix_empty_chart_titles(wb) -> None:
    """openpyxl rilegge un titolo di grafico vuoto come il testo «None»: senza questa pulizia,
    salvando il file Excel mostrerebbe «None» sopra il grafico."""
    for ws in wb.worksheets:
        for chart in getattr(ws, "_charts", []):
            if chart.title is not None and not _chart_title(chart):
                chart.title = None


def _xlsx_chart_svg(chart, calc, formulas) -> str:
    from . import chart_svg
    name = type(chart).__name__
    kind = {"PieChart": "pie", "PieChart3D": "pie", "DoughnutChart": "doughnut", "LineChart": "line",
            "LineChart3D": "line", "AreaChart": "area", "AreaChart3D": "area"}.get(name, "column")
    if name.startswith("BarChart") and getattr(chart, "type", "col") == "bar":
        kind = "bar"
    title = ""
    title = _chart_title(chart)
    categories, series, fmt = [], [], None
    for i, s in enumerate(chart.series):
        values_ref = getattr(getattr(s.val, "numRef", None), "f", None) if s.val is not None else None
        if not values_ref:
            continue
        values = _xlsx_ref(calc, values_ref)
        if fmt is None:
            from openpyxl.utils.cell import range_boundaries
            sheet, rng = values_ref.rsplit("!", 1)
            c1, r1, _, _ = range_boundaries(rng.replace("$", ""))
            nf = formulas[sheet.strip("'").replace("''", "'")].cell(r1, c1).number_format
            fmt = (lambda v, nf=nf: format_number(v, nf)) if nf != "General" else None
        label = f"Serie {i + 1}"
        tx = getattr(getattr(s, "tx", None), "strRef", None)
        if tx is not None and tx.f:
            got = _xlsx_ref(calc, tx.f)
            label = _cell_text(got[0]) if got else label
        series.append((label, values))
        if not categories and s.cat is not None:
            holder = s.cat.strRef or s.cat.numRef
            if holder is not None and holder.f:
                categories = [_cell_text(v) for v in _xlsx_ref(calc, holder.f)]
    if not title and len(series) == 1 and kind not in ("pie", "doughnut"):
        title = series[0][0]
    return chart_svg.render(kind, categories, series, title=title, fmt=fmt)


def _pptx_shape_html(shape, W: int, H: int, theme_text: str = "1E2733") -> str:
    from pptx.util import Emu
    if shape.left is None or shape.top is None or shape.width is None or shape.height is None:
        return ""
    box = (f"left:{shape.left / W * 100:.3f}%;top:{shape.top / H * 100:.3f}%;"
           f"width:{shape.width / W * 100:.3f}%;height:{shape.height / H * 100:.3f}%;")
    pt_to_cqw = 100 / (W / 12700)
    style = box
    inner = ""
    if shape.shape_type == 13:  # immagine
        try:
            blob, mime = shape.image.blob, shape.image.content_type
            if len(blob) <= MAX_IMAGE:
                inner = f'<img alt="" src="data:{mime};base64,{base64.b64encode(blob).decode()}">'
        except (AttributeError, KeyError, ValueError):
            inner = ""
    elif getattr(shape, "has_chart", False) and shape.has_chart:
        inner = _pptx_chart_svg(shape.chart)
    elif getattr(shape, "has_table", False) and shape.has_table:
        rows = []
        for row in shape.table.rows:
            cells = []
            for cell in row.cells:
                bg = _color(cell.fill)
                runs = [r for p in cell.text_frame.paragraphs for r in p.runs]
                color = next((str(r.font.color.rgb) for r in runs if r.font.color and r.font.color.type is not None), theme_text)
                size = next((r.font.size.pt for r in runs if r.font.size), 14)
                weight = "600" if any(r.font.bold for r in runs) else "400"
                cells.append(f'<td style="background:#{bg or "FFFFFF"};color:#{color};font-size:{size * pt_to_cqw:.3f}cqw;'
                             f'font-weight:{weight}">{_esc(cell.text)}</td>')
            rows.append(f"<tr>{''.join(cells)}</tr>")
        inner = f"<table>{''.join(rows)}</table>"
    else:
        bg = _color(shape.fill) if hasattr(shape, "fill") else None
        if bg:
            style += f"background:#{bg};"
        if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
            frame = shape.text_frame
            anchor = {3: "center", 4: "flex-end"}.get(int(frame.vertical_anchor or 1), "flex-start")
            style += f"justify-content:{anchor};"
            pad = lambda v, d: (v if v is not None else d) / W * 100  # noqa: E731
            style += (f"padding:{pad(frame.margin_top, Emu(45720)) * W / H:.3f}% {pad(frame.margin_right, Emu(91440)):.3f}% "
                      f"{pad(frame.margin_bottom, Emu(45720)) * W / H:.3f}% {pad(frame.margin_left, Emu(91440)):.3f}%;")
            paragraphs = []
            for p in frame.paragraphs:
                align = {2: "center", 3: "right", 4: "justify"}.get(int(p.alignment or 1), "left")
                spans = []
                for r in p.runs:
                    size = (r.font.size.pt if r.font.size else 18) * pt_to_cqw
                    color = str(r.font.color.rgb) if r.font.color and r.font.color.type is not None else theme_text
                    weight = "700" if r.font.bold else "400"
                    italic = "italic" if r.font.italic else "normal"
                    spans.append(f'<span style="font-size:{size:.3f}cqw;color:#{color};font-weight:{weight};'
                                 f'font-style:{italic}">{_esc(r.text)}</span>')
                paragraphs.append(f'<p style="text-align:{align}">{"".join(spans) or "&nbsp;"}</p>')
            inner = "".join(paragraphs)
    if shape.shape_type == 6:
        return "".join(_pptx_shape_html(child, W, H, theme_text) for child in shape.shapes)
    return f'<div class="sh" style="{style}">{inner}</div>'


def pptx_html(path: Path) -> str:
    from pptx import Presentation
    prs = Presentation(str(path))
    W, H = prs.slide_width or 12192000, prs.slide_height or 6858000
    slides = []
    for number, slide in enumerate(prs.slides, start=1):
        bg = None
        try:
            if slide.background.fill.type == 1:
                bg = str(slide.background.fill.fore_color.rgb)
        except (AttributeError, KeyError, TypeError, ValueError):
            bg = None
        dark = bool(bg) and sum(int(bg[i:i + 2], 16) for i in (0, 2, 4)) < 300
        shapes = "".join(_pptx_shape_html(s, W, H, "F2F4F7" if dark else "1E2733") for s in slide.shapes)
        notes = ""
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip():
            notes = f'<div class="notes"><b>Note:</b> {_esc(slide.notes_slide.notes_text_frame.text.strip())}</div>'
        slides.append(f'<div class="slide-wrap"><div class="slide-no">Diapositiva {number}</div>'
                      f'<div class="slide" style="background:#{bg or "FFFFFF"}">{shapes}</div>{notes}</div>')
    return _page(f'<div class="deck" style="--ratio:{W}/{H}">{"".join(slides)}</div>', path.name)


def preview_html(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".docx":
        return docx_html(path)
    if ext in (".xlsx", ".xlsm"):
        return xlsx_html(path)
    if ext == ".pptx":
        return pptx_html(path)
    if ext == ".eml":
        return eml_html(path)
    if ext == ".ics":
        from . import calendar_invite
        return calendar_invite.ics_html(path)
    raise OfficeError(f"Anteprima non disponibile per {ext}")


def summary(path: Path) -> str:
    """Breve descrizione del file appena creato, per la risposta dello strumento."""
    ext = path.suffix.lower()
    try:
        if ext == ".pptx":
            from pptx import Presentation
            return f"{len(Presentation(str(path)).slides)} diapositive"
        if ext in (".xlsx", ".xlsm"):
            from openpyxl import load_workbook
            wb = load_workbook(path, read_only=True)
            try:
                return ", ".join(f"foglio «{ws.title}» ({ws.max_row} righe)" for ws in wb.worksheets)
            finally:
                wb.close()
        if ext == ".docx":
            import docx
            d = docx.Document(str(path))
            words = sum(len(p.text.split()) for p in d.paragraphs)
            return f"{words} parole, {len(d.tables)} tabelle"
        if ext == ".ics":
            from . import calendar_invite
            return calendar_invite.summary(path)
        if ext == ".pdf":
            from pypdf import PdfReader
            reader = PdfReader(str(path))
            return "protetto da password" if reader.is_encrypted else f"{len(reader.pages)} pagine"
    except Exception:  # noqa: BLE001
        return ""
    return ""


# ---------------------------------------------------------------- PDF con Office installato
PDF_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$src = $env:LUMEN_PDF_SRC; $dst = $env:LUMEN_PDF_DST; $ext = [IO.Path]::GetExtension($src).ToLower()
if ($ext -eq '.docx' -or $ext -eq '.doc' -or $ext -eq '.rtf' -or $ext -eq '.odt') {
  $app = New-Object -ComObject Word.Application; $app.Visible = $false; $app.DisplayAlerts = 0
  try { $doc = $app.Documents.Open($src, $false, $true); $doc.ExportAsFixedFormat($dst, 17); $doc.Close($false) } finally { $app.Quit() }
} elseif ($ext -eq '.xlsx' -or $ext -eq '.xlsm' -or $ext -eq '.xls' -or $ext -eq '.csv') {
  $app = New-Object -ComObject Excel.Application; $app.Visible = $false; $app.DisplayAlerts = $false
  try { $wb = $app.Workbooks.Open($src, 0, $true); $wb.ExportAsFixedFormat(0, $dst); $wb.Close($false) } finally { $app.Quit() }
} elseif ($ext -eq '.pptx' -or $ext -eq '.ppt') {
  $app = New-Object -ComObject PowerPoint.Application
  try { $pres = $app.Presentations.Open($src, $true, $false, $false); $pres.SaveAs($dst, 32); $pres.Close() } finally { $app.Quit() }
} else { throw "Formato non convertibile: $ext" }
"""
PDF_SOURCES = {".docx", ".doc", ".rtf", ".odt", ".xlsx", ".xlsm", ".xls", ".csv", ".pptx", ".ppt"}


def office_available() -> dict[str, bool]:
    """Quali applicazioni Office sono registrate (servono per l'esportazione in PDF)."""
    try:
        import winreg
    except ImportError:
        return {"word": False, "excel": False, "powerpoint": False}
    out = {}
    for key, prog in (("word", "Word.Application"), ("excel", "Excel.Application"), ("powerpoint", "PowerPoint.Application")):
        try:
            winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog))
            out[key] = True
        except OSError:
            out[key] = False
    return out


def export_pdf(source: Path, target: Path, *, timeout: int = 180) -> Path:
    """Converte un documento Office in PDF con Word, Excel o PowerPoint installati sul PC."""
    import os
    import subprocess
    ext = source.suffix.lower()
    if ext not in PDF_SOURCES:
        raise OfficeError(f"Non so convertire in PDF i file {ext}.")
    needed = "word" if ext in (".docx", ".doc", ".rtf", ".odt") else "excel" if ext in (".xlsx", ".xlsm", ".xls", ".csv") else "powerpoint"
    if not office_available().get(needed):
        raise OfficeError("Per esportare in PDF serve Microsoft Office installato su questo PC.")
    target.parent.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "LUMEN_PDF_SRC": str(source.resolve()), "LUMEN_PDF_DST": str(target.resolve())}
    try:
        result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                 "-Command", PDF_SCRIPT], env=env, capture_output=True, text=True, timeout=timeout,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as e:
        raise OfficeError("Office non ha completato l'esportazione entro il tempo previsto.") from e
    if result.returncode != 0 or not target.is_file():
        detail = (result.stderr or result.stdout or "").strip().splitlines()
        raise OfficeError("Esportazione in PDF non riuscita" + (f": {detail[0][:300]}" if detail else "."))
    return target

# ---------------------------------------------------------------- modifica di fogli Excel esistenti
MAX_EDIT_OPS = 200
MAX_EDIT_ROWS = 5000
REF = re.compile(r"(?<![A-Za-z0-9_.$])((?:'[^']+'|[A-Za-z0-9_À-ÿ]+)!)?(\$?)([A-Z]{1,3})(\$?)(\d+)(?![\d(A-Za-z_])"
                 r"(?::(\$?)([A-Z]{1,3})(\$?)(\d+)(?![\d(A-Za-z_]))?")
TOTAL_LABEL = re.compile(r"(?i)^\s*(totale|totali|total|totale generale|somma)\b")


def _find_sheet(wb, name: Any):
    if name in (None, ""):
        return wb.worksheets[0]
    wanted = str(name).strip().lower()
    for ws in wb.worksheets:
        if ws.title.lower() == wanted:
            return ws
    raise OfficeError(f"Il foglio «{name}» non esiste. Fogli presenti: {', '.join(ws.title for ws in wb.worksheets)}.")


def _last_row(ws) -> int:
    for r in range(ws.max_row, 0, -1):
        if any(ws.cell(r, c).value not in (None, "") for c in range(1, ws.max_column + 1)):
            return r
    return 0


def _header_row(ws) -> tuple[int, list[str]]:
    """Prima riga (tra le prime 10) con almeno due intestazioni testuali e nessuna formula."""
    for r in range(1, min(ws.max_row, 10) + 1):
        values = [ws.cell(r, c).value for c in range(1, ws.max_column + 1)]
        filled = [v for v in values if v not in (None, "")]
        if len(filled) >= 2 and all(isinstance(v, str) and not v.startswith("=") for v in filled):
            return r, ["" if v is None else str(v).strip() for v in values]
    return 0, []


def _is_total_row(ws, r: int) -> bool:
    if r <= 0:
        return False
    cells = [ws.cell(r, c).value for c in range(1, ws.max_column + 1)]
    label = any(isinstance(v, str) and TOTAL_LABEL.match(v) for v in cells)
    sums = any(isinstance(v, str) and v.upper().startswith(("=SUM(", "=SOMMA(", "=SUBTOTAL(")) for v in cells)
    return label and sums


def _shift_ref_row(row: int, at: int, delta: int, end: bool) -> int | None:
    if delta > 0:
        return row + delta if row >= at else row
    removed_last = at - delta - 1
    if row < at:
        return row
    if row > removed_last:
        return row + delta
    # riga eliminata: un estremo di intervallo si stringe, un riferimento singolo diventa #REF!
    return None if end is None else (at - 1 if end else at)


def _shift_formula(formula: str, sheet_title: str, own: bool, at: int, delta: int) -> str:
    parts = re.split(r'("[^"]*")', formula)
    for i in range(0, len(parts), 2):
        def repl(m: re.Match) -> str:
            prefix = m.group(1)
            target = prefix[:-1].strip("'").lower() if prefix else None
            if (target is None and not own) or (target is not None and target != sheet_title.lower()):
                return m.group(0)
            if m.group(9):
                start = _shift_ref_row(int(m.group(5)), at, delta, False)
                stop = _shift_ref_row(int(m.group(9)), at, delta, True)
                if start is None or stop is None or stop < start:
                    return "#REF!"
                return (f"{prefix or ''}{m.group(2)}{m.group(3)}{m.group(4)}{start}:"
                        f"{m.group(6)}{m.group(7)}{m.group(8)}{stop}")
            row = _shift_ref_row(int(m.group(5)), at, delta, None)
            return "#REF!" if row is None else f"{prefix or ''}{m.group(2)}{m.group(3)}{m.group(4)}{row}"
        parts[i] = REF.sub(repl, parts[i])
    return "".join(parts)


def _shift_rows(wb, ws, at: int, delta: int) -> None:
    """Inserisce (delta > 0) o elimina (delta < 0) righe aggiornando formule, unioni e filtro come Excel."""
    from openpyxl.worksheet.cell_range import CellRange
    merged = [CellRange(str(r)) for r in ws.merged_cells.ranges]
    for r in merged:
        ws.unmerge_cells(str(r))
    if delta > 0:
        ws.insert_rows(at, delta)
    else:
        ws.delete_rows(at, -delta)
    for sheet in wb.worksheets:
        for row in sheet.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and cell.value.startswith("="):
                    cell.value = _shift_formula(cell.value, ws.title, sheet is ws, at, delta)
    for r in merged:
        lo = _shift_ref_row(r.min_row, at, delta, False)
        hi = _shift_ref_row(r.max_row, at, delta, True)
        if lo is not None and hi is not None and hi >= lo and (hi > lo or r.max_col > r.min_col):
            ws.merge_cells(start_row=lo, start_column=r.min_col, end_row=hi, end_column=r.max_col)
    if ws.auto_filter.ref:
        ws.auto_filter.ref = _shift_formula("=" + ws.auto_filter.ref, ws.title, True, at, delta)[1:]
    for holder in _chart_refs(wb):
        holder.f = _shift_formula("=" + holder.f, ws.title, False, at, delta)[1:]
    _remap_rules(ws, lambda f: _shift_formula(f, ws.title, True, at, delta))


def _chart_refs(wb):
    """Riferimenti (numRef/strRef) delle serie dei grafici di tutti i fogli."""
    for sheet in wb.worksheets:
        for chart in getattr(sheet, "_charts", []):
            for series in getattr(chart, "series", []):
                for attr in ("tx", "val", "cat", "xVal", "yVal"):
                    ref = getattr(series, attr, None)
                    holder = getattr(ref, "numRef", None) or getattr(ref, "strRef", None)
                    if holder is not None and holder.f:
                        yield holder


def _extend_ranges(formula: str, sheet_title: str, own: bool, end_row: int, delta: int) -> str:
    """Allunga gli intervalli che finiscono su end_row (come fa Excel con le righe aggiunte in fondo a una tabella)."""
    parts = re.split(r'("[^"]*")', formula)
    for i in range(0, len(parts), 2):
        def repl(m: re.Match) -> str:
            prefix = m.group(1)
            target = prefix[:-1].strip("'").lower() if prefix else None
            if (target is None and not own) or (target is not None and target != sheet_title.lower()):
                return m.group(0)
            if not m.group(9) or int(m.group(9)) != end_row:
                return m.group(0)
            return (f"{prefix or ''}{m.group(2)}{m.group(3)}{m.group(4)}{m.group(5)}:"
                    f"{m.group(6)}{m.group(7)}{m.group(8)}{end_row + delta}")
        parts[i] = REF.sub(repl, parts[i])
    return "".join(parts)


def _extend_table(wb, ws, end_row: int, delta: int) -> None:
    """Dopo l'aggiunta di righe in fondo ai dati: totali, filtro e grafici includono le nuove righe."""
    for sheet in wb.worksheets:
        for row in sheet.iter_rows(min_row=end_row + 1 if sheet is ws else 1):
            for cell in row:
                if isinstance(cell.value, str) and cell.value.startswith("="):
                    cell.value = _extend_ranges(cell.value, ws.title, sheet is ws, end_row, delta)
    if ws.auto_filter.ref:
        ws.auto_filter.ref = _extend_ranges("=" + ws.auto_filter.ref, ws.title, True, end_row, delta)[1:]
    for holder in _chart_refs(wb):
        holder.f = _extend_ranges("=" + holder.f, ws.title, False, end_row, delta)[1:]
    _remap_rules(ws, lambda f: _extend_ranges(f, ws.title, True, end_row, delta))


def _put(ws, row: int, col: int, raw: Any) -> None:
    from openpyxl.cell.cell import MergedCell
    cell = ws.cell(row, col)
    if isinstance(cell, MergedCell):
        raise OfficeError(f"La cella {cell.coordinate} fa parte di celle unite: scrivi nella prima cella dell'unione.")
    if isinstance(raw, str):
        raw = raw.replace("{row}", str(row)).replace("{riga}", str(row))
    value, fmt = _cell_value(raw)
    cell.value = value
    if fmt and cell.number_format == "General":
        cell.number_format = fmt


def _copy_style(ws, source_row: int, target_row: int, width: int) -> None:
    from copy import copy
    if source_row <= 0:
        return
    for c in range(1, width + 1):
        src = ws.cell(source_row, c)
        if src.has_style:
            dst = ws.cell(target_row, c)
            dst._style = copy(src._style)
    if ws.row_dimensions[source_row].height:
        ws.row_dimensions[target_row].height = ws.row_dimensions[source_row].height


def _match_rows(ws, match: Any) -> list[int]:
    header_at, header = _header_row(ws)
    if not isinstance(match, dict) or not match:
        raise OfficeError("match deve essere un oggetto {colonna: valore}.")
    columns = []
    for key, expected in match.items():
        col = _column_index(key, header)
        if not col:
            raise OfficeError(f"La colonna «{key}» non esiste. Intestazioni: {', '.join(h for h in header if h)}.")
        columns.append((col, expected))
    rows = []
    for r in range(header_at + 1, _last_row(ws) + 1):
        if _is_total_row(ws, r):
            continue
        ok = True
        for col, expected in columns:
            have = ws.cell(r, col).value
            want, _ = _cell_value(expected)
            if isinstance(have, dt.datetime) and isinstance(want, dt.date):
                have = have.date()
            if have != want and str(have or "").strip().lower() != str(expected or "").strip().lower():
                ok = False
                break
        if ok:
            rows.append(r)
    return rows


def _format_range(ws, spec: dict) -> int:
    from openpyxl.styles import Font, PatternFill
    rng = str(spec.get("range") or spec.get("cell") or "").strip()
    if not rng:
        raise OfficeError("format richiede range, per esempio «C2:C20».")
    cells = ws[rng]
    if not isinstance(cells, tuple):
        cells = ((cells,),)
    elif cells and not isinstance(cells[0], tuple):
        cells = (cells,)
    fill = _hex(spec.get("fill"))
    color = _hex(spec.get("color"))
    count = 0
    for row in cells:
        for cell in row:
            if isinstance(spec.get("number_format"), str):
                cell.number_format = spec["number_format"]
            if fill:
                cell.fill = PatternFill("solid", fgColor=fill)
            if "bold" in spec or color:
                font = cell.font
                cell.font = Font(name=font.name, size=font.sz, italic=font.i, underline=font.u,
                                 bold=bool(spec["bold"]) if "bold" in spec else font.b,
                                 color=color or font.color)
            count += 1
    return count


# ---------------------------------------------------------------- formattazione condizionale ed elenchi a discesa
HIGHLIGHT_COLORS = {
    "rosso": ("FFC7CE", "9C0006"), "red": ("FFC7CE", "9C0006"),
    "giallo": ("FFEB9C", "9C5700"), "yellow": ("FFEB9C", "9C5700"), "arancione": ("FCE4D6", "843C0C"), "orange": ("FCE4D6", "843C0C"),
    "verde": ("C6EFCE", "006100"), "green": ("C6EFCE", "006100"),
    "blu": ("DDEBF7", "1F4E78"), "blue": ("DDEBF7", "1F4E78"), "grigio": ("EDEDED", "595959"), "gray": ("EDEDED", "595959"),
}
RULE_ALIASES = {
    "maggiore": ">", "greater": ">", "gt": ">", "minore": "<", "less": "<", "lt": "<", "uguale": "=", "equal": "=",
    "equals": "=", "eq": "=", "diverso": "<>", "not_equal": "<>", "ne": "<>", ">=": ">=", "<=": "<=",
    "tra": "between", "compreso": "between", "contiene": "contains", "non_contiene": "not_contains",
    "vuoto": "empty", "vuota": "empty", "non_vuoto": "not_empty", "scaduto": "past", "scadute": "past", "passato": "past",
    "before_today": "past", "overdue": "past", "in_scadenza": "due_within", "entro": "due_within", "next_days": "due_within",
    "oggi": "today", "duplicati": "duplicates", "duplicate": "duplicates", "primi": "top", "ultimi": "bottom",
    "sopra_media": "above_average", "sotto_media": "below_average", "scala": "scale", "scala_colori": "scale",
    "color_scale": "scale", "barre": "bars", "data_bars": "bars", "barre_dati": "bars",
}
EXTEND_ROWS = 200


def _remap_rules(ws, transform) -> None:
    """Applica transform (testo → testo) agli intervalli e alle formule di formattazione condizionale
    e convalida dei dati, come fa Excel quando si inseriscono o si eliminano righe."""
    from openpyxl.formatting.formatting import ConditionalFormatting, ConditionalFormattingList
    from openpyxl.worksheet.cell_range import MultiCellRange

    def ranges(sqref) -> str:
        out = [transform("=" + str(r))[1:] for r in str(sqref).split()]
        return " ".join(r for r in out if r and "#REF!" not in r)

    old = ws.conditional_formatting
    if old:
        new = ConditionalFormattingList()
        for cf in old:
            target = ranges(cf.sqref)
            if not target:
                continue
            for rule in cf.rules:
                rule.formula = [transform("=" + f)[1:] for f in (rule.formula or [])]
                new._cf_rules.setdefault(ConditionalFormatting(target), []).append(rule)
        new.max_priority = old.max_priority
        ws.conditional_formatting = new
    for dv in list(ws.data_validations.dataValidation):
        target = ranges(dv.sqref)
        if target:
            dv.sqref = MultiCellRange(target)
        else:
            ws.data_validations.dataValidation.remove(dv)


def _rule_target(ws, op: dict, *, extend: bool) -> tuple[str, str, int, int, str, str]:
    """Intervallo della regola: (sqref, riferimento della prima cella per le formule, prima riga, ultima riga,
    intervallo assoluto della colonna, nome leggibile)."""
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.cell_range import CellRange
    if op.get("range"):
        try:
            rng = CellRange(str(op["range"]).replace("$", "").strip())
        except (ValueError, TypeError) as e:
            raise OfficeError(f"Intervallo non valido: {op['range']!r}.") from e
        col = get_column_letter(rng.min_col)
        absolute = f"${col}${rng.min_row}:${col}${rng.max_row}"
        return rng.coord, f"{col}{rng.min_row}", rng.min_row, rng.max_row, absolute, rng.coord
    header_at, header = _header_row(ws)
    ref = op.get("column") or op.get("colonna")
    col = _column_index(ref, header) if ref else None
    if not col:
        raise OfficeError("Indica column (intestazione o lettera) oppure range, per esempio «E2:E50». "
                          f"Intestazioni: {', '.join(h for h in header if h)}.")
    first = header_at + 1
    last = _last_row(ws)
    totals = _is_total_row(ws, last)
    if totals:
        last -= 1
    elif extend:
        last += EXTEND_ROWS  # anche le righe che l'utente aggiungerà in fondo
    last = max(last, first)
    letter = get_column_letter(col)
    absolute = f"${letter}${first}:${letter}${last}"
    name = header[col - 1] or letter
    if op.get("whole_row") or op.get("riga_intera"):
        width = max(len(header), ws.max_column)
        return f"A{first}:{get_column_letter(width)}{last}", f"${letter}{first}", first, last, absolute, name
    return f"{letter}{first}:{letter}{last}", f"{letter}{first}", first, last, absolute, name


def _criterion_literal(value: Any) -> str:
    parsed, _ = _cell_value(value)
    if isinstance(parsed, dt.date):
        return f"DATE({parsed.year},{parsed.month},{parsed.day})"
    if isinstance(parsed, (int, float)) and not isinstance(parsed, bool):
        return repr(parsed)
    return '"' + str(value if value is not None else "").replace('"', '""') + '"'


def _highlight(wb, ws, op: dict) -> str:
    from openpyxl.formatting.rule import ColorScaleRule, DataBarRule, FormulaRule
    from openpyxl.styles import Font, PatternFill
    rule = str(op.get("when") or op.get("rule") or op.get("condition") or "").strip().lower().replace(" ", "_")
    rule = RULE_ALIASES.get(rule, rule)
    value = op.get("value", op.get("valore"))
    sqref, ref, first, last, absolute, name = _rule_target(ws, op, extend=rule != "empty")
    if rule in ("scale", "bars"):
        if op.get("whole_row") or op.get("riga_intera"):
            raise OfficeError("Scala di colori e barre si applicano a una colonna, non alla riga intera.")
        sqref = absolute.replace("$", "")
        if rule == "scale":
            low, mid, high = "F8696B", "FFEB84", "63BE7B"
            if op.get("reverse") or op.get("lower_is_better") or op.get("inverti"):
                low, high = high, low
            ws.conditional_formatting.add(sqref, ColorScaleRule(start_type="min", start_color=low, mid_type="percentile",
                                                                mid_value=50, mid_color=mid, end_type="max", end_color=high))
            return f"«{ws.title}»: scala di colori su {name} ({sqref}), dal rosso al verde"
        color = _hex(op.get("fill")) or "638EC6"
        ws.conditional_formatting.add(sqref, DataBarRule(start_type="min", end_type="max", color=color, showValue=True))
        return f"«{ws.title}»: barre dei dati su {name} ({sqref})"
    guard = f"ISNUMBER({ref})"
    if rule in (">", "<", ">=", "<=", "=", "<>"):
        if value is None:
            raise OfficeError(f"La regola «{rule}» richiede value.")
        literal = _criterion_literal(value)
        if literal.startswith('"'):
            formula = f"{ref}{rule}{literal}" if rule in ("=",) else f"AND(LEN({ref})>0,{ref}{rule}{literal})"
        else:
            formula = f"AND({guard},{ref}{rule}{literal})"
        described = f"{rule} {value}"
    elif rule == "between":
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            raise OfficeError("between richiede value: [minimo, massimo].")
        a, b = (_criterion_literal(v) for v in value)
        formula, described = f"AND({guard},{ref}>={a},{ref}<={b})", f"tra {value[0]} e {value[1]}"
    elif rule in ("contains", "not_contains"):
        text = _criterion_literal(str(value or ""))
        formula = f"ISNUMBER(SEARCH({text},{ref}))" if rule == "contains" else f"AND(LEN({ref})>0,NOT(ISNUMBER(SEARCH({text},{ref}))))"
        described = f"{'contiene' if rule == 'contains' else 'non contiene'} «{value}»"
    elif rule == "empty":
        formula, described = f"LEN({ref})=0", "vuote"
    elif rule == "not_empty":
        formula, described = f"LEN({ref})>0", "compilate"
    elif rule == "past":
        formula, described = f"AND({guard},{ref}<TODAY())", "con data passata"
    elif rule == "today":
        formula, described = f"AND({guard},INT({ref})=TODAY())", "con la data di oggi"
    elif rule == "due_within":
        days = int(value or 7)
        formula, described = f"AND({guard},{ref}>=TODAY(),{ref}<=TODAY()+{days})", f"in scadenza entro {days} giorni"
    elif rule == "duplicates":
        formula, described = f"AND(LEN({ref})>0,COUNTIF({absolute},{ref})>1)", "duplicate"
    elif rule in ("top", "bottom"):
        n = int(value or 10)
        fn = "LARGE" if rule == "top" else "SMALL"
        sign = ">=" if rule == "top" else "<="
        formula = f"AND({guard},{ref}{sign}{fn}({absolute},{n}))"
        described = f"{'più alte' if rule == 'top' else 'più basse'} ({n})"
    elif rule in ("above_average", "below_average"):
        sign = ">" if rule == "above_average" else "<"
        formula = f"AND({guard},{ref}{sign}AVERAGE({absolute}))"
        described = "sopra la media" if rule == "above_average" else "sotto la media"
    elif rule == "formula":
        formula, described = str(value or "").lstrip("="), f"secondo la formula {value}"
        if not formula:
            raise OfficeError("La regola formula richiede value, per esempio «=$F2=\"Aperto\"».")
    else:
        raise OfficeError("when deve essere uno tra >, <, >=, <=, =, <>, between, contains, not_contains, empty, "
                          "not_empty, past (date scadute), due_within (giorni), today, duplicates, top, bottom, "
                          "above_average, below_average, scale, bars o formula.")
    conditions, extra = _where_conditions(ws, op.get("where") or op.get("only_if") or op.get("solo_se"), first)
    if conditions:
        formula = f"AND({formula},{','.join(conditions)})"
        described += f" e {extra}"
    style = str(op.get("style") or op.get("color") or "rosso").strip().lower()
    fill_hex, text_hex = HIGHLIGHT_COLORS.get(style) or ((_hex(style), "") if _hex(style) else HIGHLIGHT_COLORS["rosso"])
    fill_hex = _hex(op.get("fill")) or fill_hex
    text_hex = _hex(op.get("text_color")) or text_hex
    fill = PatternFill(start_color=fill_hex, end_color=fill_hex, fill_type="solid")
    font = Font(color=text_hex or None, bold=bool(op.get("bold")) or None)
    ws.conditional_formatting.add(sqref, FormulaRule(formula=[formula], fill=fill, font=font, stopIfTrue=False))
    # Quante righe corrispondono oggi: il modello lo può dire senza rileggere il file.
    calc = FormulaEvaluator(_NoCache(), {s.title: s for s in wb.worksheets})
    hits = [r for r in range(first, min(last, _last_row(ws)) + 1)
            if calc.expression(ws.title, _translate(formula, ref, r - first, 0)) is True]
    where = "righe" if op.get("whole_row") or op.get("riga_intera") else "celle"
    listed = ""
    if hits:
        # Le righe colpite, riconoscibili dal primo valore: il modello le cita senza indovinarle.
        names = [f"{r} ({_cell_text(ws.cell(r, 1).value)})" if ws.cell(r, 1).value not in (None, "") else str(r)
                 for r in hits[:15]]
        listed = ": righe " + ", ".join(names) + (f" e altre {len(hits) - 15}" if len(hits) > 15 else "")
    return (f"«{ws.title}»: evidenziate le {where} con {name} {described} ({sqref}); è una regola di formattazione "
            f"condizionale, quindi si aggiorna da sola quando cambiano i dati. Oggi corrispondono {len(hits)} righe{listed}")


def _where_conditions(ws, where: Any, first: int) -> tuple[list[str], str]:
    """Condizioni aggiuntive su altre colonne della stessa riga: {Stato: "Aperta"}, {Stato: "<>Pagata"},
    {Importo: ">1000"}, {Stato: ["Aperta", "Sollecitata"]} (una qualsiasi)."""
    from openpyxl.utils import get_column_letter
    if not where:
        return [], ""
    if not isinstance(where, dict):
        raise OfficeError('where deve essere un oggetto {colonna: valore}, per esempio {"Stato": "<>Pagata"}.')
    _, header = _header_row(ws)
    out, words = [], []
    for key, expected in where.items():
        col = _column_index(key, header)
        if not col:
            raise OfficeError(f"La colonna «{key}» di where non esiste. Intestazioni: {', '.join(h for h in header if h)}.")
        ref = f"${get_column_letter(col)}{first}"
        title = header[col - 1] or get_column_letter(col)
        options = expected if isinstance(expected, list) else [expected]
        parts = []
        for option in options:
            text, op = ("" if option is None else str(option)).strip(), "="
            for candidate in ("<>", ">=", "<=", "!=", ">", "<", "="):
                if text.startswith(candidate):
                    op, text = ("<>" if candidate == "!=" else candidate), text[len(candidate):].strip()
                    break
            literal = _criterion_literal(text) if text else '""'
            parts.append(f"{ref}{op}{literal}")
            words.append(f"{title} {'diverso da ' if op == '<>' else op + ' ' if op != '=' else 'uguale a '}{text or 'vuoto'}")
        out.append(parts[0] if len(parts) == 1 else f"OR({','.join(parts)})")
    return out, ", ".join(words)


def _clear_highlights(ws, op: dict) -> str:
    """Toglie le regole di formattazione condizionale delle colonne indicate (o di tutto il foglio)."""
    from openpyxl.formatting.formatting import ConditionalFormattingList
    from openpyxl.utils import column_index_from_string
    from openpyxl.worksheet.cell_range import CellRange
    columns: set[int] | None = None
    if op.get("range"):
        rng = CellRange(str(op["range"]).replace("$", ""))
        columns = set(range(rng.min_col, rng.max_col + 1))
    elif op.get("column") or op.get("columns"):
        _, header = _header_row(ws)
        refs = op.get("columns") or [op.get("column")]
        columns = set()
        for ref in refs if isinstance(refs, list) else [refs]:
            col = _column_index(ref, header)
            if not col:
                raise OfficeError(f"La colonna «{ref}» non esiste.")
            columns.add(col)
    kept, removed = ConditionalFormattingList(), 0
    for cf in ws.conditional_formatting:
        touched = columns is None or any(columns & set(range(r.min_col, r.max_col + 1)) for r in cf.sqref.ranges)
        if touched:
            removed += len(cf.rules)
            continue
        for rule in cf.rules:
            kept._cf_rules.setdefault(cf, []).append(rule)
    kept.max_priority = ws.conditional_formatting.max_priority
    ws.conditional_formatting = kept
    return f"«{ws.title}»: tolte {removed} regole di evidenziazione" + ("" if columns is None else " dalle colonne indicate")


def _translate(formula: str, origin: str, rows: int, cols: int) -> str:
    """Sposta i riferimenti relativi di una formula come quando Excel la copia (rows/cols di distanza)."""
    from openpyxl.formula.translate import Translator
    from openpyxl.utils.cell import coordinate_from_string, column_index_from_string, get_column_letter
    letters, row = coordinate_from_string(origin.replace("$", ""))
    dest = f"{get_column_letter(column_index_from_string(letters) + cols)}{row + rows}"
    return Translator("=" + formula, origin=origin.replace("$", "")).translate_formula(dest)[1:]


def _dropdown(wb, ws, op: dict) -> str:
    from openpyxl.worksheet.datavalidation import DataValidation
    sqref, _, first, last, _, name = _rule_target(ws, op, extend=True)
    if op.get("whole_row") or op.get("riga_intera"):
        raise OfficeError("Un elenco a discesa si applica a una colonna: togli whole_row.")
    options = op.get("options") or op.get("values") or op.get("valori")
    kind = str(op.get("type") or ("list" if options or op.get("source") else "")).strip().lower()
    message = str(op.get("message") or "").strip()
    if kind in ("list", "elenco"):
        if op.get("source"):
            formula, what = "=" + str(op["source"]).lstrip("="), f"valori di {op['source']}"
        else:
            if isinstance(options, str):
                options = [o.strip() for o in re.split(r"[;,]", options) if o.strip()]
            if not isinstance(options, list) or not options:
                raise OfficeError("dropdown richiede options: l'elenco delle scelte, per esempio [\"Aperto\", \"Chiuso\"].")
            options = [str(o).strip() for o in options if str(o).strip()][:200]
            inline = ",".join(options)
            if len(inline) <= 250 and not any("," in o or '"' in o for o in options):
                formula = f'"{inline}"'
            else:
                lists = next((s for s in wb.worksheets if s.title == "Elenchi"), None) or wb.create_sheet("Elenchi")
                lists.sheet_state = "hidden"
                col = lists.max_column + (1 if lists.cell(1, 1).value is not None else 0)
                from openpyxl.utils import get_column_letter
                lists.cell(1, col, name)
                for i, o in enumerate(options, start=2):
                    lists.cell(i, col, o)
                letter = get_column_letter(col)
                formula = f"'Elenchi'!${letter}$2:${letter}${len(options) + 1}"
            what = ", ".join(options[:8]) + (" …" if len(options) > 8 else "")
        dv = DataValidation(type="list", formula1=formula, allow_blank=op.get("allow_blank", True) is not False)
        dv.error = message or f"Scegli un valore dall'elenco ({what})."
    elif kind in ("number", "numero", "decimal", "whole", "intero", "date", "data"):
        vtype = "date" if kind in ("date", "data") else "whole" if kind in ("whole", "intero") else "decimal"
        lo, hi = op.get("min"), op.get("max")
        if lo is None and hi is None:
            raise OfficeError("La convalida numerica o di data richiede min e/o max.")
        literal = _criterion_literal if vtype == "date" else (lambda v: str(_cell_value(v)[0]))
        if lo is not None and hi is not None:
            dv = DataValidation(type=vtype, operator="between", formula1=literal(lo), formula2=literal(hi))
            what = f"tra {lo} e {hi}"
        elif lo is not None:
            dv = DataValidation(type=vtype, operator="greaterThanOrEqual", formula1=literal(lo))
            what = f"almeno {lo}"
        else:
            dv = DataValidation(type=vtype, operator="lessThanOrEqual", formula1=literal(hi))
            what = f"al massimo {hi}"
        dv.allow_blank = True
        dv.error = message or f"Il valore deve essere {'una data ' if vtype == 'date' else ''}{what}."
    else:
        raise OfficeError("dropdown richiede options (elenco di scelte) oppure type number/date con min e max.")
    dv.showErrorMessage = True
    dv.errorTitle = "Valore non valido"
    if op.get("prompt"):
        dv.prompt, dv.showInputMessage = str(op["prompt"]), True
    # Una nuova regola sulla stessa colonna sostituisce la precedente.
    for old in list(ws.data_validations.dataValidation):
        if str(old.sqref) == sqref:
            ws.data_validations.dataValidation.remove(old)
    dv.add(sqref)
    ws.add_data_validation(dv)
    return f"«{ws.title}»: {name} accetta solo {what} ({sqref}, con elenco a discesa)" if dv.type == "list" else \
        f"«{ws.title}»: {name} accetta solo valori {what} ({sqref})"


PIVOT_FUNCTIONS = {
    "sum": "sum", "somma": "sum", "totale": "sum", "count": "count", "conteggio": "count", "conta": "count",
    "numero": "count", "average": "avg", "avg": "avg", "media": "avg", "max": "max", "massimo": "max",
    "min": "min", "minimo": "min",
}
PIVOT_LABELS = {"sum": "Totale", "count": "Numero", "avg": "Media", "max": "Massimo", "min": "Minimo"}
MAX_PIVOT_GROUPS = 500


class _NoCache:
    """Foglio senza valori in cache: il calcolo riparte dalle formule (anche quelle appena scritte)."""
    class _Cell:
        value = None

    def __getitem__(self, sheet):
        return self

    def cell(self, row, col):
        return self._Cell


def _pivot(wb, op: dict, brand: Brand | None) -> str:
    """Foglio di riepilogo raggruppato per una colonna, con formule vive (SOMMA.PIÙ.SE e simili)."""
    from openpyxl.utils import get_column_letter
    src = _find_sheet(wb, op.get("sheet"))
    header_at, header = _header_row(src)
    if not header_at:
        raise OfficeError(f"Nel foglio «{src.title}» non trovo la riga delle intestazioni.")
    group_ref = op.get("group_by") or op.get("rows") or op.get("by")
    gcol = _column_index(group_ref, header)
    if not group_ref or not gcol:
        raise OfficeError(f"pivot richiede group_by: la colonna per cui raggruppare (una di: {', '.join(h for h in header if h)}).")
    default_fn = PIVOT_FUNCTIONS.get(str(op.get("function") or "sum").strip().lower())
    if not default_fn:
        raise OfficeError("function deve essere somma, conteggio, media, max o min.")
    raw_values = op.get("values") if op.get("values") not in (None, "") else op.get("value")
    if raw_values in (None, "", []):
        raw_values = []
    if not isinstance(raw_values, list):
        raw_values = [raw_values]
    measures = []
    for item in raw_values[:8]:
        spec = item if isinstance(item, dict) else {"column": item}
        col = _column_index(spec.get("column") or spec.get("name"), header)
        if not col:
            raise OfficeError(f"La colonna «{spec.get('column') or spec.get('name')}» non esiste.")
        fn = PIVOT_FUNCTIONS.get(str(spec.get("function") or "").strip().lower(), default_fn)
        title = header[col - 1] or get_column_letter(col)
        # Il conteggio conta le righe del gruppo (CONTA.PIÙ.SE), qualunque colonna sia indicata.
        label = str(spec.get("label") or ("Numero di righe" if fn == "count" else f"{PIVOT_LABELS[fn]} {title}"))
        measures.append((col, fn, label))
    if not measures:
        measures.append((None, "count", "Numero di righe"))
    last = _last_row(src)
    if _is_total_row(src, last):
        last -= 1
    groups, seen = [], set()
    for r in range(header_at + 1, last + 1):
        value = src.cell(r, gcol).value
        if value in (None, "") or (isinstance(value, str) and value.startswith("=")):
            continue
        key = value.strip().lower() if isinstance(value, str) else value
        if key not in seen:
            seen.add(key)
            groups.append(value)
    if not groups:
        raise OfficeError(f"La colonna «{header[gcol - 1]}» non ha valori da raggruppare.")
    if len(groups) > MAX_PIVOT_GROUPS:
        raise OfficeError(f"La colonna «{header[gcol - 1]}» ha {len(groups)} valori diversi: troppi per un riepilogo "
                          f"(al massimo {MAX_PIVOT_GROUPS}). Scegli una colonna con meno categorie.")

    quoted = "'" + src.title.replace("'", "''") + "'!"
    glet = get_column_letter(gcol)

    def formula(fn: str, col: int | None, row: int) -> str:
        crit = f"{quoted}${glet}:${glet},$A{row}"
        if fn == "count" or col is None:
            return f"=COUNTIFS({crit})"
        rng = f"{quoted}${get_column_letter(col)}:${get_column_letter(col)}"
        name = {"sum": "SUMIFS", "avg": "AVERAGEIFS", "max": "_xlfn.MAXIFS", "min": "_xlfn.MINIFS"}[fn]
        body = f"{name}({rng},{crit})"
        return f"=IFERROR({body},0)" if fn == "avg" else f"={body}"

    # Ordine: per valore decrescente (predefinito), alfabetico o come compaiono nei dati.
    sort = str(op.get("sort") or "value").strip().lower()
    calc = FormulaEvaluator(_NoCache(), {ws.title: ws for ws in wb.worksheets})
    col, fn, _ = measures[0]
    totals = {}
    for g in groups:
        hits = [r for r in range(header_at + 1, last + 1)
                if _FormulaParser.matches(src.cell(r, gcol).value, g)]
        nums = [v for r in hits if col for v in [calc.evaluate(src.title, r, col)]
                if isinstance(v, (int, float)) and not isinstance(v, bool)]
        totals[id(g)] = (len(hits) if fn == "count" or col is None else
                         sum(nums) if fn == "sum" else (sum(nums) / len(nums) if nums else 0) if fn == "avg" else
                         (max(nums) if nums else 0) if fn == "max" else (min(nums) if nums else 0))
    if sort in ("value", "valore", "desc", "decrescente", "asc", "crescente"):
        groups.sort(key=lambda g: totals[id(g)], reverse=sort not in ("asc", "crescente"))
    elif sort in ("name", "nome", "alfabetico", "a-z"):
        groups.sort(key=lambda g: (0, g, "") if isinstance(g, (int, float)) else
                    (1, g.toordinal(), "") if isinstance(g, dt.date) else (2, 0, str(g).lower()))
    top = op.get("top")
    if isinstance(top, int) and top > 0:
        groups = groups[:top]

    title = op.get("title")
    start = 3 if title else 1
    first = start + 1
    percent = bool(op.get("percent")) and measures[0][1] in ("sum", "count")
    additive = all(fn in ("sum", "count") for _, fn, _ in measures)
    total_row = first + len(groups)
    columns = [header[gcol - 1] or "Gruppo"] + [label for _, _, label in measures]
    if percent:
        columns.append("% sul totale")
    rows = []
    for i, _ in enumerate(groups):
        r = first + i
        row = [""] + [formula(fn, col, r) for col, fn, _ in measures]
        if percent:
            row.append(f"=IFERROR(B{r}/B${total_row},0)")
        rows.append(row)
    formats = {}
    for i, (col, fn, label) in enumerate(measures, start=2):
        fmt = "#,##0" if fn == "count" else None
        if col and fn != "count":
            fmt = next((src.cell(r, col).number_format for r in range(header_at + 1, last + 1)
                        if isinstance(src.cell(r, col).value, (int, float)) and src.cell(r, col).number_format != "General"),
                       "#,##0.00" if fn == "avg" else None)
        if fmt:
            formats[get_column_letter(i)] = fmt
    if percent:
        formats[get_column_letter(len(columns))] = "0.0%"

    name = str(op.get("name") or f"Riepilogo {columns[0]}").strip()
    position = None
    for ws in wb.worksheets:
        if ws.title.lower() == INVALID_SHEET.sub(" ", name).strip()[:31].lower():
            if ws is src:
                raise OfficeError("Il riepilogo non può sostituire il foglio dei dati: scegli un altro name.")
            position = wb.worksheets.index(ws)
            wb.remove(ws)
            break
    chart = op.get("chart")
    chart_spec = None
    if chart:
        kind = chart.get("type") if isinstance(chart, dict) else chart if isinstance(chart, str) else "column"
        chart_spec = {"type": kind, "title": (chart.get("title") if isinstance(chart, dict) else None) or columns[1],
                      "categories": 1, "values": [2]}
    spec = {"name": name, "title": title, "columns": columns, "rows": rows, "number_formats": formats,
            "totals": additive, "chart": chart_spec, "filter": False}
    used = {ws.title.lower() for ws in wb.worksheets}
    _write_sheet(wb, spec, len(wb.worksheets) + 1, used, brand)
    out = wb.worksheets[-1]
    if position is not None:
        wb.move_sheet(out, offset=position - len(wb.worksheets) + 1)
    widest = len(columns[0]) + 2
    for i, g in enumerate(groups):
        cell = out.cell(first + i, 1, g)
        if isinstance(g, dt.date):
            cell.number_format = "dd/mm/yyyy"
        widest = max(widest, min(len(str(g)) + 2, 50))
    out.column_dimensions["A"].width = max(out.column_dimensions["A"].width or 8, widest)
    if additive:
        out.cell(total_row, 1, "Totale")
    if out._charts and fn == "count" and max(totals.values(), default=0) <= 10:
        out._charts[0].y_axis.majorUnit = 1  # conteggi piccoli: niente tacche ripetute (1, 1, 2, 2)
    what = ", ".join(label.lower() for _, _, label in measures)
    # I valori calcolati vanno nel resoconto: così il modello può citarli senza rileggere il file o eseguire codice.
    fmt = formats.get("B")
    shown = "; ".join(f"{_cell_text(g)}: {format_number(totals[id(g)], fmt)}" for g in groups[:12])
    if len(groups) > 12:
        shown += f"; … altri {len(groups) - 12}"
    grand = sum(totals[id(g)] for g in groups) if measures[0][1] in ("sum", "count") else None
    if grand is not None:
        shown += f" (totale {format_number(grand, fmt)})"
    return (f"creato il foglio «{out.title}»: {what} per {columns[0]} ({len(groups)} gruppi, formule collegate a "
            f"«{src.title}» che si aggiornano quando cambiano i dati). {measures[0][2]}: {shown}")


def edit_xlsx(path: Path, operations: list[dict], *, brand: Brand | None = None) -> tuple[bytes, list[str]]:
    """Applica modifiche a un foglio Excel esistente e restituisce il nuovo file con il riepilogo."""
    from openpyxl import load_workbook

    if not isinstance(operations, list) or not operations:
        raise OfficeError("Indica almeno una modifica in operations.")
    if len(operations) > MAX_EDIT_OPS:
        raise OfficeError(f"Al massimo {MAX_EDIT_OPS} modifiche per volta.")
    try:
        wb = load_workbook(path, keep_vba=path.suffix.lower() == ".xlsm", rich_text=True)
    except Exception as e:  # noqa: BLE001
        raise OfficeError(f"Non riesco ad aprire {path.name}: {e}") from e
    _fix_empty_chart_titles(wb)
    log: list[str] = []
    for n, op in enumerate(operations, start=1):
        if not isinstance(op, dict):
            raise OfficeError(f"La modifica {n} deve essere un oggetto.")
        kind = str(op.get("op") or "").strip().lower()
        try:
            if kind == "add_sheet":
                used = {ws.title.lower() for ws in wb.worksheets}
                _write_sheet(wb, op, len(wb.worksheets) + 1, used, brand)
                log.append(f"aggiunto il foglio «{wb.worksheets[-1].title}»")
                continue
            if kind in ("pivot", "summary", "riepilogo"):
                log.append(_pivot(wb, op, brand))
                continue
            ws = _find_sheet(wb, op.get("sheet"))
            if kind == "set":
                cells = op.get("cells") if isinstance(op.get("cells"), dict) else {op.get("cell"): op.get("value")}
                for ref, value in cells.items():
                    m = re.fullmatch(r"\$?([A-Za-z]{1,3})\$?(\d+)", str(ref or "").strip())
                    if not m:
                        raise OfficeError(f"Riferimento di cella non valido: {ref!r}.")
                    from openpyxl.utils import column_index_from_string
                    _put(ws, int(m.group(2)), column_index_from_string(m.group(1).upper()), value)
                log.append(f"«{ws.title}»: aggiornate {len(cells)} celle")
            elif kind == "append_rows":
                rows = op.get("rows") or []
                if not isinstance(rows, list) or not rows or any(not isinstance(r, (list, dict)) for r in rows):
                    raise OfficeError("append_rows richiede rows: lista di righe (liste di valori o oggetti {colonna: valore}).")
                if len(rows) > MAX_EDIT_ROWS:
                    raise OfficeError(f"Al massimo {MAX_EDIT_ROWS} righe per volta.")
                _, header = _header_row(ws)
                last = _last_row(ws)
                if _is_total_row(ws, last):
                    at = last
                    _shift_rows(wb, ws, at, len(rows))
                    _extend_table(wb, ws, at - 1, len(rows))
                    style_from = at - 1
                else:
                    at = last + 1
                    style_from = last
                    _extend_table(wb, ws, last, len(rows))
                header_at, _ = _header_row(ws)
                if style_from == header_at:
                    style_from = 0
                width = max(ws.max_column, max(len(r) if isinstance(r, list) else 0 for r in rows))
                for i, row in enumerate(rows):
                    target = at + i
                    _copy_style(ws, style_from, target, width)
                    if isinstance(row, dict):
                        for key, value in row.items():
                            col = _column_index(key, header)
                            if not col:
                                raise OfficeError(f"La colonna «{key}» non esiste.")
                            _put(ws, target, col, value)
                    else:
                        for c, value in enumerate(row, start=1):
                            _put(ws, target, c, value)
                where = "sopra la riga dei totali" if at != last + 1 else "in fondo"
                log.append(f"«{ws.title}»: aggiunte {len(rows)} righe {where} (righe {at}–{at + len(rows) - 1})")
            elif kind == "update_rows":
                values = op.get("set")
                if not isinstance(values, dict) or not values:
                    raise OfficeError("update_rows richiede set: {colonna: nuovo valore}.")
                _, header = _header_row(ws)
                rows = _match_rows(ws, op.get("match"))
                for r in rows:
                    for key, value in values.items():
                        col = _column_index(key, header)
                        if not col:
                            raise OfficeError(f"La colonna «{key}» non esiste.")
                        _put(ws, r, col, value)
                log.append(f"«{ws.title}»: aggiornate {len(rows)} righe" + ("" if rows else " (nessuna corrispondenza)"))
            elif kind == "delete_rows":
                if op.get("match") is not None:
                    rows = _match_rows(ws, op.get("match"))
                else:
                    start, count = int(op.get("row") or 0), int(op.get("count") or 1)
                    if start < 1 or count < 1:
                        raise OfficeError("delete_rows richiede row (da 1) e count, oppure match.")
                    rows = list(range(start, start + count))
                for r in sorted(rows, reverse=True):
                    _shift_rows(wb, ws, r, -1)
                log.append(f"«{ws.title}»: eliminate {len(rows)} righe")
            elif kind == "insert_rows":
                at, count = int(op.get("row") or 0), int(op.get("count") or 1)
                if at < 1 or not 1 <= count <= MAX_EDIT_ROWS:
                    raise OfficeError("insert_rows richiede row (da 1) e count.")
                _shift_rows(wb, ws, at, count)
                _copy_style(ws, at + count, at, ws.max_column)
                log.append(f"«{ws.title}»: inserite {count} righe vuote dalla riga {at}")
            elif kind == "rename_sheet":
                new = str(op.get("name") or "").strip()
                if not new:
                    raise OfficeError("rename_sheet richiede name.")
                used = {s.title.lower() for s in wb.worksheets if s is not ws}
                old = ws.title
                ws.title = _sheet_name(new, used, 1)
                for sheet in wb.worksheets:
                    for row in sheet.iter_rows():
                        for cell in row:
                            if isinstance(cell.value, str) and cell.value.startswith("=") and old in cell.value:
                                cell.value = cell.value.replace(f"'{old}'!", f"'{ws.title}'!").replace(f"{old}!", f"'{ws.title}'!")
                log.append(f"foglio «{old}» rinominato in «{ws.title}»")
            elif kind == "format":
                log.append(f"«{ws.title}»: formattate {_format_range(ws, op)} celle")
            elif kind in ("highlight", "conditional_format", "evidenzia"):
                log.append(_highlight(wb, ws, op))
            elif kind in ("clear_highlights", "remove_highlights", "togli_evidenziazioni"):
                log.append(_clear_highlights(ws, op))
            elif kind in ("dropdown", "validation", "data_validation", "elenco"):
                log.append(_dropdown(wb, ws, op))
            elif kind == "column_width":
                from openpyxl.utils import get_column_letter
                _, header = _header_row(ws)
                for key, value in (op.get("widths") or {}).items():
                    col = _column_index(key, header)
                    if col and isinstance(value, (int, float)):
                        ws.column_dimensions[get_column_letter(col)].width = float(value)
                log.append(f"«{ws.title}»: larghezze delle colonne aggiornate")
            else:
                raise OfficeError("op deve essere set, append_rows, update_rows, delete_rows, insert_rows, "
                                  "add_sheet, pivot, rename_sheet, format, highlight, clear_highlights, dropdown o column_width.")
        except OfficeError as e:
            raise OfficeError(f"Modifica {n} ({kind or '?'}): {e}") from e
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue(), log


# ---------------------------------------------------------------- modelli con segnaposto {{campo}}
PLACEHOLDER = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")
TEMPLATE_EXT = {".docx", ".pptx", ".xlsx"}
MAX_SERIES = 300


def _key(name: Any) -> str:
    return re.sub(r"\s+", " ", str(name or "")).strip().lower()


def template_value(value: Any) -> str:
    """Valore leggibile in italiano per un segnaposto: date gg/mm/aaaa, decimali con la virgola."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "sì" if value else "no"
    if isinstance(value, dt.datetime):
        return value.strftime("%d/%m/%Y") if not (value.hour or value.minute) else value.strftime("%d/%m/%Y %H:%M")
    if isinstance(value, dt.date):
        return value.strftime("%d/%m/%Y")
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return f"{value:,.2f}".replace(",", "§").replace(".", ",").replace("§", ".")
    return str(value)


def _replace_runs(runs: list, values: dict[str, Any], found: set[str], missing: set[str]) -> None:
    text = "".join(r.text or "" for r in runs)
    if "{{" not in text:
        return
    for m in reversed(list(PLACEHOLDER.finditer(text))):
        key = _key(m.group(1))
        found.add(m.group(1).strip())
        if key not in values:
            missing.add(m.group(1).strip())
            continue
        _splice_runs(runs, *m.span(), template_value(values[key]))


def _splice_runs(runs: list, start: int, end: int, value: str) -> None:
    """Sostituisce il testo tra start ed end (posizioni nel testo unito dei run) mantenendo lo stile del primo run."""
    offsets, pos = [], 0
    for r in runs:
        offsets.append(pos)
        pos += len(r.text or "")
    first = max(i for i, o in enumerate(offsets) if o <= start and (i == len(runs) - 1 or offsets[i + 1] > start))
    last = max((i for i, o in enumerate(offsets) if o < end), default=first)
    head = (runs[first].text or "")[:start - offsets[first]]
    if first >= last:
        runs[first].text = head + value + (runs[first].text or "")[end - offsets[first]:]
    else:
        runs[first].text = head + value
        for i in range(first + 1, last):
            runs[i].text = ""
        runs[last].text = (runs[last].text or "")[end - offsets[last]:]


def _docx_fill(path: Path, values: dict[str, Any], found: set[str], missing: set[str]) -> bytes:
    import docx
    from docx.oxml.ns import qn
    from docx.text.paragraph import Paragraph
    document = docx.Document(str(path))
    roots = [document.element.body]
    for section in document.sections:
        for part in (section.header, section.footer, section.first_page_header, section.first_page_footer,
                     section.even_page_header, section.even_page_footer):
            if not part.is_linked_to_previous:
                roots.append(part._element)
    for root in roots:
        for p in list(root.iter(qn("w:p"))):
            paragraph = Paragraph(p, None)
            _replace_runs(paragraph.runs, values, found, missing)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _pptx_frames(shapes):
    for shape in shapes:
        if shape.shape_type == 6:  # gruppo
            yield from _pptx_frames(shape.shapes)
        if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
            yield shape.text_frame
        if getattr(shape, "has_table", False) and shape.has_table:
            for row in shape.table.rows:
                for cell in row.cells:
                    yield cell.text_frame


def _pptx_fill(path: Path, values: dict[str, Any], found: set[str], missing: set[str]) -> bytes:
    from pptx import Presentation
    deck = Presentation(str(path))
    for slide in deck.slides:
        frames = list(_pptx_frames(slide.shapes))
        if slide.has_notes_slide:
            frames.append(slide.notes_slide.notes_text_frame)
        for frame in frames:
            for paragraph in frame.paragraphs:
                _replace_runs(list(paragraph.runs), values, found, missing)
    buffer = io.BytesIO()
    deck.save(buffer)
    return buffer.getvalue()


def _xlsx_fill(path: Path, values: dict[str, Any], found: set[str], missing: set[str]) -> bytes:
    from openpyxl import load_workbook
    wb = load_workbook(path)
    _fix_empty_chart_titles(wb)
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if not isinstance(cell.value, str) or "{{" not in cell.value:
                    continue
                whole = PLACEHOLDER.fullmatch(cell.value.strip())
                if whole and _key(whole.group(1)) in values:
                    found.add(whole.group(1).strip())
                    raw = values[_key(whole.group(1))]
                    value, fmt = _cell_value(raw) if isinstance(raw, str) else (raw, None)
                    cell.value = value
                    if fmt and cell.number_format == "General":
                        cell.number_format = fmt
                    continue

                def repl(m: re.Match) -> str:
                    found.add(m.group(1).strip())
                    if _key(m.group(1)) not in values:
                        missing.add(m.group(1).strip())
                        return m.group(0)
                    return template_value(values[_key(m.group(1))])
                cell.value = PLACEHOLDER.sub(repl, cell.value)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def fill_template(path: Path, values: dict[str, Any]) -> tuple[bytes, list[str], list[str]]:
    """Sostituisce i segnaposto {{campo}} di un modello Word, PowerPoint o Excel.
    Restituisce il file compilato, i campi trovati e quelli rimasti senza valore."""
    ext = path.suffix.lower()
    if ext not in TEMPLATE_EXT:
        raise OfficeError("Il modello deve essere un file .docx, .pptx o .xlsx.")
    normalized = {_key(k): v for k, v in (values or {}).items()}
    found: set[str] = set()
    missing: set[str] = set()
    data = {".docx": _docx_fill, ".pptx": _pptx_fill, ".xlsx": _xlsx_fill}[ext](path, normalized, found, missing)
    return data, sorted(found), sorted(missing)


def template_fields(path: Path) -> list[str]:
    """Elenco dei segnaposto presenti nel modello, nell'ordine in cui compaiono."""
    _, found, _ = fill_template(path, {})
    return found


def fill_name(pattern: str, values: dict[str, Any], index: int) -> str:
    """Nome di file da un modello come «Lettera {{Cliente}}.docx», senza caratteri non validi."""
    normalized = {_key(k): v for k, v in values.items()}
    normalized.setdefault("n", index)
    name = PLACEHOLDER.sub(lambda m: template_value(normalized.get(_key(m.group(1)), "")), pattern)
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", name).strip(" .")
    return name or f"documento-{index}"


def read_table(path: Path, sheet: Any = None) -> list[dict[str, Any]]:
    """Righe di un foglio Excel o CSV come oggetti {intestazione: valore}, per la compilazione in serie."""
    ext = path.suffix.lower()
    if ext in (".xlsx", ".xlsm"):
        values, formulas = _workbooks(path)
        ws = _find_sheet(formulas, sheet)
        cached = values[ws.title]
        header_at, header = _header_row(ws)
        if not header_at:
            raise OfficeError(f"Nel foglio «{ws.title}» non trovo una riga di intestazioni.")
        evaluator = FormulaEvaluator(values, formulas)
        rows = []
        for r in range(header_at + 1, _last_row(ws) + 1):
            if _is_total_row(ws, r):
                continue
            record = {}
            for c, name in enumerate(header, start=1):
                if not name:
                    continue
                value = cached.cell(r, c).value
                if value is None and isinstance(ws.cell(r, c).value, str) and ws.cell(r, c).value.startswith("="):
                    value = evaluator.value(ws.title, r, c)
                record[name] = value
            if any(v not in (None, "") for v in record.values()):
                rows.append(record)
        return rows
    if ext in (".csv", ".tsv", ".txt"):
        import csv
        text = path.read_text("utf-8-sig", errors="replace")
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=";,\t")
        except csv.Error:
            dialect = csv.excel
        return [dict(r) for r in csv.DictReader(io.StringIO(text), dialect=dialect)
                if any((v or "").strip() for v in r.values())]
    raise OfficeError("I dati per la compilazione in serie devono essere un file .xlsx o .csv.")


# ---------------------------------------------------------------- bozze email (.eml)
EMAIL = re.compile(r"[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+")
MAX_ATTACHMENTS = 20 * 1024 * 1024


def _addresses(value: Any) -> list[str]:
    items = value if isinstance(value, list) else re.split(r"[,;]", str(value or ""))
    out = []
    for item in items:
        item = str(item).strip()
        if not item:
            continue
        if not EMAIL.search(item):
            raise OfficeError(f"Indirizzo email non valido: {item}")
        out.append(item)
    return out


def _email_html(body: str) -> str:
    def inline(text: str) -> str:
        out = []
        for run in inline_runs(text):
            t = html.escape(run["text"])
            if run.get("bold"):
                t = f"<b>{t}</b>"
            if run.get("italic"):
                t = f"<i>{t}</i>"
            if run.get("code"):
                t = f"<code>{t}</code>"
            if run.get("url") and re.match(r"(?i)^(https?:|mailto:)", run["url"]):
                t = f'<a href="{html.escape(run["url"], quote=True)}">{t}</a>'
            out.append(t)
        return "".join(out)

    parts = []
    for chunk in re.split(r"\n\s*\n", body.replace("\r\n", "\n").strip()):
        blocks = markdown_blocks(chunk)
        if len(blocks) == 1 and blocks[0]["type"] == "paragraph":
            parts.append("<p>" + "<br>".join(inline(line.strip()) for line in chunk.split("\n")) + "</p>")
            continue
        open_list = None
        for b in blocks:
            if b["type"] == "item":
                tag = "ol" if b["ordered"] else "ul"
                if open_list != tag:
                    if open_list:
                        parts.append(f"</{open_list}>")
                    parts.append(f"<{tag}>")
                    open_list = tag
                parts.append(f"<li>{inline(b['text'])}</li>")
                continue
            if open_list:
                parts.append(f"</{open_list}>")
                open_list = None
            if b["type"] == "heading":
                parts.append(f"<p><b>{inline(b['text'])}</b></p>")
            elif b["type"] == "table":
                head = "".join(f'<th style="text-align:left;border-bottom:1px solid #999;padding:4px 10px">{inline(h)}</th>' for h in b["header"])
                rows = "".join("<tr>" + "".join(f'<td style="border-bottom:1px solid #ddd;padding:4px 10px">{inline(c)}</td>' for c in r) + "</tr>"
                               for r in b["rows"])
                parts.append(f'<table style="border-collapse:collapse"><tr>{head}</tr>{rows}</table>')
            elif b["type"] == "quote":
                parts.append(f'<blockquote style="border-left:3px solid #ccc;margin:0;padding-left:10px;color:#555">{inline(b["text"])}</blockquote>')
            elif b["type"] == "rule":
                parts.append("<hr>")
            elif b["type"] in ("paragraph", "code"):
                parts.append(f"<p>{inline(b['text'])}</p>")
        if open_list:
            parts.append(f"</{open_list}>")
    font = _FONT.get() or "Calibri"
    return (f'<html><body style="font-family:{html.escape(font, quote=True)},Arial,sans-serif;font-size:11pt;color:#1E2733">'
            + "\n".join(parts) + "</body></html>")


def _email_plain(body: str) -> str:
    lines = []
    for line in body.replace("\r\n", "\n").split("\n"):
        stripped = line.lstrip("#").strip() if HEADING.match(line.strip()) else line
        lines.append(_plain(stripped))
    return "\n".join(lines).strip() + "\n"


def build_eml(*, to: Any, subject: str, body: str, cc: Any = None, bcc: Any = None,
              attachments: list[Path] | None = None, brand: Brand | None = None) -> bytes:
    """Bozza email .eml: Outlook e le altre app di posta la aprono pronta da rivedere e inviare."""
    import mimetypes
    from email.message import EmailMessage
    from email.policy import SMTP

    recipients = _addresses(to)
    if not str(subject or "").strip():
        raise OfficeError("Indica l'oggetto dell'email.")
    if not str(body or "").strip():
        raise OfficeError("Il testo dell'email è vuoto.")
    msg = EmailMessage()
    if recipients:
        msg["To"] = ", ".join(recipients)
    if cc_list := _addresses(cc):
        msg["Cc"] = ", ".join(cc_list)
    if bcc_list := _addresses(bcc):
        msg["Bcc"] = ", ".join(bcc_list)
    msg["Subject"] = str(subject).strip()[:250]
    msg["X-Unsent"] = "1"
    msg.set_content(_email_plain(body))
    token = _FONT.set((brand.font if brand and brand.font else "") or "Calibri")
    try:
        msg.add_alternative(_email_html(body), subtype="html")
    finally:
        _FONT.reset(token)
    total = 0
    for file in attachments or []:
        if not file.is_file():
            raise OfficeError(f"L'allegato {file.name} non esiste.")
        total += file.stat().st_size
        if total > MAX_ATTACHMENTS:
            raise OfficeError("Gli allegati superano 20 MB: allega meno file o file più piccoli.")
        mime = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        main, sub = mime.split("/", 1)
        msg.add_attachment(file.read_bytes(), maintype=main, subtype=sub, filename=file.name)
    return msg.as_bytes(policy=SMTP)


def eml_html(path: Path) -> str:
    from email import policy
    from email.parser import BytesParser
    msg = BytesParser(policy=policy.default).parsebytes(path.read_bytes()[:30 * 1024 * 1024])
    rows = "".join(f"<tr><th>{label}</th><td>{_esc(msg[key])}</td></tr>"
                   for key, label in (("From", "Da"), ("To", "A"), ("Cc", "Cc"), ("Bcc", "Ccn"), ("Subject", "Oggetto"))
                   if msg[key])
    part = msg.get_body(preferencelist=("plain", "html"))
    text = (part.get_content() if part else "").replace("\r\n", "\n")
    if part is not None and part.get_content_type() == "text/html":
        text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", "", text)
        text = html.unescape(re.sub(r"(?s)<[^>]+>", "", re.sub(r"(?i)<br\s*/?>|</p>", "\n", text)))
    files = [p.get_filename() for p in msg.iter_attachments() if p.get_filename()]
    attach = ("<div class='attach'>" + "".join(f"<span>📎 {_esc(f)}</span>" for f in files) + "</div>") if files else ""
    draft = "<div class='draft'>Bozza da rivedere e inviare dalla tua app di posta</div>" if msg["X-Unsent"] else ""
    style = ("<style>.mail{max-width:760px;margin:16px auto;background:#fff;padding:22px 28px;border-radius:4px;"
             "box-shadow:0 1px 4px rgba(0,0,0,.12)}.mail table{border-collapse:collapse;margin-bottom:12px}"
             ".mail th{text-align:left;color:#5A6472;font-weight:600;padding:3px 14px 3px 0;vertical-align:top}"
             ".mail td{padding:3px 0}.body{white-space:pre-wrap;border-top:1px solid #D0D7E2;padding-top:14px;line-height:1.5}"
             ".attach span{display:inline-block;border:1px solid #D0D7E2;border-radius:6px;padding:3px 8px;margin:0 6px 6px 0;font-size:13px}"
             ".draft{font-size:12px;color:#8A5A00;background:#FFF4D6;border-radius:6px;padding:4px 8px;display:inline-block;margin-bottom:10px}</style>")
    return _page(f"{style}<div class='mail'>{draft}<table>{rows}</table>{attach}<div class='body'>{_esc(text)}</div></div>",
                 path.name)

# ---------------------------------------------------------------- modifica di documenti Word esistenti
HEADING_STYLE = re.compile(r"(?i)^(?:heading|titolo|intestazione)\s*(\d)$")
MAX_DOCX_OPS = 100


def _heading_level(paragraph) -> int | None:
    """Livello del titolo (0 = titolo del documento), anche con stili in italiano o livello di struttura."""
    try:
        name = paragraph.style.name if paragraph.style is not None else ""
    except (KeyError, ValueError):
        name = ""
    if name in ("Title", "Titolo"):
        return 0
    if m := HEADING_STYLE.match(name or ""):
        return int(m.group(1))
    from docx.oxml.ns import qn
    ppr = paragraph._p.pPr
    outline = ppr.find(qn("w:outlineLvl")) if ppr is not None else None
    if outline is not None and outline.get(qn("w:val"), "").isdigit() and int(outline.get(qn("w:val"))) < 9:
        return int(outline.get(qn("w:val"))) + 1
    return None


class _DocxInserter:
    """Scrive blocchi Markdown in un documento esistente, subito dopo un elemento (o in fondo al corpo)."""

    def __init__(self, doc, cursor=None, accent: str = "1F3A5F") -> None:
        self.doc, self.cursor, self.accent = doc, cursor, accent
        self.count = 0
        self.elements: list = []

    def _place(self, element) -> None:
        from docx.oxml.ns import qn
        if self.cursor is None:
            body = self.doc.element.body
            sect = body.find(qn("w:sectPr"))
            if sect is not None:
                sect.addprevious(element)
            else:
                body.append(element)
        else:
            self.cursor.addnext(element)
        self.cursor = element
        self.count += 1
        self.elements.append(element)

    def paragraph(self, style: str | None = None):
        from docx.oxml import OxmlElement
        from docx.text.paragraph import Paragraph
        element = OxmlElement("w:p")
        self._place(element)
        para = Paragraph(element, self.doc._body)
        if style:
            try:
                para.style = self.doc.styles[style]
            except (KeyError, ValueError):
                para._lumen_missing = style
        return para

    def write(self, content: str) -> int:
        from docx.enum.text import WD_BREAK
        from docx.shared import Pt, RGBColor
        for block in markdown_blocks(content or ""):
            kind = block["type"]
            if kind == "heading":
                level = min(block["level"], 4)
                para = self.paragraph(f"Heading {level}")
                _docx_runs(para, block["text"], base_bold=hasattr(para, "_lumen_missing"))
                if hasattr(para, "_lumen_missing"):
                    for run in para.runs:
                        run.font.size = Pt({1: 16, 2: 13, 3: 12}.get(level, 11))
                        run.font.color.rgb = RGBColor.from_string(self.accent)
            elif kind == "paragraph":
                _docx_runs(self.paragraph(), block["text"])
            elif kind == "item":
                base = "List Number" if block["ordered"] else "List Bullet"
                style = base if block["level"] == 0 else f"{base} {block['level'] + 1}"
                para = self.paragraph(style)
                text = block["text"]
                if hasattr(para, "_lumen_missing"):
                    text = ("    " * block["level"]) + ("– " if not block["ordered"] else "") + text
                _docx_runs(para, text)
            elif kind == "quote":
                para = self.paragraph("Quote")
                _docx_runs(para, block["text"])
                if hasattr(para, "_lumen_missing"):
                    for run in para.runs:
                        run.italic = True
            elif kind == "code":
                for line in block["text"].split("\n") or [""]:
                    run = self.paragraph().add_run(line or " ")
                    run.font.name = "Consolas"
                    run.font.size = Pt(9.5)
            elif kind == "chart":
                para = self.paragraph()
                para.alignment = 1
                _docx_add_chart(self.doc.part, para, block["text"], self.accent, None)
            elif kind == "rule":
                _docx_border(self.paragraph())
            elif kind == "pagebreak":
                self.paragraph().add_run().add_break(WD_BREAK.PAGE)
            elif kind == "table":
                columns = max([len(block["header"])] + [len(r) for r in block["rows"]])
                table = self.doc.add_table(rows=1, cols=columns)
                try:
                    table.style = self.doc.styles["Table Grid"]
                except (KeyError, ValueError):
                    pass
                for idx in range(columns):
                    cell = table.rows[0].cells[idx]
                    _docx_runs(cell.paragraphs[0], block["header"][idx] if idx < len(block["header"]) else "", base_bold=True)
                    _docx_shade(cell, _mix(self.accent, "FFFFFF", 0.85))
                for row in block["rows"]:
                    cells = table.add_row().cells
                    for idx in range(columns):
                        _docx_runs(cells[idx].paragraphs[0], row[idx] if idx < len(row) else "")
                self._place(table._tbl)
            elif kind == "image":
                raise OfficeError("Nelle modifiche di un documento esistente le immagini non sono supportate: "
                                  "crea un nuovo documento con create_document.")
        return self.count


def _find_paragraph(doc, text: str, *, heading: bool = False):
    needle = re.sub(r"\s+", " ", str(text or "")).strip().lower()
    if not needle:
        raise OfficeError("Indica il testo da cercare nel documento.")
    candidates = [p for p in doc.paragraphs if needle in re.sub(r"\s+", " ", paragraph_text(p)).strip().lower()]
    if heading:
        exact = [p for p in candidates if _heading_level(p) is not None]
        candidates = exact or candidates
    if not candidates:
        raise OfficeError(f"Non trovo «{text}» nel documento.")
    # Un titolo che coincide esattamente vince sulle semplici occorrenze nel testo.
    exact = [p for p in candidates if re.sub(r"\s+", " ", paragraph_text(p)).strip().lower() == needle]
    return (exact or candidates)[0]


def _section_end(doc, heading) -> Any:
    """Ultimo elemento del corpo che appartiene alla sezione aperta dal titolo indicato."""
    from docx.oxml.ns import qn
    from docx.text.paragraph import Paragraph
    level = _heading_level(heading)
    last = heading._p
    element = heading._p.getnext()
    while element is not None and element.tag != qn("w:sectPr"):
        if element.tag == qn("w:p"):
            other = _heading_level(Paragraph(element, doc._body))
            if level is not None and other is not None and other <= level:
                break
            if element.find(".//" + qn("w:sectPr")) is not None:
                last = element
                break
        last = element
        element = element.getnext()
    return last


def _all_paragraphs(doc):
    from docx.oxml.ns import qn
    from docx.text.paragraph import Paragraph
    roots = [doc.element.body]
    for section in doc.sections:
        for part in (section.header, section.footer, section.first_page_header, section.first_page_footer,
                     section.even_page_header, section.even_page_footer):
            if not part.is_linked_to_previous:
                roots.append(part._element)
    for root in roots:
        for p in list(root.iter(qn("w:p"))):
            yield Paragraph(p, doc._body)


def _isolate_runs(runs: list, start: int, end: int) -> list:
    """Divide i run ai confini start/end (posizioni nel testo unito) e restituisce quelli che coprono il tratto."""
    import copy

    from docx.text.run import Run

    def split(at: int) -> None:
        pos = 0
        for i, r in enumerate(runs):
            length = len(r.text or "")
            if pos < at < pos + length:
                clone = copy.deepcopy(r._r)
                r._r.addnext(clone)
                text = r.text
                r.text = text[:at - pos]
                right = Run(clone, r._parent)
                right.text = text[at - pos:]
                runs.insert(i + 1, right)
                return
            pos += length

    split(end)
    split(start)
    pos, matched = 0, []
    for r in runs:
        length = len(r.text or "")
        if start <= pos and pos + length <= end and length:
            matched.append(r)
        pos += length
    return matched


class _Revisions:
    """Revisioni di Word (w:ins / w:del) che l'utente accetta o rifiuta in Word, come «Revisioni» attive."""

    def __init__(self, doc, author: str) -> None:
        from datetime import datetime, timezone
        from docx.oxml.ns import qn
        self.author = author or "Lumen"
        self.date = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        used = [int(e.get(qn("w:id"))) for e in doc.element.body.iter(qn("w:ins"), qn("w:del"))
                if (e.get(qn("w:id")) or "").isdigit()]
        self.next_id = max(used, default=0) + 1
        self.doc = doc

    def mark(self, tag: str):
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        element = OxmlElement(tag)
        element.set(qn("w:id"), str(self.next_id))
        element.set(qn("w:author"), self.author)
        element.set(qn("w:date"), self.date)
        self.next_id += 1
        return element

    def _paragraph_mark(self, p, tag: str) -> None:
        """Segna come aggiunto o eliminato anche il segno di paragrafo, così Word unisce o separa le righe."""
        from docx.oxml.ns import qn
        ppr = p.get_or_add_pPr()
        rpr = ppr.find(qn("w:rPr"))
        if rpr is None:
            from docx.oxml import OxmlElement
            rpr = OxmlElement("w:rPr")
            ppr.append(rpr)
        rpr.append(self.mark(tag))

    def delete_runs(self, runs: list) -> None:
        from docx.oxml.ns import qn
        if not runs:
            return
        wrapper = self.mark("w:del")
        runs[0].addprevious(wrapper)
        for r in runs:
            for t in r.iter(qn("w:t")):
                t.tag = qn("w:delText")
            wrapper.append(r)

    def insert_after(self, anchor, run_template, value: str):
        """Aggiunge value come testo inserito subito dopo anchor, con la formattazione di run_template."""
        import copy

        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.text.run import Run
        wrapper = self.mark("w:ins")
        run = OxmlElement("w:r")
        rpr = run_template.find(qn("w:rPr")) if run_template is not None else None
        if rpr is not None:
            run.append(copy.deepcopy(rpr))
        wrapper.append(run)
        anchor.addnext(wrapper)
        Run(run, None).text = value
        return wrapper

    def mark_inserted(self, element) -> None:
        """Paragrafi e tabelle appena scritti diventano testo aggiunto."""
        from docx.oxml.ns import qn
        paragraphs = [element] if element.tag == qn("w:p") else list(element.iter(qn("w:p")))
        for p in paragraphs:
            runs = [r for r in p.iterchildren(qn("w:r"))]
            if runs:
                wrapper = self.mark("w:ins")
                runs[0].addprevious(wrapper)
                for r in runs:
                    wrapper.append(r)
            self._paragraph_mark(p, "w:ins")
        for tr in element.iter(qn("w:tr")):
            tr.get_or_add_trPr().append(self.mark("w:ins"))

    def mark_deleted(self, element) -> None:
        from docx.oxml.ns import qn
        paragraphs = [element] if element.tag == qn("w:p") else list(element.iter(qn("w:p")))
        for p in paragraphs:
            self.delete_runs([r for r in p.iterchildren(qn("w:r"))])
            for link in list(p.iterchildren(qn("w:hyperlink"))):
                self.delete_runs(list(link.iterchildren(qn("w:r"))))
            self._paragraph_mark(p, "w:del")
        for tr in element.iter(qn("w:tr")):
            tr.get_or_add_trPr().append(self.mark("w:del"))

    def replace(self, runs: list, start: int, end: int, value: str) -> None:
        """Come _splice_runs, ma il testo vecchio resta barrato come eliminazione e il nuovo è un'aggiunta."""
        import copy

        from docx.text.run import Run
        matched = [r._r for r in _isolate_runs(runs, start, end)]
        if not matched:
            return
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        last = matched[-1]
        if value:
            run = OxmlElement("w:r")
            rpr = matched[0].find(qn("w:rPr"))
            if rpr is not None:
                run.append(copy.deepcopy(rpr))
            Run(run, None).text = value
            if last.getparent().tag == qn("w:ins"):
                last.addnext(run)  # dentro un testo già aggiunto: resta parte della stessa aggiunta
            else:
                wrapper = self.mark("w:ins")
                wrapper.append(run)
                last.addnext(wrapper)
        for r in matched:
            parent = r.getparent()
            if parent.tag == qn("w:ins"):
                parent.remove(r)  # togliere testo appena aggiunto equivale a non aggiungerlo
                if parent.find(qn("w:r")) is None:
                    parent.getparent().remove(parent)
            else:
                self.delete_runs([r])

    def enable_tracking(self) -> None:
        """Lascia attive le Revisioni, così anche le correzioni dell'utente restano tracciate."""
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        settings = self.doc.settings.element
        if settings.find(qn("w:trackRevisions")) is None:
            settings.insert(0, OxmlElement("w:trackRevisions"))


def edit_docx(path: Path, operations: list[dict], *, brand: Brand | None = None, track_changes: bool = False,
              author: str = "Lumen") -> tuple[bytes, list[str]]:
    """Modifica un documento Word esistente conservando stili, intestazioni e impaginazione.
    Con track_changes le modifiche diventano revisioni di Word da accettare o rifiutare."""
    import docx
    if not isinstance(operations, list) or not operations:
        raise OfficeError("Indica almeno una modifica in operations, ad esempio "
                          "[{\"op\": \"replace\", \"find\": \"testo attuale\", \"replace\": \"testo nuovo\"}].")
    if len(operations) > MAX_DOCX_OPS:
        raise OfficeError(f"Al massimo {MAX_DOCX_OPS} modifiche per volta.")
    try:
        doc = docx.Document(str(path))
    except Exception as e:  # noqa: BLE001
        raise OfficeError(f"Non riesco ad aprire {path.name}: {e}") from e
    accent = (brand.accent if brand and brand.accent else "") or "1F3A5F"
    log: list[str] = []
    rev = _Revisions(doc, author) if track_changes else None
    splice = rev.replace if rev else _splice_runs

    def write(cursor, content: str) -> int:
        inserter = _DocxInserter(doc, cursor, accent)
        added = inserter.write(content)
        if rev:
            for element in inserter.elements:
                rev.mark_inserted(element)
        return added

    for n, op in enumerate(operations, start=1):
        if not isinstance(op, dict):
            raise OfficeError(f"La modifica {n} deve essere un oggetto.")
        # i modelli a volte omettono op in una sostituzione: si ricava da find
        kind = str(op.get("op") or ("replace" if "find" in op else "")).strip().lower()
        try:
            if kind == "replace":
                find = str(op.get("find") or "")
                if not find:
                    raise OfficeError("replace richiede find.")
                value = str(op.get("replace") if op.get("replace") is not None else "")
                flags = 0 if op.get("match_case") else re.I
                pattern = re.compile(re.escape(find), flags)
                limit = None if op.get("all", True) else 1
                count = 0
                for para in _all_paragraphs(doc):
                    runs = _visible_runs(para)
                    if not runs:
                        continue
                    text = "".join(r.text or "" for r in runs)
                    matches = list(pattern.finditer(text))
                    if limit is not None:
                        matches = matches[:max(0, limit - count)]
                    for m in reversed(matches):
                        splice(runs, m.start(), m.end(), value)
                    count += len(matches)
                    if limit is not None and count >= limit:
                        break
                if not count:
                    raise OfficeError(f"Il testo «{find}» non compare nel documento.")
                log.append(f"sostituite {count} occorrenze di «{find}»")
            elif kind in ("insert", "append"):
                content = str(op.get("content") or "")
                if not content.strip():
                    raise OfficeError(f"{kind} richiede content in Markdown.")
                cursor = None
                where = "in fondo"
                if kind == "insert":
                    anchor = _find_paragraph(doc, op.get("after") or op.get("section"), heading=bool(op.get("section")))
                    if op.get("section") or op.get("position") == "end_of_section":
                        cursor = _section_end(doc, anchor)
                        where = f"alla fine della sezione «{anchor.text.strip()[:60]}»"
                    else:
                        cursor = anchor._p
                        where = f"dopo «{anchor.text.strip()[:60]}»"
                added = write(cursor, content)
                log.append(f"inseriti {added} blocchi {where}")
            elif kind == "comment":
                anchor = re.sub(r"\s+", " ", str(op.get("on") or op.get("find") or op.get("contains") or "")).strip()
                note = str(op.get("text") or op.get("comment") or "").strip()
                if not anchor or not note:
                    raise OfficeError("comment richiede on (testo del documento a cui riferirlo) e text (il commento).")
                pattern = re.compile(re.escape(anchor).replace(r"\ ", r"\s+"), 0 if op.get("match_case") else re.I)
                for para in _all_paragraphs(doc):
                    runs = _visible_runs(para)
                    m = pattern.search("".join(r.text or "" for r in runs)) if runs else None
                    if m:
                        doc.add_comment(_isolate_runs(runs, m.start(), m.end()), text=note, author=author,
                                        initials="".join(w[0] for w in author.split()[:3]).upper())
                        break
                else:
                    raise OfficeError(f"Non trovo «{anchor}» nel documento (il testo deve stare in un solo paragrafo).")
                log.append(f"commento su «{anchor[:50]}»")
            elif kind == "replace_section":
                heading = _find_paragraph(doc, op.get("section") or op.get("heading"), heading=True)
                if _heading_level(heading) is None:
                    raise OfficeError(f"«{heading.text.strip()[:60]}» non è un titolo di sezione.")
                end = _section_end(doc, heading)
                removed = 0
                element = heading._p.getnext() if end is not heading._p else None
                while element is not None:
                    following = element.getnext()
                    stop = element is end
                    if rev:
                        rev.mark_deleted(element)
                    else:
                        element.getparent().remove(element)
                    removed += 1
                    if stop:
                        break
                    element = following
                added = write(heading._p, str(op.get("content") or ""))
                log.append(f"sezione «{heading.text.strip()[:60]}» riscritta ({removed} blocchi sostituiti da {added})")
            elif kind == "delete":
                needle = re.sub(r"\s+", " ", str(op.get("contains") or "")).strip().lower()
                if not needle:
                    raise OfficeError("delete richiede contains.")
                victims = [p for p in doc.paragraphs if needle in re.sub(r"\s+", " ", paragraph_text(p)).strip().lower()]
                if not victims:
                    raise OfficeError(f"Nessun paragrafo contiene «{op.get('contains')}».")
                for p in victims:
                    if rev:
                        rev.mark_deleted(p._p)
                    else:
                        p._p.getparent().remove(p._p)
                log.append(f"eliminati {len(victims)} paragrafi")
            else:
                raise OfficeError("op deve essere replace, insert, append, replace_section, delete o comment.")
        except OfficeError as e:
            raise OfficeError(f"Modifica {n} ({kind or '?'}): {e}") from e
    if rev:
        rev.enable_tracking()
        log.append("modifiche registrate come revisioni di Word, da accettare o rifiutare")
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue(), log


def docx_outline(path: Path) -> str:
    """Struttura del documento (titoli e numero di paragrafi per sezione), utile prima di modificarlo."""
    import docx
    doc = docx.Document(str(path))
    lines, count = [], 0
    for p in doc.paragraphs:
        level = _heading_level(p)
        if level is not None and p.text.strip():
            if lines:
                lines[-1] += f" ({count} paragrafi)"
            lines.append("  " * max(level - 1, 0) + "#" * max(level, 1) + " " + p.text.strip())
            count = 0
        elif p.text.strip():
            count += 1
    if lines:
        lines[-1] += f" ({count} paragrafi)"
    return "\n".join(lines) or "Il documento non ha titoli di sezione."


# ---------------------------------------------------------------- confronto tra versioni
TOKEN = re.compile(r"\s+|\d+(?:[.,]\d+)*|\w+|[^\w\s]", re.UNICODE)
MAX_COMPARE_PARAGRAPHS = 5000


def docx_paragraphs(path: Path) -> list[str]:
    """Paragrafi e righe di tabella del documento nell'ordine in cui compaiono."""
    import docx
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    doc = docx.Document(str(path))
    out = []
    for element in doc.element.body.iterchildren():
        if element.tag == qn("w:p"):
            text = paragraph_text(element).strip()
            if text:
                out.append(text)
        elif element.tag == qn("w:tbl"):
            for row in Table(element, doc._body).rows:
                cells = []
                for cell in row.cells:
                    value = " ".join(" ".join(paragraph_text(p) for p in cell.paragraphs).split())
                    if not cells or cells[-1] != value:
                        cells.append(value)
                if any(cells):
                    out.append(" | ".join(cells))
    return out


def compare_paragraphs(old: list[str], new: list[str]) -> list[dict]:
    """Differenze a livello di paragrafo e, per i paragrafi modificati, di parola."""
    from difflib import SequenceMatcher
    if len(old) > MAX_COMPARE_PARAGRAPHS or len(new) > MAX_COMPARE_PARAGRAPHS:
        raise OfficeError(f"Documenti troppo lunghi da confrontare (oltre {MAX_COMPARE_PARAGRAPHS} paragrafi).")
    out: list[dict] = []
    matcher = SequenceMatcher(None, old, new, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            out.extend({"kind": "same", "text": t} for t in old[i1:i2])
            continue
        olds, news = old[i1:i2], new[j1:j2]
        paired = min(len(olds), len(news)) if tag == "replace" else 0
        for k in range(paired):
            a, b = TOKEN.findall(olds[k]), TOKEN.findall(news[k])
            words = SequenceMatcher(None, a, b, autojunk=False)
            if words.ratio() < 0.35:
                out.append({"kind": "deleted", "text": olds[k]})
                out.append({"kind": "added", "text": news[k]})
                continue
            parts = []
            for wt, a1, a2, b1, b2 in words.get_opcodes():
                if wt == "equal":
                    parts.append(("same", "".join(a[a1:a2])))
                else:
                    if a2 > a1:
                        parts.append(("del", "".join(a[a1:a2])))
                    if b2 > b1:
                        parts.append(("ins", "".join(b[b1:b2])))
            out.append({"kind": "changed", "parts": _group_parts(parts), "old": olds[k], "new": news[k]})
        out.extend({"kind": "deleted", "text": t} for t in olds[paired:])
        out.extend({"kind": "added", "text": t} for t in news[paired:])
    return out


def _group_parts(parts: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Unisce modifiche separate solo da spazi: «tolto tutto, poi aggiunto tutto», come una revisione di Word."""
    out: list[tuple[str, str]] = []
    dels, inss, pending = [], [], ""
    for kind, text in parts:
        if kind == "same" and not text.strip() and (dels or inss):
            pending += text
            continue
        if kind == "same":
            if dels or inss:
                if dels:
                    out.append(("del", "".join(dels)))
                if inss:
                    out.append(("ins", "".join(inss)))
                dels, inss = [], []
            out.append(("same", pending + text))
            pending = ""
            continue
        if pending:
            dels.append(pending)
            inss.append(pending)
            pending = ""
        (dels if kind == "del" else inss).append(text)
    if dels:
        out.append(("del", "".join(dels)))
    if inss:
        out.append(("ins", "".join(inss)))
    if pending:
        out.append(("same", pending))
    return out


def compare_stats(diff: list[dict]) -> dict[str, int]:
    return {k: sum(1 for d in diff if d["kind"] == k) for k in ("changed", "added", "deleted", "same")}


def build_redline(diff: list[dict], *, old_name: str, new_name: str, only_changes: bool = False,
                  brand: Brand | None = None) -> bytes:
    """Documento Word con le revisioni evidenziate: aggiunte sottolineate in blu, eliminazioni barrate in rosso."""
    import docx
    from docx.shared import Pt, RGBColor
    add_color, del_color = RGBColor(0x1F, 0x5F, 0xBF), RGBColor(0xC0, 0x00, 0x00)
    stats = compare_stats(diff)
    content = (f"# Confronto tra versioni\n\n**Originale:** {old_name}  \n**Revisionata:** {new_name}\n\n"
               f"- Paragrafi modificati: {stats['changed']}\n- Paragrafi aggiunti: {stats['added']}\n"
               f"- Paragrafi eliminati: {stats['deleted']}\n\n---")
    data = build_docx(content, brand=brand)
    doc = docx.Document(io.BytesIO(data))
    legend = doc.add_paragraph()
    legend.add_run("Legenda: ").bold = True
    r = legend.add_run("testo aggiunto")
    r.font.color.rgb, r.underline = add_color, True
    legend.add_run(" · ")
    r = legend.add_run("testo eliminato")
    r.font.color.rgb, r.font.strike = del_color, True
    skipped = 0
    for item in diff:
        if item["kind"] == "same":
            if only_changes:
                skipped += 1
                continue
            p = doc.add_paragraph()
            run = p.add_run(item["text"])
            run.font.color.rgb = RGBColor(0x55, 0x5E, 0x6B)
            continue
        if skipped:
            marker = doc.add_paragraph()
            run = marker.add_run(f"[… {skipped} paragrafi invariati …]")
            run.italic, run.font.size = True, Pt(9)
            skipped = 0
        p = doc.add_paragraph()
        if item["kind"] == "added":
            run = p.add_run(item["text"])
            run.font.color.rgb, run.underline = add_color, True
        elif item["kind"] == "deleted":
            run = p.add_run(item["text"])
            run.font.color.rgb, run.font.strike = del_color, True
        else:
            for kind, text in item["parts"]:
                run = p.add_run(text)
                if kind == "ins":
                    run.font.color.rgb, run.underline = add_color, True
                elif kind == "del":
                    run.font.color.rgb, run.font.strike = del_color, True
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def diff_summary(diff: list[dict], limit: int = 40) -> str:
    """Elenco testuale delle modifiche, per la risposta del modello."""
    lines = []
    for item in diff:
        if item["kind"] == "same":
            continue
        if len(lines) >= limit:
            lines.append(f"… e altre {sum(1 for d in diff if d['kind'] != 'same') - limit} modifiche.")
            break
        if item["kind"] == "added":
            lines.append(f"+ Aggiunto: {item['text'][:300]}")
        elif item["kind"] == "deleted":
            lines.append(f"- Eliminato: {item['text'][:300]}")
        else:
            removed = " ".join(t.strip() for k, t in item["parts"] if k == "del" and t.strip())
            added = " ".join(t.strip() for k, t in item["parts"] if k == "ins" and t.strip())
            lines.append(f"~ Modificato: «{item['new'][:200]}»" + (f" (tolto: {removed[:120]})" if removed else "")
                         + (f" (aggiunto: {added[:120]})" if added else ""))
    return "\n".join(lines) or "Nessuna differenza nel testo."

# ---------------------------------------------------------------- modifica di presentazioni esistenti
MAX_PPTX_OPS = 100
TITLE_TYPES = {1, 3}  # TITLE, CENTER_TITLE
BODY_TYPES = {2, 7}   # BODY, OBJECT


def _placeholder_type(shape) -> int | None:
    try:
        return int(shape.placeholder_format.type) if shape.is_placeholder else None
    except (AttributeError, ValueError):
        return None


def _slide_at(prs, number: Any):
    try:
        index = int(number)
    except (TypeError, ValueError):
        raise OfficeError("Indica il numero della diapositiva (da 1).") from None
    if not 1 <= index <= len(prs.slides):
        raise OfficeError(f"La presentazione ha {len(prs.slides)} diapositive: la {index} non esiste.")
    return prs.slides[index - 1]


def _content_layout(prs):
    """Layout del modello con titolo e corpo, preferendo quello già usato nella presentazione."""
    from collections import Counter

    def fits(layout) -> bool:
        kinds = {_placeholder_type(s) for s in layout.placeholders}
        return bool(kinds & TITLE_TYPES) and bool(kinds & BODY_TYPES)

    layouts = {id(slide.slide_layout._element): slide.slide_layout for slide in prs.slides if fits(slide.slide_layout)}
    used = Counter(id(slide.slide_layout._element) for slide in prs.slides if fits(slide.slide_layout))
    if used:
        return layouts[used.most_common(1)[0][0]]
    for layout in prs.slide_layouts:
        if fits(layout):
            return layout
    return prs.slide_layouts[min(1, len(prs.slide_layouts) - 1)]


def _text_boxes(slide) -> list:
    return [s for s in slide.shapes if getattr(s, "has_text_frame", False) and s.has_text_frame
            and s.text_frame.text.strip() and not SLIDE_COUNTER.match(s.text_frame.text)]


def _title_shape(slide):
    placeholder = next((s for s in slide.placeholders if _placeholder_type(s) in TITLE_TYPES), None)
    if placeholder is not None or slide.placeholders:
        return placeholder
    # Diapositive senza segnaposto (per esempio create da Lumen): il titolo è il primo testo in alto.
    boxes = _text_boxes(slide)
    return min(boxes, key=lambda s: ((s.top or 0), (s.left or 0)), default=None)


def _body_shape(slide):
    body = next((s for s in slide.placeholders if _placeholder_type(s) in BODY_TYPES and s.has_text_frame), None)
    if body is not None:
        return body
    title = _title_shape(slide)
    frames = [s for s in _text_boxes(slide) if s is not title]
    return max(frames, key=lambda s: (s.width or 0) * (s.height or 0), default=None)


def _fill_bullets(shape, items) -> None:
    frame = shape.text_frame
    entries = _bullet_items(items)
    if not entries:
        frame.text = ""
        return
    paragraphs = list(frame.paragraphs)
    first_runs = paragraphs[0].runs
    if len(first_runs) >= 2 and first_runs[0].text.strip() in ("•", "–"):
        # Elenco disegnato da Lumen: un run per il simbolo e uno per il testo, da copiare per livello.
        import copy
        templates = {}
        for p in paragraphs:
            if len(p.runs) >= 2 and p.runs[0].text.strip() in ("•", "–"):
                templates.setdefault(p.level, p._p)
        container = paragraphs[0]._p.getparent()
        for p in paragraphs:
            container.remove(p._p)
        from pptx.text.text import _Paragraph
        for level, text in entries:
            template = next((templates[k] for k in (level, 1 if level else 0) if k in templates), next(iter(templates.values())))
            element = copy.deepcopy(template)
            container.append(element)
            para = _Paragraph(element, frame)
            para.level = level
            runs = para.runs
            for extra in runs[2:]:
                extra._r.getparent().remove(extra._r)
            runs[0].text = ("    " * level) + ("•" if level == 0 else "–") + "  "
            runs[1].text = _plain(text)
        return
    # Tiene la formattazione del primo paragrafo esistente (carattere, colore, punto elenco del modello).
    for extra in list(frame.paragraphs)[1:]:
        extra._p.getparent().remove(extra._p)
    first = frame.paragraphs[0]
    for run in list(first.runs)[1:]:
        run._r.getparent().remove(run._r)
    for i, (level, text) in enumerate(entries):
        para = first if i == 0 else frame.add_paragraph()
        para.level = level
        if para.runs:
            para.runs[0].text = _plain(text)
        else:
            para.add_run().text = _plain(text)


def _set_title(slide, text: str) -> None:
    shape = _title_shape(slide)
    if shape is None:
        raise OfficeError("La diapositiva non ha un segnaposto per il titolo.")
    frame = shape.text_frame
    runs = [r for p in frame.paragraphs for r in p.runs]
    if runs:
        runs[0].text = _plain(text)
        for r in runs[1:]:
            r.text = ""
    else:
        frame.text = _plain(text)


def _move_slide(prs, old: int, new: int) -> None:
    ids = prs.slides._sldIdLst
    items = list(ids)
    element = items[old]
    ids.remove(element)
    ids.insert(new, element)


def _adopt_chart(chart_part, prs):
    """Rinomina il grafico (e il suo foglio incorporato) per non scontrarsi con quelli già presenti."""
    package = prs.part.package
    chart_part.partname = package.next_partname("/ppt/charts/chart%d.xml")
    for rel in chart_part.rels.values():
        target = getattr(rel, "_target", None)
        if target is not None and not rel.is_external and str(target.partname).startswith("/ppt/embeddings/"):
            ext = str(target.partname).rsplit(".", 1)[-1]
            target.partname = package.next_partname("/ppt/embeddings/Microsoft_Excel_Sheet%d." + ext)
    return chart_part


def _copy_slide(source, prs):
    """Copia una diapositiva (sfondo, forme, immagini e note) in fondo a un'altra presentazione."""
    import copy
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    from pptx.oxml.ns import qn
    layout = prs.slide_layouts[6] if len(prs.slide_layouts) > 6 else prs.slide_layouts[-1]
    slide = prs.slides.add_slide(layout)
    for shape in list(slide.placeholders):
        shape._element.getparent().remove(shape._element)
    src_csld, dst_csld = source._element.cSld, slide._element.cSld
    bg = src_csld.find(qn("p:bg"))
    if bg is not None:
        old = dst_csld.find(qn("p:bg"))
        if old is not None:
            dst_csld.remove(old)
        dst_csld.insert(0, copy.deepcopy(bg))
    tree = slide.shapes._spTree
    for element in source.shapes._spTree.iterchildren():
        if element.tag in (qn("p:nvGrpSpPr"), qn("p:grpSpPr")):
            continue
        clone = copy.deepcopy(element)
        for blip in clone.iter(qn("a:blip")):
            rid = blip.get(qn("r:embed"))
            if rid:
                blip.set(qn("r:embed"), slide.part.relate_to(source.part.related_part(rid), RT.IMAGE))
        for ref in clone.iter(qn("c:chart")):
            rid = ref.get(qn("r:id"))
            if rid:
                ref.set(qn("r:id"), slide.part.relate_to(_adopt_chart(source.part.related_part(rid), prs), RT.CHART))
        tree.append(clone)
    if source.has_notes_slide and source.notes_slide.notes_text_frame.text.strip():
        slide.notes_slide.notes_text_frame.text = source.notes_slide.notes_text_frame.text
    return slide


SLIDE_COUNTER = re.compile(r"^\s*\d+\s*/\s*\d+\s*$")


def _renumber(prs) -> None:
    total = len(prs.slides)
    for number, slide in enumerate(prs.slides, start=1):
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False) and shape.has_text_frame and SLIDE_COUNTER.match(shape.text_frame.text):
                runs = [r for p in shape.text_frame.paragraphs for r in p.runs]
                if runs:
                    runs[0].text = f"{number} / {total}"
                    for r in runs[1:]:
                        r.text = ""


def edit_pptx(path: Path, operations: list[dict], *, brand: Brand | None = None,
              resolve_image: ImageResolver | None = None) -> tuple[bytes, list[str]]:
    """Modifica una presentazione esistente usando i layout e lo stile del suo modello."""
    from pptx import Presentation
    if not isinstance(operations, list) or not operations:
        raise OfficeError("Indica almeno una modifica in operations.")
    if len(operations) > MAX_PPTX_OPS:
        raise OfficeError(f"Al massimo {MAX_PPTX_OPS} modifiche per volta.")
    try:
        prs = Presentation(str(path))
    except Exception as e:  # noqa: BLE001
        raise OfficeError(f"Non riesco ad aprire {path.name}: {e}") from e
    keywords = str(prs.core_properties.keywords or "")
    lumen_theme = keywords[6:] if keywords.startswith("lumen:") and keywords[6:] in THEMES else None
    log: list[str] = []
    for n, op in enumerate(operations, start=1):
        if not isinstance(op, dict):
            raise OfficeError(f"La modifica {n} deve essere un oggetto.")
        # i modelli a volte omettono op in una sostituzione: si ricava da find
        kind = str(op.get("op") or ("replace" if "find" in op else "")).strip().lower()
        try:
            if kind == "replace":
                find = str(op.get("find") or "")
                if not find:
                    raise OfficeError("replace richiede find.")
                value = str(op.get("replace") if op.get("replace") is not None else "")
                pattern = re.compile(re.escape(find), 0 if op.get("match_case") else re.I)
                slides = [_slide_at(prs, op["slide"])] if op.get("slide") else list(prs.slides)
                count = 0
                for slide in slides:
                    frames = list(_pptx_frames(slide.shapes))
                    if slide.has_notes_slide:
                        frames.append(slide.notes_slide.notes_text_frame)
                    for frame in frames:
                        for para in frame.paragraphs:
                            runs = list(para.runs)
                            if not runs:
                                continue
                            matches = list(pattern.finditer("".join(r.text or "" for r in runs)))
                            for m in reversed(matches):
                                _splice_runs(runs, m.start(), m.end(), value)
                            count += len(matches)
                if not count:
                    raise OfficeError(f"Il testo «{find}» non compare nella presentazione.")
                log.append(f"sostituite {count} occorrenze di «{find}»")
            elif kind == "add_slide" and lumen_theme is not None:
                spec = {k: v for k, v in op.items() if k not in ("op", "position")}
                spec.setdefault("layout", "content")
                built = Presentation(io.BytesIO(build_pptx([spec, {"title": "x"}], theme=lumen_theme,
                                                           resolve_image=resolve_image, brand=brand)))
                _copy_slide(built.slides[0], prs)
                position = len(prs.slides)
                if op.get("position"):
                    position = max(1, min(int(op["position"]), len(prs.slides)))
                    _move_slide(prs, len(prs.slides) - 1, position - 1)
                log.append(f"aggiunta la diapositiva {position}" + (f" «{_plain(str(op.get('title') or ''))[:50]}»" if op.get("title") else ""))
            elif kind == "add_slide":
                slide = prs.slides.add_slide(_content_layout(prs))
                if op.get("title") is not None and _title_shape(slide) is not None:
                    _set_title(slide, str(op["title"]))
                body = _body_shape(slide)
                if op.get("bullets") is not None:
                    if body is None:
                        raise OfficeError("Il layout scelto non ha uno spazio per il testo.")
                    _fill_bullets(body, op["bullets"])
                for shape in list(slide.placeholders):
                    if shape.has_text_frame and not shape.text_frame.text.strip() and shape is not body \
                            and shape is not _title_shape(slide):
                        shape._element.getparent().remove(shape._element)
                if op.get("notes"):
                    slide.notes_slide.notes_text_frame.text = str(op["notes"])
                position = len(prs.slides)
                if op.get("position"):
                    position = max(1, min(int(op["position"]), len(prs.slides)))
                    _move_slide(prs, len(prs.slides) - 1, position - 1)
                log.append(f"aggiunta la diapositiva {position}" + (f" «{_plain(str(op['title']))[:50]}»" if op.get("title") else ""))
            elif kind == "set_text":
                slide = _slide_at(prs, op.get("slide"))
                if op.get("title") is not None:
                    _set_title(slide, str(op["title"]))
                if op.get("bullets") is not None:
                    body = _body_shape(slide)
                    if body is None:
                        raise OfficeError("La diapositiva non ha un riquadro di testo per i punti.")
                    _fill_bullets(body, op["bullets"])
                log.append(f"aggiornato il testo della diapositiva {op.get('slide')}")
            elif kind == "notes":
                slide = _slide_at(prs, op.get("slide"))
                slide.notes_slide.notes_text_frame.text = str(op.get("notes") or "")
                log.append(f"note della diapositiva {op.get('slide')} aggiornate")
            elif kind == "delete_slide":
                _slide_at(prs, op.get("slide"))
                index = int(op["slide"]) - 1
                element = list(prs.slides._sldIdLst)[index]
                prs.part.drop_rel(element.rId)
                prs.slides._sldIdLst.remove(element)
                log.append(f"eliminata la diapositiva {index + 1}")
            elif kind == "move_slide":
                _slide_at(prs, op.get("slide"))
                target = int(op.get("to") or 0)
                if not 1 <= target <= len(prs.slides):
                    raise OfficeError(f"to deve essere tra 1 e {len(prs.slides)}.")
                _move_slide(prs, int(op["slide"]) - 1, target - 1)
                log.append(f"diapositiva {op['slide']} spostata in posizione {target}")
            else:
                raise OfficeError("op deve essere replace, add_slide, set_text, notes, delete_slide o move_slide.")
        except OfficeError as e:
            raise OfficeError(f"Modifica {n} ({kind or '?'}): {e}") from e
    _renumber(prs)
    buffer = io.BytesIO()
    prs.save(buffer)
    return buffer.getvalue(), log