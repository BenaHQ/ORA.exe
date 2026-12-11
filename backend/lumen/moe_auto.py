"""Cache degli expert MoE in VRAM con dimensione automatica (`--moe-cache-mib auto`).

llama.cpp ufficiale accetta solo un numero di MiB; la dimensione "auto" esiste nel fork di Unsloth, dove la sceglie
il fit di llama.cpp. Qui la stessa scelta è fatta prima dell'avvio, con le misure di `llama-fit-params` (che
calcola la memoria per dispositivo senza caricare il modello e tiene già conto della cache):

1. tutti gli expert in RAM (--cpu-moe): VRAM libera e VRAM usata da pesi densi, contesto e buffer di calcolo;
2. senza --cpu-moe: memoria dei pesi, da cui quella degli expert;
3. bersaglio = VRAM libera - margine del fit (--fit-target, 1024 MiB di default);
4. se la divisione per layer terrebbe già in VRAM almeno l'80% degli expert, niente cache: i layer residenti non
   costano nulla per token, mentre la cache paga una copia a ogni miss;
5. cache = bersaglio - VRAM usata al punto 1, solo se è almeno il doppio degli expert di un token (una cache più
   piccola si svuota di continuo ed è più lenta di nessuna cache);
6. verifica con la cache scelta: se sfora, la si riduce dello sforamento (al massimo tre volte).

Il contesto non viene mai ridotto per far posto alla cache: se non c'è spazio si avvia senza cache e il log spiega
perché.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

MAX_RESIDENT = 0.80
DEFAULT_MARGIN = 1024
ATTEMPTS = 3
TIMEOUT = 90

# | - CUDA0 (nome) | total = free + ( self = model + context + compute ) + unaccounted |
BREAKDOWN = re.compile(
    r"\|\s*-\s*(?P<dev>[A-Za-z]+\d+)\b[^|]*\|\s*(?P<total>\d+)\s*=\s*(?P<free>\d+)\s*\+\s*\(\s*(?P<self>\d+)\s*=\s*"
    r"(?P<model>\d+)\s*\+\s*(?P<context>\d+)\s*\+\s*(?P<compute>\d+)\s*\)")

# Flag che contano per la memoria e che llama-fit-params capisce (gli altri sono del server o della chat).
WITH_VALUE = {"-m", "--model", "-c", "--ctx-size", "-ngl", "--gpu-layers", "--n-gpu-layers", "-fa", "--flash-attn",
              "-ctk", "--cache-type-k", "-ctv", "--cache-type-v", "-b", "--batch-size", "-ub", "--ubatch-size",
              "-np", "--parallel", "-ot", "--override-tensor", "-ncmoe", "--n-cpu-moe", "-ts", "--tensor-split",
              "-sm", "--split-mode", "-mg", "--main-gpu", "-fit", "--fit", "-fitt", "--fit-target", "-fitc",
              "--fit-ctx", "-dev", "--device"}
SWITCHES = {"--no-mmap", "--mlock", "--swa-full", "-kvu", "--kv-unified", "--no-kv-offload", "-nkvo", "-cmoe",
            "--cpu-moe"}


def _fit_args(args: list[str]) -> list[str]:
    out, i = [], 0
    while i < len(args):
        a = args[i]
        if a in SWITCHES:
            out.append(a)
        elif a in WITH_VALUE and i + 1 < len(args):
            out += [a, args[i + 1]]
            i += 1
        i += 1
    return out


def _value(args: list[str], *names: str) -> str | None:
    for n in names:
        if n in args:
            i = args.index(n)
            if i + 1 < len(args):
                return args[i + 1]
    return None


def measure(fit_exe: Path, args: list[str], env: dict | None) -> dict | None:
    """Prima proiezione di memoria (parametri dati, senza le modifiche del fit) del primo dispositivo GPU."""
    try:
        r = subprocess.run([str(fit_exe), *args, "-lv", "4"], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=TIMEOUT, cwd=str(fit_exe.parent), env=env,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return None
    rows = [m for m in BREAKDOWN.finditer(r.stdout + r.stderr) if not m.group("dev").lower().startswith("host")]
    if not rows:
        return None
    devs = {m.group("dev") for m in rows}
    m = rows[0]
    return {k: int(m.group(k)) for k in ("total", "free", "self", "model", "context", "compute")} | {"devices": len(devs)}


def resolve(cmd: list[str], meta: dict, env: dict | None = None, mmproj_on_gpu_mib: int = 0) -> tuple[list[str], str]:
    """Sostituisce `--moe-cache-mib auto` con una dimensione misurata (più --cpu-moe), oppure lo toglie.

    Restituisce il comando da avviare e una riga per il log che spiega la scelta.
    """
    if "--moe-cache-mib" not in cmd or _value(cmd, "--moe-cache-mib") != "auto":
        return cmd, ""
    i = cmd.index("--moe-cache-mib")
    base = cmd[:i] + cmd[i + 2:]

    def without(reason: str) -> tuple[list[str], str]:
        return base, f"[lumen] Cache expert automatica: non usata, {reason}."

    fit_exe = Path(cmd[0]).with_name("llama-fit-params" + Path(cmd[0]).suffix)
    if not fit_exe.exists():
        return without("questa versione di llama.cpp non ha llama-fit-params per misurare la VRAM")
    n_expert, n_used = int(meta.get("experts") or 0), int(meta.get("experts_used") or 0)
    if not n_expert or not n_used:
        return without("il modello non è MoE")
    fit_base = _fit_args(base[1:])
    try:
        margin = int(str(_value(base, "-fitt", "--fit-target") or DEFAULT_MARGIN).split(",")[0].split("/")[0])
    except ValueError:
        margin = DEFAULT_MARGIN
    cpu = measure(fit_exe, fit_base + ["--cpu-moe"], env)
    full = measure(fit_exe, fit_base, env)
    if not cpu or not full:
        return without("misura della VRAM non riuscita")
    if cpu["devices"] > 1:
        return without("con più GPU la dimensione va scelta a mano")
    experts = full["model"] - cpu["model"]
    if experts <= 0:
        return without("gli expert non occupano VRAM in questa configurazione")
    target = cpu["free"] - margin - mmproj_on_gpu_mib
    resident = (target - cpu["self"]) / experts
    if resident >= MAX_RESIDENT:
        return without(f"la divisione per layer tiene già in VRAM il {resident:.0%} degli expert, che è più veloce")
    minimum = 2 * experts * n_used // n_expert
    cache = target - cpu["self"]
    for _ in range(ATTEMPTS):
        if cache < minimum:
            return without(f"restano {max(cache, 0)} MiB di VRAM con tutti gli expert in RAM, sotto il minimo utile di "
                           f"{minimum} MiB (riduci il contesto o il batch per fare spazio)")
        check = measure(fit_exe, fit_base + ["--cpu-moe", "--moe-cache-mib", str(cache)], env)
        if not check:
            return without("verifica della VRAM non riuscita")
        over = check["self"] - target
        if over <= 0:
            return (base + ["--cpu-moe", "--moe-cache-mib", str(cache)],
                    f"[lumen] Cache expert automatica: {cache} MiB in VRAM, tutti gli expert in RAM "
                    f"(VRAM libera {cpu['free']} MiB, margine {margin} MiB, expert {experts} MiB).")
        cache -= over
    return without("la cache non rientra nella VRAM libera")
