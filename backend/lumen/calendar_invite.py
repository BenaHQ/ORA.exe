"""Inviti di calendario .ics (RFC 5545) che Outlook, Calendario di Windows e Google Calendar aprono e importano."""
from __future__ import annotations

import html
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

TZID = "Europe/Rome"
VTIMEZONE = "\r\n".join([
    "BEGIN:VTIMEZONE", f"TZID:{TZID}",
    "BEGIN:DAYLIGHT", "TZOFFSETFROM:+0100", "TZOFFSETTO:+0200", "TZNAME:CEST", "DTSTART:19700329T020000",
    "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU", "END:DAYLIGHT",
    "BEGIN:STANDARD", "TZOFFSETFROM:+0200", "TZOFFSETTO:+0100", "TZNAME:CET", "DTSTART:19701025T030000",
    "RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU", "END:STANDARD", "END:VTIMEZONE"])
EMAIL = re.compile(r"^[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+$")
FREQ = {"giornaliera": "DAILY", "daily": "DAILY", "ogni giorno": "DAILY", "settimanale": "WEEKLY", "weekly": "WEEKLY",
        "ogni settimana": "WEEKLY", "mensile": "MONTHLY", "monthly": "MONTHLY", "ogni mese": "MONTHLY",
        "annuale": "YEARLY", "yearly": "YEARLY", "ogni anno": "YEARLY"}
MAX_EVENTS = 100


class InviteError(ValueError):
    pass


def parse_when(value: Any) -> tuple[datetime | date, bool]:
    """«2026-12-15 10:30», «15/12/2026 10:30», ISO o solo data → (valore, tutto il giorno)."""
    text = str(value or "").strip().replace("T", " ").rstrip("Z")
    if not text:
        raise InviteError("Indica la data di inizio, ad esempio «2026-12-15 10:30».")
    text = re.sub(r"\s*(alle|ore|h)\s*", " ", text, flags=re.I).strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y %H.%M", "%d-%m-%Y %H:%M",
                "%Y-%m-%d %H.%M"):
        try:
            return datetime.strptime(text, fmt), False
        except ValueError:
            pass
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(text, fmt).date(), True
        except ValueError:
            pass
    raise InviteError(f"Data non riconosciuta: «{value}». Usa AAAA-MM-GG HH:MM.")


