"""Lavoro sui PDF da ufficio: unione, divisione, pagine, moduli, timbri e protezione (pypdf)."""
from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Callable

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, RectangleObject

MAX_PAGES = 5000
TRUE_WORDS = {"true", "1", "si", "sì", "x", "yes", "on", "vero", "spuntato"}


class PdfError(ValueError):
    pass


def open_pdf(path: Path, password: str | None = None) -> PdfReader:
    try:
        reader = PdfReader(str(path))
    except Exception as e:  # noqa: BLE001
        raise PdfError(f"{path.name} non è un PDF leggibile: {e}") from e
    if reader.is_encrypted:
        if not password or not reader.decrypt(password):
            raise PdfError(f"{path.name} è protetto da password: indica password.")
    return reader


def parse_pages(spec, total: int) -> list[int]:
    """«1-3, 5, 8-fine» → indici da 0, nell'ordine indicato. Numeri o liste di numeri sono accettati."""
    if spec is None or (isinstance(spec, str) and spec.strip().lower() in ("", "tutte", "all")):
        return list(range(total))
    if isinstance(spec, int):
        spec = str(spec)
    if isinstance(spec, list):
        spec = ",".join(str(item) for item in spec)
    result: list[int] = []
    for part in re.split(r"[,;]", str(spec)):
        part = part.strip().lower()
        if not part:
            continue
        match = re.fullmatch(r"(\d+|fine|ultima|last)\s*(?:-|–|a)\s*(\d+|fine|ultima|last)?", part)
        if match:
            start = _page_number(match.group(1), total)
            end = _page_number(match.group(2) or "fine", total)
            step = 1 if end >= start else -1
            result.extend(range(start - 1, end - 1 + step, step))
        else:
            result.append(_page_number(part, total) - 1)
    if not result:
        raise PdfError("Indica le pagine, ad esempio «1-3, 5».")
    return result


def _page_number(token: str, total: int) -> int:
    if token in ("fine", "ultima", "last"):
        return total
    try:
        number = int(token)
    except ValueError:
        raise PdfError(f"«{token}» non è un numero di pagina.") from None
    if not 1 <= number <= total:
        raise PdfError(f"La pagina {number} non esiste: il PDF ha {total} pagine.")
    return number


# ---------------------------------------------------------------- moduli
def form_fields(path: Path, password: str | None = None) -> list[dict]:
    reader = open_pdf(path, password)
    fields = reader.get_fields() or {}
    result = []
    for name, field in fields.items():
        kind = str(field.get("/FT", ""))
        if not kind:
            continue
        item: dict = {"name": name, "type": {"/Tx": "testo", "/Btn": "casella", "/Ch": "scelta", "/Sig": "firma"}.get(kind, kind)}
        value = field.get("/V")
        if value not in (None, ""):
            item["value"] = str(value).lstrip("/")
        states = field.get("/_States_")
        if states:
            item["options"] = [str(state).lstrip("/") for state in states if str(state) != "/Off"]
        options = field.get("/Opt")
        if options:
            item["options"] = [str(opt[-1] if isinstance(opt, list) else opt) for opt in options]
        if field.get("/TU"):
            item["description"] = str(field["/TU"])
        result.append(item)
    return result


def _field_info(reader: PdfReader) -> tuple[set[str], dict[str, list[str]]]:
    """Nomi dei campi (completi e brevi) e stati «acceso» delle caselle."""
    names: set[str] = set()
    states: dict[str, list[str]] = {}
    for name, field in (reader.get_fields() or {}).items():
        names.update({name, name.rsplit(".", 1)[-1]})
        if str(field.get("/FT", "")) == "/Btn":
            on = [str(state) for state in field.get("/_States_", []) if str(state) != "/Off"]
            states[name] = states[name.rsplit(".", 1)[-1]] = on
    return names, states


