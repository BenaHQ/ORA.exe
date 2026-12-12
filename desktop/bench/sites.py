"""Visite ripetute ai siti reali: stato del rilevatore condiviso (challenge.js) e titolo, per Chrome (CDP su un
profilo temporaneo separato) e per il motore legacy (API del backend). Nessun clic, nessuna interazione."""
import json, sys, time, urllib.request
from pathlib import Path

SITES = ["https://www.google.com/search?q=meteo+milano", "https://duckduckgo.com/?q=meteo+milano",
         "https://www.bing.com/search?q=meteo+milano", "https://www.amazon.it/s?k=cuffie",
         "https://www.booking.com/searchresults.it.html?ss=Roma", "https://www.reddit.com/r/italy/",
         "https://stackoverflow.com/questions", "https://nowsecure.nl/"]
JS = "\n".join(l for l in (Path(__file__).parents[2] / "backend/lumen/challenge.js").read_text(encoding="utf-8").splitlines()
               if not l.strip().startswith("//"))


def legacy(port, reps):
    def call(path, body=None):
        r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode() if body else None,
                                   headers={"Content-Type": "application/json"}, method="POST" if body else "GET")
        return json.load(urllib.request.urlopen(r, timeout=90))
    for url in SITES:
        for i in range(reps):
            call("/api/browser/open", {"url": url})
            time.sleep(7)
            st = call("/api/browser")
            yield {"motore": "legacy", "sito": url, "visita": i + 1, "stato": st.get("challenge", {}).get("state"),
                   "titolo": (st.get("title") or "")[:60]}


def chrome(cdp_port, reps):
    import websocket  # websocket-client
    tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json"))
    page = next(t for t in tabs if t["type"] == "page")
    ws = websocket.create_connection(page["webSocketDebuggerUrl"], timeout=60)
    n = [0]
    def cdp(method, params=None):
        n[0] += 1
        ws.send(json.dumps({"id": n[0], "method": method, "params": params or {}}))
        while True:
            m = json.loads(ws.recv())
            if m.get("id") == n[0]:
                return m.get("result", {})
    for url in SITES:
        for i in range(reps):
            cdp("Page.navigate", {"url": url})
            time.sleep(7)
            r = cdp("Runtime.evaluate", {"expression": f"({JS})()", "returnByValue": True})
            v = r.get("result", {}).get("value") or {}
            t = cdp("Runtime.evaluate", {"expression": "document.title", "returnByValue": True})
            yield {"motore": "chrome", "sito": url, "visita": i + 1, "stato": v.get("state"),
                   "titolo": (t.get("result", {}).get("value") or "")[:60]}


if __name__ == "__main__":
    kind, port, reps = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    for row in (legacy if kind == "legacy" else chrome)(port, reps):
        print(json.dumps(row, ensure_ascii=False), flush=True)
