"""Confronto tra due fogli Excel o CSV: righe aggiunte, eliminate e celle cambiate, in un Excel con le differenze evidenziate."""
from __future__ import annotations

import io
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

from . import office

NUMBER = re.compile(r"-?(\d{1,3}(\.\d{3})+(,\d+)?|\d+(,\d+)?|\d+\.\d+)")
MAX_ROWS = 50_000
MAX_LISTED = 2_000


def _norm(value: Any) -> Any:
    """Valori confrontabili: spazi tolti, numeri interi uguali a float, date senza orario a mezzanotte."""
    if value is None:
        return ""
    if isinstance(value, str):
        text = " ".join(value.split())
        if NUMBER.fullmatch(text):
            number = float(text.replace(".", "").replace(",", ".")) if "," in text else float(text)
            return round(number, 9)
        return text
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return round(float(value), 9)
    if isinstance(value, datetime) and value.time() == datetime.min.time():
        return value.date()
    return value


def _key_text(value: Any) -> str:
    value = _norm(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def pick_key(old: list[dict], new: list[dict], columns: list[str]) -> str | None:
    """Prima colonna (preferendo nomi come Codice, ID, Numero) con valori presenti e unici in entrambi i file."""
    preferred = ("codice", "id", "cod", "numero", "matricola", "sku", "partita iva", "p.iva", "email", "n.", "nr")

    def good(column: str) -> bool:
        for rows in (old, new):
            values = [_key_text(r.get(column)) for r in rows]
            if not values or any(v == "" for v in values) or len(set(values)) != len(values):
                return False
        return True

    ordered = sorted(columns, key=lambda c: (0 if str(c).strip().lower() in preferred or
                                             any(str(c).strip().lower().startswith(p + " ") for p in preferred) else 1,
                                             columns.index(c)))
    return next((c for c in ordered if good(c)), None)


def compare(old: list[dict], new: list[dict], key: str | None = None, ignore: list[str] | None = None) -> dict:
    if len(old) > MAX_ROWS or len(new) > MAX_ROWS:
        raise office.OfficeError(f"Troppe righe da confrontare (al massimo {MAX_ROWS}).")
    old_cols = list(dict.fromkeys(c for r in old for c in r))
    new_cols = list(dict.fromkeys(c for r in new for c in r))
    skip = {str(c).strip().lower() for c in ignore or []}
    common = [c for c in new_cols if c in old_cols and str(c).strip().lower() not in skip]
    if key:
        match = next((c for c in common if str(c).strip().lower() == str(key).strip().lower()), None)
        if not match:
            raise office.OfficeError(f"La colonna «{key}» non c'è in entrambi i file. Colonne comuni: {', '.join(map(str, common))}.")
        key = match
        for label, rows in (("primo", old), ("secondo", new)):
            values = [_key_text(r.get(key)) for r in rows]
            duplicates = sorted({v for v in values if values.count(v) > 1})[:5]
            if duplicates:
                raise office.OfficeError(f"Nel {label} file la colonna «{key}» ha valori ripetuti ({', '.join(duplicates)}): "
                                         "scegli una colonna con valori unici o confronta per posizione.")
    else:
        key = pick_key(old, new, common)
    if key:
        old_index = {_key_text(r.get(key)): r for r in old}
        new_index = {_key_text(r.get(key)): r for r in new}
        pairs = [(k, old_index[k], new_index[k]) for k in new_index if k in old_index]
        added = [(k, new_index[k]) for k in new_index if k not in old_index]
        removed = [(k, old_index[k]) for k in old_index if k not in new_index]
    else:
        pairs = [(str(i + 1), o, n) for i, (o, n) in enumerate(zip(old, new))]
        added = [(str(i + 1), r) for i, r in enumerate(new[len(old):], start=len(old))]
        removed = [(str(i + 1), r) for i, r in enumerate(old[len(new):], start=len(new))]
    changes = []
    for k, o, n in pairs:
        for column in common:
            if column == key:
                continue
            if _norm(o.get(column)) != _norm(n.get(column)):
                changes.append({"key": k, "column": column, "old": o.get(column), "new": n.get(column),
                                "delta": _delta(o.get(column), n.get(column))})
    return {"key": key, "columns": new_cols, "old_count": len(old), "new_count": len(new),
            "added": added, "removed": removed, "changes": changes,
            "changed_rows": len({c["key"] for c in changes}),
            "new_columns": [c for c in new_cols if c not in old_cols],
            "removed_columns": [c for c in old_cols if c not in new_cols]}


def _delta(old: Any, new: Any) -> float | None:
    a, b = _norm(old), _norm(new)
    if isinstance(a, float) and isinstance(b, float):
        return round(b - a, 6)
    return None


def _fmt(value: Any) -> str:
    if value is None or value == "":
        return "(vuoto)"
    if isinstance(value, datetime):
        return value.strftime("%d/%m/%Y %H:%M") if value.time() != datetime.min.time() else value.strftime("%d/%m/%Y")
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    if isinstance(value, float):
        text = f"{value:,.2f}" if not value.is_integer() else f"{int(value):,}"
        return text.replace(",", " ").replace(".", ",").replace(" ", ".")
    if isinstance(value, int) and not isinstance(value, bool):
        return f"{value:,}".replace(",", ".")
    return str(value)


def summary_text(result: dict, old_name: str, new_name: str, limit: int = 25) -> str:
    key = result["key"]
    lines = [f"Confronto tra {old_name} ({result['old_count']} righe) e {new_name} ({result['new_count']} righe)"
             + (f", righe abbinate per «{key}»" if key else ", righe abbinate per posizione") + ":",
             f"- {len(result['added'])} righe aggiunte, {len(result['removed'])} eliminate, "
             f"{result['changed_rows']} modificate ({len(result['changes'])} celle)."]
    if result["new_columns"]:
        lines.append("- Colonne nuove: " + ", ".join(map(str, result["new_columns"])))
    if result["removed_columns"]:
        lines.append("- Colonne tolte: " + ", ".join(map(str, result["removed_columns"])))
    label = key or "riga"
    for change in result["changes"][:limit]:
        delta = change["delta"]
        extra = f" ({'+' if delta > 0 else ''}{_fmt(delta)})" if delta else ""
        lines.append(f"- {label} {change['key']}, {change['column']}: {_fmt(change['old'])} → {_fmt(change['new'])}{extra}")
    for k, _ in result["added"][:max(0, limit // 2)]:
        lines.append(f"- aggiunta: {label} {k}")
    for k, _ in result["removed"][:max(0, limit // 2)]:
        lines.append(f"- eliminata: {label} {k}")
    hidden = len(result["changes"]) - limit
    if hidden > 0:
        lines.append(f"- … altre {hidden} celle cambiate nel file di confronto.")
    return "\n".join(lines)


def build_report(result: dict, new_rows: list[dict], old_name: str, new_name: str,
                 brand: office.Brand | None = None) -> bytes:
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    accent = ((brand.accent if brand and brand.accent else "") or "1F4E79").lstrip("#").upper()
    font_name = (brand.font if brand and brand.font else "") or "Calibri"
    head_font = Font(name=font_name, bold=True, color="FFFFFF")
    head_fill = PatternFill("solid", fgColor=accent)
    body = Font(name=font_name)
    changed = PatternFill("solid", fgColor="FFF2B3")
    added_fill = PatternFill("solid", fgColor="DDF3E1")
    removed_fill = PatternFill("solid", fgColor="F9DCDC")
    thin = Border(bottom=Side(style="thin", color="D0D7E2"))
    key = result["key"]
    wb = Workbook()

    def table(ws, header: list[str], rows: list[list[Any]], widths: list[int] | None = None, fill=None):
        ws.append(header)
        for cell in ws[1]:
            cell.font, cell.fill = head_font, head_fill
            cell.alignment = Alignment(vertical="center")
        for row in rows[:MAX_LISTED * 10]:
            ws.append(row)
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                cell.font, cell.border = body, thin
                if fill is not None:
                    cell.fill = fill
        ws.freeze_panes = "A2"
        if ws.max_row > 1:
            ws.auto_filter.ref = ws.dimensions
        for i, column in enumerate(header, start=1):
            width = widths[i - 1] if widths else min(50, max(10, len(str(column)) + 2,
                                                          *(len(_fmt(r[i - 1])) + 2 for r in rows[:200] if i - 1 < len(r))))
            ws.column_dimensions[get_column_letter(i)].width = width

    ws = wb.active
    ws.title = "Riepilogo"
    ws["A1"] = "Confronto tra fogli"
    ws["A1"].font = Font(name=font_name, bold=True, size=16, color=accent)
    info = [("Originale", f"{old_name} ({result['old_count']} righe)"), ("Nuova versione", f"{new_name} ({result['new_count']} righe)"),
            ("Righe abbinate per", key or "posizione"), ("Righe aggiunte", len(result["added"])),
            ("Righe eliminate", len(result["removed"])), ("Righe modificate", result["changed_rows"]),
            ("Celle cambiate", len(result["changes"]))]
    if result["new_columns"]:
        info.append(("Colonne nuove", ", ".join(map(str, result["new_columns"]))))
    if result["removed_columns"]:
        info.append(("Colonne tolte", ", ".join(map(str, result["removed_columns"]))))
    for r, (label, value) in enumerate(info, start=3):
        ws.cell(r, 1, label).font = Font(name=font_name, bold=True, color="5A6472")
        ws.cell(r, 2, value).font = body
    legend = r + 2
    for offset, (fill, text) in enumerate(((changed, "cella cambiata (il commento mostra il valore precedente)"),
                                           (added_fill, "riga aggiunta"), (removed_fill, "riga eliminata"))):
        ws.cell(legend + offset, 1).fill = fill
        ws.cell(legend + offset, 2, text).font = Font(name=font_name, color="5A6472")
    ws.column_dimensions["A"].width = 22
    ws.column_dimensions["B"].width = 60

    label = key or "Riga"
    rows = [[c["key"], c["column"], c["old"], c["new"], c["delta"]] for c in result["changes"][:MAX_LISTED * 10]]
    table(wb.create_sheet("Modifiche"), [str(label), "Colonna", "Prima", "Dopo", "Differenza"], rows)
    columns = result["columns"]
    if result["added"]:
        table(wb.create_sheet("Aggiunte"), [str(c) for c in columns], [[r.get(c) for c in columns] for _, r in result["added"]],
              fill=added_fill)
    if result["removed"]:
        old_columns = list(dict.fromkeys(c for _, r in result["removed"] for c in r))
        table(wb.create_sheet("Eliminate"), [str(c) for c in old_columns],
              [[r.get(c) for c in old_columns] for _, r in result["removed"]], fill=removed_fill)

    # nuova versione completa con le differenze evidenziate, come una revisione
    marked = wb.create_sheet("Nuova versione evidenziata")
    table(marked, [str(c) for c in columns], [[r.get(c) for c in columns] for r in new_rows])
    by_cell = {(c["key"], c["column"]): c for c in result["changes"]}
    added_keys = {k for k, _ in result["added"]}
    col_index = {c: i for i, c in enumerate(columns, start=1)}
    for offset, record in enumerate(new_rows, start=2):
        row_key = _key_text(record.get(key)) if key else str(offset - 1)
        if row_key in added_keys:
            for cell in marked[offset]:
                cell.fill = added_fill
            continue
        for column in columns:
            change = by_cell.get((row_key, column))
            if change:
                cell = marked.cell(offset, col_index[column])
                cell.fill = changed
                cell.comment = Comment(f"Prima: {_fmt(change['old'])}", "Lumen")
    for column in result["new_columns"]:
        marked.cell(1, col_index[column]).fill = PatternFill("solid", fgColor="2E7D32")
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def compare_files(old_path: Path, new_path: Path, *, key: str | None = None, sheet: Any = None,
                  old_sheet: Any = None, ignore: list[str] | None = None) -> tuple[dict, list[dict]]:
    old = office.read_table(old_path, old_sheet if old_sheet is not None else sheet)
    new = office.read_table(new_path, sheet)
    return compare(old, new, key=key, ignore=ignore), new
