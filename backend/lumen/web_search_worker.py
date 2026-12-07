"""Esegue DDGS in un processo con durata limitata da Lumen."""
import json
import sys

from ddgs import DDGS
from ddgs.exceptions import DDGSException


def main() -> None:
    params = json.load(sys.stdin.buffer)
    try:
        with DDGS(timeout=5) as ddgs:
            results = ddgs.text(**params)
    except DDGSException as e:
        if str(e).strip().lower() not in {"no results found", "no results found."}:
            raise SystemExit(2) from e
        results = []
    print(json.dumps(results))


if __name__ == "__main__":
    main()