def _fill(writer: PdfWriter, info: tuple[set[str], dict[str, list[str]]], values: dict, flatten: bool) -> list[str]:
    all_fields, reader_states = info
    if not all_fields:
        raise PdfError("Il PDF non contiene campi modulo compilabili.")
    missing = [name for name in values if name not in all_fields]
    if missing:
        raise PdfError("Campi non presenti nel modulo: " + ", ".join(missing) + ". Usa pdf_form_fields per vedere i nomi.")
    prepared: dict[str, str] = {}
    for name, value in values.items():
        if name in reader_states:
            on_states = reader_states[name]
            text = str(value).strip()
            if isinstance(value, bool) or text.lower() in TRUE_WORDS | {"false", "0", "no", "off", "falso", ""}:
                checked = value if isinstance(value, bool) else text.lower() in TRUE_WORDS
                prepared[name] = (on_states[0] if on_states else "/Yes") if checked else "/Off"
            else:
                choice = next((s for s in on_states if s.lstrip("/").lower() == text.lower()), None)
                if choice is None:
                    raise PdfError(f"Il campo «{name}» accetta: " + ", ".join(s.lstrip("/") for s in on_states) + ".")
                prepared[name] = choice
        else:
            prepared[name] = "" if value is None else str(value)
    writer.set_need_appearances_writer(True)
    writer.update_page_form_field_values(None, prepared, auto_regenerate=False, flatten=flatten)
    if flatten:
        for page in writer.pages:
            if "/Annots" in page:
                kept = ArrayObject(a for a in page["/Annots"] if a.get_object().get("/Subtype") != "/Widget")
                if kept:
                    page[NameObject("/Annots")] = kept
                else:
                    del page["/Annots"]
        if "/AcroForm" in writer._root_object:
            del writer._root_object["/AcroForm"]
    return [f"compilati {len(prepared)} campi" + (" e resi non modificabili" if flatten else "")]


# ---------------------------------------------------------------- testo sovrapposto
def _pdf_text(text: str) -> str:
    raw = text.encode("cp1252", "replace").decode("latin-1")
    return "(" + raw.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ")"


def _text_width(text: str, size: float) -> float:
    narrow = sum(1 for ch in text if ch in "il.,:;'|!() 1jtfI")
    wide = sum(1 for ch in text if ch in "MWmw@%")
    return size * (0.55 * (len(text) - narrow - wide) + 0.3 * narrow + 0.85 * wide)


