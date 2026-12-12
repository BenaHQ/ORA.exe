"""Esegue DDGS in un processo con durata limitata da Lumen.

Come Unsloth Studio: motori espliciti a due livelli invece di "auto" (che pesca a caso motori lenti o
bloccati), poi l'API di Wikipedia come ultima risorsa. Codici di uscita: 0 ok, 2 errore, 3 limite di richieste.
"""
import json
import sys
import urllib.parse
import urllib.request

from ddgs import DDGS
from ddgs.exceptions import DDGSException

try:
    from ddgs.exceptions import RatelimitException
except ImportError:  # versioni senza l'eccezione dedicata
    RatelimitException = DDGSException

TIER1 = ("wikipedia", "brave", "duckduckgo", "mojeek", "startpage")
TIER2 = ("grokipedia", "google", "yahoo")


def available(names):
    try:
        from ddgs.engines import ENGINES
        known = set(ENGINES.get("text", {}))
    except Exception:  # noqa: BLE001
        return ",".join(names)
    # Un nome sconosciuto fa ripiegare DDGS su "auto": meglio toglierlo prima.
    return ",".join(n for n in names if n in known)


def search(params, backend):
    if not backend:
        return []
    with DDGS(timeout=10) as ddgs:
        try:
            return ddgs.text(**params, backend=backend)
        except DDGSException as e:
            if "no results" in str(e).strip().lower():
                return []
            raise


def wikipedia(query, region, count):
    lang = (region or "it-it").split("-")[0] or "it"
    url = f"https://{lang}.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
        {"action": "query", "list": "search", "srsearch": query, "srlimit": count, "format": "json"})
    req = urllib.request.Request(url, headers={"User-Agent": "LumenStudio/1.0 (ricerca locale)"})
    with urllib.request.urlopen(req, timeout=5) as r:  # noqa: S310 - URL fisso https
        data = json.load(r)
    out = []
    for hit in data.get("query", {}).get("search", []):
        title = hit.get("title", "")
        out.append({"title": title, "href": f"https://{lang}.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_")),
                    "body": hit.get("snippet", "")})
    return out


def main() -> None:
    params = json.load(sys.stdin.buffer)
    query, count = params["query"], params.get("max_results") or 6
    results, errors, limited = [], [], False
    for tier in (TIER1, TIER2):
        try:
            found = search(params, available(tier))
        except RatelimitException as e:
            limited, found = True, []
            errors.append(e)
        except Exception as e:  # noqa: BLE001 - un livello fallito non ferma il successivo
            errors.append(e)
            found = []
        seen = {r.get("href") for r in results}
        results += [r for r in found if r.get("href") not in seen]
        # Se il primo livello ha trovato solo Wikipedia, chiedi anche agli altri motori.
        if any("wikipedia.org" not in (r.get("href") or "") for r in results):
            break
    if not results:
        try:
            results = wikipedia(query, params.get("region"), count)
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    if not results and errors:
        raise SystemExit(3 if limited else 2)
    print(json.dumps(results[: max(count, 1) * 2]))


if __name__ == "__main__":
    main()
