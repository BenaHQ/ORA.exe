"""Porta una finestra (per titolo esatto o prefisso) in primo piano, ripristinata, a posizione e dimensione fisse."""
import ctypes, sys
from ctypes import wintypes
ctypes.windll.shcore.SetProcessDpiAwareness(2)
u = ctypes.windll.user32
want = sys.argv[1]
x, y, w, h = (int(v) for v in sys.argv[2:6]) if len(sys.argv) >= 6 else (0, 0, 1600, 1500)
found = []
@ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
def cb(hwnd, _):
    if u.IsWindowVisible(hwnd):
        b = ctypes.create_unicode_buffer(256); u.GetWindowTextW(hwnd, b, 256)
        if b.value.startswith(want):
            found.append((hwnd, b.value))
    return True
u.EnumWindows(cb, 0)
if not found:
    sys.exit(f"finestra non trovata: {want}")
hwnd, title = found[0]
if x < 0:
    u.ShowWindow(hwnd, 6)  # SW_MINIMIZE
    sys.exit(print("ridotta", title))
u.ShowWindow(hwnd, 9)  # SW_RESTORE
u.SetWindowPos(hwnd, 0, x, y, w, h, 0x0040)
u.SetForegroundWindow(hwnd)
print("ok", title)
