"""Misura di ciò che arriva davvero sullo schermo, per confrontare browser diversi sulla stessa pagina.

La pagina `backend/tests/browser_pages/counter.html` disegna a ogni fotogramma il proprio numero in una striscia
(marcatore magenta, 16 bit bianco/nero, marcatore ciano, blocco di input rosso/blu). Questo script:

- `frames`: cattura lo schermo con la Desktop Duplication di DXGI (dxcam) per N secondi e decodifica i numeri:
  fotogrammi distinti al secondo, numeri saltati, permanenza di ogni numero (p50/p95);
- `latency`: invia input di sistema (SendInput: clic, tasto o rotella) e misura il tempo fino al primo fotogramma
  catturato in cui il blocco di input ha cambiato colore (p50/p75/p95 su N ripetizioni);
- `memory`: working set e CPU media dell'albero di processi indicati, su una finestra di tempo.

Limiti: la precisione è legata alla frequenza del monitor (±1 refresh); composizione DWM e cattura aggiungono un
ritardo uguale per tutti i browser, per cui i numeri valgono come confronto relativo. La cattura consuma CPU/GPU:
le misure di risorse vanno fatte in sessioni separate. Solo per prove avviate a mano: non registra nulla altrove.
"""
import argparse
import ctypes
import json
import random
import statistics
import sys
import time

import numpy as np

MAGENTA, CYAN = (255, 0, 255), (0, 255, 255)


def pct(values, p):
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return round(s[lo] + (s[hi] - s[lo]) * (k - lo), 2)


def near(px, color, tol=40):
    return all(abs(int(a) - b) <= tol for a, b in zip(px[:3], color))


class Strip:
    """Posizione della striscia sullo schermo, trovata cercando il marcatore magenta."""

    def __init__(self, cam):
        img = None
        for _ in range(60):
            img = cam.grab()
            if img is not None:
                break
            time.sleep(0.02)
        if img is None:
            sys.exit("nessuna immagine dallo schermo")
        mask = (img[:, :, 0] > 200) & (img[:, :, 1] < 70) & (img[:, :, 2] > 200)
        ys, xs = np.nonzero(mask)
        if not len(xs):
            sys.exit("striscia non trovata: la pagina contatore è visibile e non coperta?")
        # il primo blocco magenta (in alto a sinistra) di almeno qualche pixel
        y0, x0 = ys.min(), xs[ys == ys.min()].min()
        row = mask[y0 + 2]
        x1 = x0
        while x1 < row.size and row[x1]:
            x1 += 1
        if x1 - x0 < 6:
            sys.exit(f"marcatore troppo piccolo ({x1 - x0}px)")
        # passo reale dei blocchi (scala di Windows non intera): distanza magenta-ciano / 17
        line = img[y0 + 2]
        cyan = np.nonzero((line[:, 0] < 70) & (line[:, 1] > 200) & (line[:, 2] > 200) & (np.arange(line.shape[0]) > x1))[0]
        if not len(cyan):
            sys.exit("marcatore ciano non trovato")
        self.step = (int(cyan[0]) - int(x0)) / 17
        self.b = int(round(self.step))
        self.x0, self.y0 = int(x0), int(y0)
        self.region = (self.x0, self.y0, self.x0 + int(19 * self.step) + 1, self.y0 + self.b)

    def at(self, i):
        return int(i * self.step + self.step / 2)

    def decode(self, img):
        # img è la regione della striscia
        cy = self.b // 2
        if not near(img[cy, self.at(0)], MAGENTA) or not near(img[cy, self.at(17)], CYAN):
            return None, None
        n = 0
        for i in range(16):
            v = img[cy, self.at(i + 1)]
            n = (n << 1) | (1 if int(v[0]) + int(v[1]) + int(v[2]) > 384 else 0)
        inp = img[cy, self.at(18)]
        return n, ("blu" if inp[2] > 128 and inp[0] < 128 else "rosso")


class Camera:
    """dxcam in BGRA (senza OpenCV), restituito come RGB."""

    def __init__(self):
        import dxcam
        self.cam = dxcam.create(output_color="BGRA", max_buffer_len=512)

    def grab(self, region=None):
        img = self.cam.grab(region=region) if region else self.cam.grab()
        return None if img is None else img[:, :, 2::-1]


def camera():
    return Camera()


