"""Token/s di llama-server con un prompt fisso: mediana di N generazioni (temperatura 0, cache del prompt spenta)."""
import json, statistics, sys, urllib.request
port, n, label = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
body = {"prompt": "Scrivi un racconto dettagliato di circa mille parole su un faro in Liguria durante una tempesta.",
        "n_predict": 384, "temperature": 0, "cache_prompt": False, "ignore_eos": True}
tps = []
for _ in range(n):
    r = urllib.request.Request(f"http://127.0.0.1:{port}/completion", data=json.dumps(body).encode(),
                               headers={"Content-Type": "application/json"})
    t = json.load(urllib.request.urlopen(r, timeout=300))["timings"]
    tps.append(t["predicted_per_second"])
print(json.dumps({"etichetta": label, "token_s_mediana": round(statistics.median(tps), 1), "campioni": [round(x, 1) for x in tps]}, ensure_ascii=False))