def _escape(text: Any) -> str:
    return (str(text or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
            .replace("\r\n", "\n").replace("\n", "\\n"))


def _fold(line: str) -> str:
    """Righe al massimo di 75 byte, come vuole lo standard."""
    data = line.encode("utf-8")
    if len(data) <= 75:
        return line
    parts, current = [], b""
    for ch in line:
        encoded = ch.encode("utf-8")
        if len(current) + len(encoded) > (75 if not parts else 74):
            parts.append(current.decode("utf-8"))
            current = b""
        current += encoded
    parts.append(current.decode("utf-8"))
    return "\r\n ".join(parts)


def _stamp(value: datetime | date) -> str:
    if isinstance(value, datetime):
        return f";TZID={TZID}:" + value.strftime("%Y%m%dT%H%M%S")
    return ";VALUE=DATE:" + value.strftime("%Y%m%d")


def _addresses(value: Any) -> list[str]:
    items = value if isinstance(value, list) else re.split(r"[,;]", str(value or ""))
    out = []
    for item in items:
        item = str(item).strip()
        if not item:
            continue
        match = re.search(r"<([^>]+)>", item)
        address = (match.group(1) if match else item).strip()
        if not EMAIL.match(address):
            raise InviteError(f"Indirizzo email non valido: {item}")
        name = item[:match.start()].strip().strip('"') if match else ""
        out.append((name, address))
    return out


def _event(spec: dict, now: str) -> list[str]:
    title = str(spec.get("title") or spec.get("subject") or "").strip()
    if not title:
        raise InviteError("Ogni evento deve avere un titolo.")
    start, all_day = parse_when(spec.get("start"))
    if spec.get("all_day") and isinstance(start, datetime):
        start, all_day = start.date(), True
    if spec.get("end"):
        end, _ = parse_when(spec["end"])
        if all_day and isinstance(end, datetime):
            end = end.date()
        if not all_day and not isinstance(end, datetime):
            raise InviteError("Per un evento con orario, anche end deve avere l'orario.")
        if all_day:
            end = end + timedelta(days=1)  # nello standard la fine di un evento di un giorno è esclusa
    elif all_day:
        end = start + timedelta(days=max(1, int(spec.get("days") or 1)))
    else:
        end = start + timedelta(minutes=int(spec.get("duration_minutes") or 60))
    if end <= start:
        raise InviteError("La fine dell'evento deve venire dopo l'inizio.")
    lines = ["BEGIN:VEVENT", f"UID:{uuid.uuid4()}@lumen-studio", f"DTSTAMP:{now}", f"DTSTART{_stamp(start)}",
             f"DTEND{_stamp(end)}", f"SUMMARY:{_escape(title)}"]
    if spec.get("location"):
        lines.append(f"LOCATION:{_escape(spec['location'])}")
    description = str(spec.get("description") or "").strip()
    if spec.get("url"):
        url = str(spec["url"]).strip()
        if not re.match(r"(?i)^https?://", url):
            raise InviteError("url deve iniziare con http:// o https://.")
        lines.append(f"URL:{url}")
        description = (description + "\n\n" if description else "") + f"Collegamento: {url}"
    if description:
        lines.append(f"DESCRIPTION:{_escape(description)}")
    organizer = _addresses(spec.get("organizer"))
    if organizer:
        name, address = organizer[0]
        lines.append(f"ORGANIZER{';CN=' + _escape(name) if name else ''}:mailto:{address}")
    for name, address in _addresses(spec.get("attendees")):
        cn = f";CN={_escape(name)}" if name else ""
        lines.append(f"ATTENDEE{cn};ROLE=REQ-PARTICIPANT;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:{address}")
    if spec.get("repeat"):
        freq = FREQ.get(str(spec["repeat"]).strip().lower())
        if not freq:
            raise InviteError("repeat accetta: giornaliera, settimanale, mensile o annuale.")
        rule = f"RRULE:FREQ={freq}"
        if spec.get("count"):
            rule += f";COUNT={max(1, min(500, int(spec['count'])))}"
        elif spec.get("until"):
            until, _ = parse_when(spec["until"])
            until_day = until.date() if isinstance(until, datetime) else until
            rule += ";UNTIL=" + (until_day.strftime("%Y%m%d") if all_day else
                                 datetime.combine(until_day, datetime.max.time()).strftime("%Y%m%dT%H%M%S"))
        lines.append(rule)
    busy = str(spec.get("show_as") or "").lower()
    lines.append("TRANSP:TRANSPARENT" if busy in ("libero", "free") or (all_day and busy != "occupato") else "TRANSP:OPAQUE")
    reminder = spec.get("reminder_minutes", None if all_day else 15)
    if reminder not in (None, "", False) and int(reminder) >= 0:
        lines += ["BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{_escape(title)}",
                  f"TRIGGER:-PT{int(reminder)}M", "END:VALARM"]
    lines.append("END:VEVENT")
    return lines


def build_ics(events: list[dict]) -> bytes:
    if not isinstance(events, list) or not events:
        raise InviteError("Indica almeno un evento.")
    if len(events) > MAX_EVENTS:
        raise InviteError(f"Al massimo {MAX_EVENTS} eventi per file.")
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Lumen Studio//Inviti//IT", "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH", VTIMEZONE]
    for spec in events:
        if not isinstance(spec, dict):
            raise InviteError("Ogni evento è un oggetto con title e start.")
        lines += _event(spec, now)
    lines.append("END:VCALENDAR")
    return ("\r\n".join(_fold(line) for block in lines for line in block.split("\r\n")) + "\r\n").encode("utf-8")


# ---------------------------------------------------------------- lettura e anteprima
def _unescape(text: str) -> str:
    return re.sub(r"\\([\\;,nN])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), text)


def read_events(data: str) -> list[dict]:
    unfolded = re.sub(r"\r?\n[ \t]", "", data)
    events, current = [], None
    for line in unfolded.splitlines():
        if line == "BEGIN:VEVENT":
            current = {"attendees": []}
        elif line == "END:VEVENT" and current is not None:
            events.append(current)
            current = None
        elif current is not None and ":" in line:
            head, value = line.split(":", 1)
            key, _, params = head.partition(";")
            if key == "ATTENDEE":
                name = re.search(r"CN=([^;:]+)", params)
                address = value.split(":", 1)[-1]
                current["attendees"].append(f"{_unescape(name.group(1))} <{address}>" if name else address)
            elif key in ("SUMMARY", "LOCATION", "DESCRIPTION", "DTSTART", "DTEND", "RRULE", "URL", "ORGANIZER") \
                    and key not in current:
                current[key] = (_unescape(value), params)
    return events


def _when_text(value: tuple[str, str] | None) -> str:
    if not value:
        return ""
    raw, params = value
    try:
        if "VALUE=DATE" in params or len(raw) == 8:
            return datetime.strptime(raw[:8], "%Y%m%d").strftime("%d/%m/%Y")
        return datetime.strptime(raw[:15], "%Y%m%dT%H%M%S").strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return raw


RULES = {"DAILY": "ogni giorno", "WEEKLY": "ogni settimana", "MONTHLY": "ogni mese", "YEARLY": "ogni anno"}


def summary(path: Path) -> str:
    events = read_events(path.read_text("utf-8", "replace"))
    if len(events) == 1:
        event = events[0]
        return f"«{event.get('SUMMARY', ('', ''))[0]}», {_when_text(event.get('DTSTART'))}"
    return f"{len(events)} eventi"


def ics_html(path: Path) -> str:
    events = read_events(path.read_bytes()[:2 * 1024 * 1024].decode("utf-8", "replace"))
    esc = html.escape
    cards = []
    for event in events:
        start, end = _when_text(event.get("DTSTART")), _when_text(event.get("DTEND"))
        if end and "DATE" in (event.get("DTEND") or ("", ""))[1]:
            try:  # fine esclusa: mostra l'ultimo giorno incluso
                end = (datetime.strptime(event["DTEND"][0][:8], "%Y%m%d") - timedelta(days=1)).strftime("%d/%m/%Y")
            except ValueError:
                pass
        if end.split(" ")[0] == start.split(" ")[0] and " " in end:
            end = end.split(" ")[1]
        rows = [("Quando", start + (f" – {end}" if end and end != start else ""))]
        if rule := event.get("RRULE"):
            freq = re.search(r"FREQ=(\w+)", rule[0])
            count = re.search(r"COUNT=(\d+)", rule[0])
            rows.append(("Si ripete", RULES.get(freq.group(1) if freq else "", rule[0]) + (f", {count.group(1)} volte" if count else "")))
        if event.get("LOCATION"):
            rows.append(("Dove", event["LOCATION"][0]))
        if event.get("ORGANIZER"):
            rows.append(("Organizzatore", event["ORGANIZER"][0].replace("mailto:", "")))
        if event["attendees"]:
            rows.append(("Partecipanti", ", ".join(event["attendees"])))
        table = "".join(f"<tr><th>{esc(k)}</th><td>{esc(v)}</td></tr>" for k, v in rows)
        body = event.get("DESCRIPTION", ("", ""))[0]
        cards.append(f"<div class='event'><h2>{esc(event.get('SUMMARY', ('Evento', ''))[0])}</h2><table>{table}</table>"
                     + (f"<div class='body'>{esc(body)}</div>" if body else "") + "</div>")
    style = ("<style>body{background:#EEF1F5;font-family:Segoe UI,Arial,sans-serif;color:#1E2733;margin:0;padding:8px}"
             ".note{max-width:760px;margin:10px auto 0;font-size:12px;color:#1D4E89;background:#E3EEFB;border-radius:6px;padding:5px 9px}"
             ".event{max-width:760px;margin:12px auto;background:#fff;padding:18px 26px;border-radius:4px;"
             "border-left:5px solid #1D6FD1;box-shadow:0 1px 4px rgba(0,0,0,.12)}h2{font-size:18px;margin:0 0 10px}"
             "table{border-collapse:collapse}th{text-align:left;color:#5A6472;font-weight:600;padding:3px 14px 3px 0;"
             "vertical-align:top}td{padding:3px 0}.body{white-space:pre-wrap;border-top:1px solid #D0D7E2;margin-top:12px;"
             "padding-top:12px;line-height:1.5}</style>")
    note = "<div class='note'>Invito da aprire in Outlook o nel calendario: lo salvi o lo invii ai partecipanti da lì.</div>"
    return (f"<!doctype html><html><head><meta charset='utf-8'><title>{esc(path.name)}</title>{style}</head><body>"
            f"{note}{''.join(cards) or '<p>Nessun evento.</p>'}</body></html>")