def frames(seconds):
    cam = camera()
    strip = Strip(cam)
    seen = []  # (t, n)
    t_end = time.perf_counter() + seconds
    while time.perf_counter() < t_end:
        img = cam.grab(region=strip.region)
        if img is None:
            continue
        n, _ = strip.decode(img)
        if n is not None and (not seen or seen[-1][1] != n):
            seen.append((time.perf_counter(), n))
    if len(seen) < 3:
        return {"errore": "troppo pochi fotogrammi decodificati", "decodificati": len(seen)}
    # coerenza: un numero letto male (artefatti JPEG) produce salti all'indietro o enormi; quei campioni si scartano
    deltas = [((b - a) & 0xFFFF) for (_, a), (_, b) in zip(seen, seen[1:])]
    bad = sum(1 for d in deltas if d == 0 or d > 120)
    clean = [seen[0]]
    for t, n in seen[1:]:
        d = (n - clean[-1][1]) & 0xFFFF
        if 1 <= d <= 120:
            clean.append((t, n))
    seen = clean
    dur = seen[-1][0] - seen[0][0]
    gaps = sum(max(0, ((b - a) & 0xFFFF) - 1) for (_, a), (_, b) in zip(seen, seen[1:]))
    dwell = [(t2 - t1) * 1000 for (t1, _), (t2, _) in zip(seen, seen[1:])]
    return {"secondi": round(dur, 2), "fotogrammi_distinti": len(seen), "fps_mostrati": round((len(seen) - 1) / dur, 1),
            "numeri_saltati": gaps, "permanenza_ms_p50": pct(dwell, 50), "permanenza_ms_p95": pct(dwell, 95),
            "permanenza_ms_max": round(max(dwell), 1), "blocco_px": strip.b, "letture_incoerenti": bad}


# --- input di sistema ---------------------------------------------------------------------------------------
class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", ctypes.c_ulong), ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort), ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.c_size_t)]


class _U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("u", _U)]


user32 = ctypes.windll.user32


def send(*inputs):
    arr = (INPUT * len(inputs))(*inputs)
    user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def mouse(flags, data=0):
    return INPUT(0, _U(mi=MOUSEINPUT(0, 0, data, flags, 0, 0)))


def key(vk, up=False):
    return INPUT(1, _U(ki=KEYBDINPUT(vk, 0, 2 if up else 0, 0, 0)))


def latency(reps, kind):
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    cam = camera()
    strip = Strip(cam)
    # punto di clic: area grigia della pagina, sotto la striscia e a destra del campo di testo
    px, py = strip.x0 + int(20 * strip.step), strip.y0 + int(10 * strip.step)
    user32.SetCursorPos(px, py)
    time.sleep(0.3)
    out, misses = [], 0
    for _ in range(reps):
        time.sleep(random.uniform(0.15, 0.35))
        img = None
        while img is None:
            img = cam.grab(region=strip.region)
        _, before = strip.decode(img)
        if before is None:
            misses += 1
            continue
        t0 = time.perf_counter()
        if kind == "click":
            send(mouse(0x0002), mouse(0x0004))          # LEFTDOWN, LEFTUP
        elif kind == "key":
            send(key(0x10), key(0x10, up=True))         # Maiusc: arriva come keydown senza scrivere nulla
        else:
            send(mouse(0x0800, ctypes.c_ulong(-120 & 0xFFFFFFFF).value))  # rotella in giù
        seen = None
        while time.perf_counter() - t0 < 1.5:
            img = cam.grab(region=strip.region)
            if img is None:
                continue
            _, now = strip.decode(img)
            if now is not None and now != before:
                seen = time.perf_counter()
                break
        if seen is None:
            misses += 1
        else:
            out.append((seen - t0) * 1000)
    return {"tipo": kind, "ripetizioni": reps, "misurate": len(out), "mancate": misses,
            "ms_p50": pct(out, 50), "ms_p75": pct(out, 75), "ms_p95": pct(out, 95),
            "ms_min": round(min(out), 1) if out else None}


def memory(names, seconds, cmdline=""):
    import psutil
    names = {n.lower() for n in names}
    roots = []
    for p in psutil.process_iter(["name", "cmdline"]):
        if (p.info["name"] or "").lower() not in names:
            continue
        if cmdline and cmdline.lower() not in " ".join(p.info["cmdline"] or []).lower():
            continue
        roots.append(p)
    procs = {}
    for r in roots:
        procs[r.pid] = r
        for c in r.children(recursive=True):
            procs[c.pid] = c
    for p in procs.values():
        try:
            p.cpu_percent(None)
        except psutil.Error:
            pass
    time.sleep(seconds)
    cpu, ws = 0.0, 0
    for p in procs.values():
        try:
            cpu += p.cpu_percent(None)
            ws += p.memory_info().rss
        except psutil.Error:
            pass
    return {"processi": len(procs), "working_set_mb": round(ws / 2**20), "cpu_percento_medio": round(cpu / psutil.cpu_count(), 1)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["frames", "latency", "memory"])
    ap.add_argument("--seconds", type=float, default=10)
    ap.add_argument("--reps", type=int, default=50)
    ap.add_argument("--kind", choices=["click", "key", "wheel"], default="click")
    ap.add_argument("--names", nargs="*", default=[])
    ap.add_argument("--label", default="")
    ap.add_argument("--cmdline", default="", help="solo i processi con questa sottostringa nella riga di comando")
    a = ap.parse_args()
    if a.mode == "frames":
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        r = frames(a.seconds)
    elif a.mode == "latency":
        r = latency(a.reps, a.kind)
    else:
        r = memory(a.names, a.seconds, a.cmdline)
    r["etichetta"] = a.label
    print(json.dumps(r, ensure_ascii=False))