def _color(value: str | None, default: tuple[float, float, float]) -> tuple[float, float, float]:
    if not value:
        return default
    text = str(value).lstrip("#")
    if re.fullmatch(r"[0-9a-fA-F]{6}", text):
        return tuple(int(text[i:i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore[return-value]
    names = {"rosso": (0.8, 0.1, 0.1), "grigio": (0.5, 0.5, 0.5), "nero": (0, 0, 0), "blu": (0.1, 0.3, 0.75),
             "verde": (0.1, 0.55, 0.2)}
    return names.get(text.lower(), default)


def _overlay_page(page, commands: str, opacity: float | None = None) -> None:
    """Aggiunge un flusso di disegno in cima alla pagina con Helvetica come carattere."""
    resources = page.get("/Resources")
    resources = resources.get_object() if resources is not None else DictionaryObject()
    fonts = resources.get("/Font")
    fonts = fonts.get_object() if fonts is not None else DictionaryObject()
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica"),
                             NameObject("/Encoding"): NameObject("/WinAnsiEncoding")})
    fonts[NameObject("/LumenF1")] = font
    resources[NameObject("/Font")] = fonts
    prefix = ""
    if opacity is not None:
        states = resources.get("/ExtGState")
        states = states.get_object() if states is not None else DictionaryObject()
        state_name = f"/LumenGS{round(opacity * 100)}"
        states[NameObject(state_name)] = DictionaryObject({NameObject("/Type"): NameObject("/ExtGState"),
                                                            NameObject("/ca"): _float(opacity),
                                                            NameObject("/CA"): _float(opacity)})
        resources[NameObject("/ExtGState")] = states
        prefix = f"{state_name} gs\n"
    page[NameObject("/Resources")] = resources
    stream = DecodedStreamObject()
    stream.set_data(("q\n" + prefix + commands + "\nQ\n").encode("latin-1"))
    original = page.get_contents()
    before = DecodedStreamObject()
    before.set_data(b"q\n")
    after = DecodedStreamObject()
    after.set_data(b"\nQ\n")
    parts = [before]
    if original is not None:
        parts.append(original)
    parts.extend([after, stream])
    data = b"".join(part.get_data() for part in parts)
    combined = DecodedStreamObject()
    combined.set_data(data)
    page.replace_contents(combined)


def _float(value: float):
    from pypdf.generic import FloatObject
    return FloatObject(round(float(value), 3))


def _box(page) -> tuple[float, float, float, float]:
    box: RectangleObject = page.cropbox
    return float(box.left), float(box.bottom), float(box.width), float(box.height)


def _text_at(text: str, size: float, x: float, y: float, rgb, angle: float = 0) -> str:
    r, g, b = rgb
    if angle:
        import math
        c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
        matrix = f"{c:.4f} {s:.4f} {-s:.4f} {c:.4f} {x:.2f} {y:.2f} Tm"
    else:
        matrix = f"1 0 0 1 {x:.2f} {y:.2f} Tm"
    return f"BT {r:.3f} {g:.3f} {b:.3f} rg /LumenF1 {size:.1f} Tf {matrix} {_pdf_text(text)} Tj ET"


POSITIONS = {"in basso al centro", "in basso a destra", "in basso a sinistra", "in alto al centro", "in alto a destra",
             "in alto a sinistra"}


def _anchor(position: str, page, text: str, size: float, margin: float = 28) -> tuple[float, float]:
    left, bottom, width, height = _box(page)
    position = (position or "in basso al centro").lower()
    text_w = _text_width(text, size)
    if "destra" in position or "right" in position:
        x = left + width - margin - text_w
    elif "sinistra" in position or "left" in position:
        x = left + margin
    else:
        x = left + (width - text_w) / 2
    y = bottom + height - margin - size if ("alto" in position or "top" in position) else bottom + margin * 0.75
    return x, y


def _rotation_safe(page) -> None:
    """Rende «diritta» una pagina ruotata, così i testi sovrapposti seguono la lettura."""
    if page.rotation % 360:
        page.transfer_rotation_to_content()


def add_page_numbers(pages: list, indices: list[int], fmt: str, position: str, size: float, start: int) -> None:
    total = len(pages)
    for number, index in enumerate(indices, start=start):
        page = pages[index]
        _rotation_safe(page)
        text = fmt.replace("{n}", str(number)).replace("{totale}", str(total)).replace("{total}", str(total))
        x, y = _anchor(position, page, text, size)
        _overlay_page(page, _text_at(text, size, x, y, (0.25, 0.25, 0.25)))


def add_stamp(pages: list, indices: list[int], text: str, position: str, size: float | None, color, opacity: float) -> None:
    for index in indices:
        page = pages[index]
        _rotation_safe(page)
        left, bottom, width, height = _box(page)
        if (position or "diagonale").lower() in ("diagonale", "centro", "center", "diagonal"):
            font = size or max(24.0, min(110.0, (width ** 2 + height ** 2) ** 0.5 * 0.75 / max(len(text), 1) / 0.6))
            import math
            angle = math.degrees(math.atan2(height, width)) if position.lower() in ("diagonale", "diagonal") else 0
            text_w = _text_width(text, font)
            c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
            cx, cy = left + width / 2, bottom + height / 2
            x = cx - (text_w / 2) * c + (font / 3) * s
            y = cy - (text_w / 2) * s - (font / 3) * c
            command = _text_at(text, font, x, y, color, angle)
        else:
            font = size or 11.0
            x, y = _anchor(position, page, text, font)
            command = _text_at(text, font, x, y, color)
        _overlay_page(page, command, opacity)


# ---------------------------------------------------------------- modifica
def edit_pdf(source: Path, operations: list, *, resolve: Callable[[str], Path], password: str | None = None
             ) -> tuple[bytes, list[str], int]:
    reader = open_pdf(source, password)
    writer = PdfWriter(clone_from=reader)
    states = _field_info(reader)
    log: list[str] = []
    if not isinstance(operations, list) or not operations:
        raise PdfError("operations deve essere una lista di operazioni.")
    for raw in operations:
        if not isinstance(raw, dict) or not raw.get("op"):
            raise PdfError("Ogni operazione deve avere op.")
        op = str(raw["op"]).lower()
        total = len(writer.pages)
        if op in ("append", "insert", "merge"):
            other_path = resolve(str(raw.get("path") or raw.get("file") or ""))
            other = open_pdf(other_path, raw.get("password"))
            pages = parse_pages(raw.get("pages"), len(other.pages))
            position = raw.get("position") if op == "insert" else None
            if position is not None:
                at = int(position) - 1
                if not 0 <= at <= total:
                    raise PdfError(f"position va da 1 a {total + 1}.")
                for offset, index in enumerate(pages):
                    writer.insert_page(other.pages[index], at + offset)
                log.append(f"inserite {len(pages)} pagine di {other_path.name} dalla posizione {at + 1}")
            else:
                for index in pages:
                    writer.add_page(other.pages[index])
                log.append(f"aggiunte in fondo {len(pages)} pagine di {other_path.name}")
        elif op in ("delete", "delete_pages"):
            pages = sorted(set(parse_pages(raw.get("pages"), total)), reverse=True)
            if len(pages) >= total:
                raise PdfError("Non posso eliminare tutte le pagine.")
            for index in pages:
                writer.remove_page(index)
            log.append(f"eliminate {len(pages)} pagine")
        elif op in ("keep", "keep_pages", "reorder", "order"):
            pages = parse_pages(raw.get("pages"), total)
            new = PdfWriter()
            for index in pages:
                new.add_page(writer.pages[index])
            if "/AcroForm" in writer._root_object:
                new._root_object[NameObject("/AcroForm")] = writer._root_object["/AcroForm"]
            if writer.metadata:
                new.add_metadata(writer.metadata)
            writer = new
            log.append(f"tenute {len(pages)} pagine nell'ordine indicato")
        elif op == "rotate":
            degrees = int(raw.get("degrees", 90))
            if degrees % 90:
                raise PdfError("degrees deve essere un multiplo di 90.")
            pages = parse_pages(raw.get("pages"), total)
            for index in set(pages):
                writer.pages[index].rotate(degrees)
            log.append(f"ruotate {len(set(pages))} pagine di {degrees}°")
        elif op in ("fill", "fill_form"):
            values = raw.get("fields") or raw.get("values")
            if not isinstance(values, dict) or not values:
                raise PdfError("fill richiede fields {nome campo: valore}.")
            log.extend(_fill(writer, states, values, bool(raw.get("flatten"))))
        elif op in ("page_numbers", "numbers"):
            pages = parse_pages(raw.get("pages"), total)
            add_page_numbers(writer.pages, pages, str(raw.get("format") or "{n} / {totale}"),
                             str(raw.get("position") or "in basso al centro"), float(raw.get("size") or 9),
                             int(raw.get("start") or 1))
            log.append(f"numerate {len(pages)} pagine")
        elif op in ("stamp", "watermark"):
            text = str(raw.get("text") or "").strip()
            if not text:
                raise PdfError("stamp richiede text.")
            pages = parse_pages(raw.get("pages"), total)
            position = str(raw.get("position") or ("diagonale" if op == "watermark" else "in alto a destra"))
            default_color = (0.75, 0.1, 0.1) if position.lower() not in ("diagonale", "diagonal") else (0.5, 0.5, 0.5)
            opacity = float(raw.get("opacity") if raw.get("opacity") is not None else
                            (0.25 if position.lower() in ("diagonale", "diagonal", "centro") else 1))
            add_stamp(writer.pages, pages, text, position, float(raw["size"]) if raw.get("size") else None,
                      _color(raw.get("color"), default_color), max(0.05, min(1.0, opacity)))
            log.append(f"timbro «{text}» su {len(pages)} pagine")
        elif op == "metadata":
            info = {f"/{key.capitalize()}": str(raw[key]) for key in ("title", "author", "subject", "keywords") if raw.get(key)}
            if not info:
                raise PdfError("metadata richiede title, author, subject o keywords.")
            writer.add_metadata(info)
            log.append("aggiornate le proprietà del documento")
        elif op in ("password", "encrypt", "protect"):
            secret = str(raw.get("password") or "")
            if len(secret) < 4:
                raise PdfError("La password deve avere almeno 4 caratteri.")
            writer.encrypt(secret, algorithm="AES-256")
            log.append("protetto con password (AES-256)")
        else:
            raise PdfError(f"Operazione «{op}» non riconosciuta.")
        if len(writer.pages) > MAX_PAGES:
            raise PdfError(f"Il PDF supera {MAX_PAGES} pagine.")
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue(), log, len(writer.pages)


def merge_pdfs(items: list[tuple[Path, object]]) -> tuple[bytes, int]:
    writer = PdfWriter()
    for path, pages in items:
        reader = open_pdf(path)
        for index in parse_pages(pages, len(reader.pages)):
            writer.add_page(reader.pages[index])
        if len(writer.pages) > MAX_PAGES:
            raise PdfError(f"Il PDF supera {MAX_PAGES} pagine.")
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue(), len(writer.pages)


def split_pdf(path: Path, ranges: list | None = None, every: int | None = None, password: str | None = None
              ) -> list[tuple[str, bytes, int]]:
    reader = open_pdf(path, password)
    total = len(reader.pages)
    groups: list[tuple[str, list[int]]] = []
    if ranges:
        for spec in ranges:
            pages = parse_pages(spec, total)
            label = str(spec).replace(" ", "").replace(",", "_").replace("/", "-")
            groups.append((f"pagine {label}", pages))
    else:
        size = max(1, int(every or 1))
        for start in range(0, total, size):
            end = min(start + size, total)
            groups.append((f"pagina {start + 1}" if end - start == 1 else f"pagine {start + 1}-{end}",
                           list(range(start, end))))
    if len(groups) > 500:
        raise PdfError("Troppe parti: al massimo 500.")
    result = []
    for label, pages in groups:
        writer = PdfWriter()
        for index in pages:
            writer.add_page(reader.pages[index])
        buffer = io.BytesIO()
        writer.write(buffer)
        result.append((label, buffer.getvalue(), len(pages)))
    return result


def page_count(path: Path) -> int:
    return len(open_pdf(path).pages)
