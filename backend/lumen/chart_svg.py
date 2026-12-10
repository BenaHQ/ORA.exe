"""Grafici disegnati in SVG per l'anteprima di Excel e PowerPoint (colonne, barre, linee, aree, torta, anello).

Non sostituisce il grafico vero (che resta nel file e si apre in Office): serve a vederlo subito nell'app.
"""
from __future__ import annotations

import math
from html import escape
from typing import Any, Callable

PALETTE = ["2F6FDE", "F08A4B", "1E8E5A", "8B5CF6", "E5484D", "0EA5A4", "D4A017", "64748B"]
KINDS = {"column", "bar", "line", "area", "pie", "doughnut"}
W, H = 640, 360


def _nice_ticks(lo: float, hi: float, count: int = 5) -> list[float]:
    if hi == lo:
        hi = lo + 1
    raw = (hi - lo) / count
    magnitude = 10 ** math.floor(math.log10(raw))
    step = next(m * magnitude for m in (1, 2, 2.5, 5, 10) if m * magnitude >= raw)
    start = math.floor(lo / step) * step
    ticks, value = [], start
    while value <= hi + step * 0.001:
        ticks.append(round(value, 10))
        value += step
    if ticks[-1] < hi:
        ticks.append(round(ticks[-1] + step, 10))
    return ticks


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def render(kind: str, categories: list[Any], series: list[tuple[str, list[Any]]], *, title: str = "",
           fmt: Callable[[Any], str] | None = None, colors: list[str] | None = None) -> str:
    """SVG del grafico. series: [(nome, valori)], valori numerici o None."""
    kind = kind if kind in KINDS else "column"
    fmt = fmt or (lambda v: f"{v:,.0f}".replace(",", ".") if isinstance(v, (int, float)) and float(v).is_integer()
                  else f"{v:,.2f}".replace(",", "§").replace(".", ",").replace("§", "."))
    colors = [c for c in (colors or []) if c] + PALETTE
    labels = ["" if c is None else str(c) for c in categories]
    clean = [(name, [v if isinstance(v, (int, float)) and not isinstance(v, bool) else None for v in values])
             for name, values in series if values]
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" class="chart" role="img" '
             f'aria-label="{escape(title or "Grafico")}" font-family="Segoe UI, system-ui, sans-serif">',
             f'<rect width="{W}" height="{H}" rx="8" fill="#fff"/>']
    top = 18
    if title:
        parts.append(f'<text x="{W / 2}" y="30" text-anchor="middle" font-size="16" font-weight="600" '
                     f'fill="#1E2733">{escape(_short(title, 70))}</text>')
        top = 46
    if not clean or not any(v is not None for _, values in clean for v in values):
        parts.append(f'<text x="{W / 2}" y="{H / 2}" text-anchor="middle" fill="#8A94A6" font-size="14">'
                     'Nessun dato numerico da disegnare</text></svg>')
        return "".join(parts)
    legend = len(clean) > 1 or kind in ("pie", "doughnut")
    if kind in ("pie", "doughnut"):
        parts.append(_pie(labels, clean[0][1], colors, top, fmt, hole=kind == "doughnut"))
    else:
        parts.append(_axes(kind, labels, clean, colors, top, fmt, legend))
    if legend:
        names = labels if kind in ("pie", "doughnut") else [name for name, _ in clean]
        parts.append(_legend(names[:10], colors, kind in ("pie", "doughnut")))
    parts.append("</svg>")
    return "".join(parts)


def _legend(names: list[str], colors: list[str], side: bool) -> str:
    out = []
    if side:
        for i, name in enumerate(names):
            y = 70 + i * 24
            out.append(f'<rect x="440" y="{y - 10}" width="12" height="12" rx="2" fill="#{colors[i % len(colors)]}"/>'
                       f'<text x="458" y="{y}" font-size="13" fill="#3B4656">{escape(_short(name, 22))}</text>')
        return "".join(out)
    x = 60
    for i, name in enumerate(names):
        label = _short(name, 24)
        out.append(f'<rect x="{x}" y="{H - 22}" width="12" height="12" rx="2" fill="#{colors[i % len(colors)]}"/>'
                   f'<text x="{x + 17}" y="{H - 12}" font-size="12" fill="#3B4656">{escape(label)}</text>')
        x += 40 + len(label) * 7
    return "".join(out)


def _pie(labels: list[str], values: list[Any], colors: list[str], top: int, fmt, *, hole: bool) -> str:
    data = [(labels[i] if i < len(labels) else str(i + 1), v) for i, v in enumerate(values) if v and v > 0]
    total = sum(v for _, v in data) or 1
    cx, cy = 220, (top + H - 10) / 2
    r = min(150, (H - top - 20) / 2)
    out, angle = [], -math.pi / 2
    for i, (_, v) in enumerate(data):
        sweep = v / total * 2 * math.pi
        color = colors[i % len(colors)]
        if sweep >= 2 * math.pi - 1e-9:
            out.append(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="#{color}"/>')
        else:
            x1, y1 = cx + r * math.cos(angle), cy + r * math.sin(angle)
            x2, y2 = cx + r * math.cos(angle + sweep), cy + r * math.sin(angle + sweep)
            large = 1 if sweep > math.pi else 0
            out.append(f'<path d="M{cx:.1f},{cy:.1f} L{x1:.1f},{y1:.1f} A{r:.1f},{r:.1f} 0 {large} 1 {x2:.1f},{y2:.1f} Z" '
                       f'fill="#{color}" stroke="#fff" stroke-width="2"/>')
        if sweep > 0.25:
            mid = angle + sweep / 2
            lr = r * (0.78 if hole else 0.62)
            out.append(f'<text x="{cx + lr * math.cos(mid):.1f}" y="{cy + lr * math.sin(mid) + 4:.1f}" text-anchor="middle" '
                       f'font-size="12" font-weight="600" fill="#fff">{v / total * 100:.0f}%</text>')
        angle += sweep
    if hole:
        out.append(f'<circle cx="{cx}" cy="{cy}" r="{r * 0.55:.1f}" fill="#fff"/>'
                   f'<text x="{cx}" y="{cy + 5}" text-anchor="middle" font-size="14" font-weight="600" fill="#1E2733">'
                   f'{escape(fmt(sum(v for _, v in data)))}</text>')
    return "".join(out)


def _axes(kind: str, labels: list[str], series: list[tuple[str, list[Any]]], colors: list[str], top: int, fmt,
          legend: bool) -> str:
    numbers = [v for _, values in series for v in values if v is not None]
    lo, hi = min(min(numbers), 0), max(max(numbers), 0)
    ticks = _nice_ticks(lo, hi)
    lo, hi = ticks[0], ticks[-1]
    n = max(len(labels), max(len(values) for _, values in series))
    labels = (labels + [str(i + 1) for i in range(len(labels), n)])[:n]
    bottom = H - (44 if legend else 22) - (12 if kind != "bar" else 0)
    tick_text = [fmt(t) for t in ticks]
    out = []
    if kind == "bar":
        left = 20 + min(150, max(len(_short(s, 22)) for s in labels) * 7)
        right = W - 24
        span = right - left
        x = lambda v: left + (v - lo) / (hi - lo) * span  # noqa: E731
        for t, text in zip(ticks, tick_text):
            out.append(f'<line x1="{x(t):.1f}" y1="{top}" x2="{x(t):.1f}" y2="{bottom}" stroke="#E6EAF0"/>'
                       f'<text x="{x(t):.1f}" y="{bottom + 16}" text-anchor="middle" font-size="11" fill="#6B7585">{escape(text)}</text>')
        band = (bottom - top) / n
        bar = band * 0.7 / len(series)
        for i, label in enumerate(labels):
            y0 = top + i * band + band * 0.15
            out.append(f'<text x="{left - 8}" y="{y0 + band * 0.35 + 4:.1f}" text-anchor="end" font-size="12" '
                       f'fill="#3B4656">{escape(_short(label, 22))}</text>')
            for s, (_, values) in enumerate(series):
                v = values[i] if i < len(values) else None
                if v is None:
                    continue
                a, b = sorted((x(0), x(v)))
                out.append(f'<rect x="{a:.1f}" y="{y0 + s * bar:.1f}" width="{max(b - a, 1):.1f}" height="{bar * 0.92:.1f}" '
                           f'rx="2" fill="#{colors[s % len(colors)]}"><title>{escape(label)}: {escape(fmt(v))}</title></rect>')
                if len(series) == 1 and n <= 12:
                    out.append(f'<text x="{b + 5:.1f}" y="{y0 + bar * 0.5 + 4:.1f}" font-size="11" fill="#3B4656">{escape(fmt(v))}</text>')
        return "".join(out)
    left = 24 + max(len(t) for t in tick_text) * 7
    right = W - 20
    span = bottom - top
    y = lambda v: bottom - (v - lo) / (hi - lo) * span  # noqa: E731
    for t, text in zip(ticks, tick_text):
        out.append(f'<line x1="{left}" y1="{y(t):.1f}" x2="{right}" y2="{y(t):.1f}" stroke="#E6EAF0"/>'
                   f'<text x="{left - 6}" y="{y(t) + 4:.1f}" text-anchor="end" font-size="11" fill="#6B7585">{escape(text)}</text>')
    band = (right - left) / n
    every = max(1, math.ceil(n / 12))
    limit = max(4, int(band * every / 7))
    for i, label in enumerate(labels):
        if i % every == 0:
            out.append(f'<text x="{left + band * (i + 0.5):.1f}" y="{bottom + 16}" text-anchor="middle" font-size="11" '
                       f'fill="#3B4656">{escape(_short(label, limit))}</text>')
    if kind == "column":
        bar = band * 0.72 / len(series)
        for s, (_, values) in enumerate(series):
            for i, v in enumerate(values[:n]):
                if v is None:
                    continue
                a, b = sorted((y(0), y(v)))
                x0 = left + band * i + band * 0.14 + s * bar
                out.append(f'<rect x="{x0:.1f}" y="{a:.1f}" width="{bar * 0.92:.1f}" height="{max(b - a, 1):.1f}" rx="2" '
                           f'fill="#{colors[s % len(colors)]}"><title>{escape(labels[i])}: {escape(fmt(v))}</title></rect>')
                if len(series) == 1 and n <= 10:
                    out.append(f'<text x="{x0 + bar * 0.46:.1f}" y="{a - 5:.1f}" text-anchor="middle" font-size="11" '
                               f'fill="#3B4656">{escape(fmt(v))}</text>')
    else:
        for s, (_, values) in enumerate(series):
            color = colors[s % len(colors)]
            points = [(left + band * (i + 0.5), y(v)) for i, v in enumerate(values[:n]) if v is not None]
            if not points:
                continue
            path = " ".join(f"{px:.1f},{py:.1f}" for px, py in points)
            if kind == "area":
                out.append(f'<polygon points="{points[0][0]:.1f},{y(0):.1f} {path} {points[-1][0]:.1f},{y(0):.1f}" '
                           f'fill="#{color}" fill-opacity="0.25"/>')
            out.append(f'<polyline points="{path}" fill="none" stroke="#{color}" stroke-width="2.5" stroke-linejoin="round"/>')
            if len(points) <= 24:
                out.extend(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="3.5" fill="#{color}"/>' for px, py in points)
    out.append(f'<line x1="{left}" y1="{y(0):.1f}" x2="{right}" y2="{y(0):.1f}" stroke="#9AA4B2"/>')
    return "".join(out)
