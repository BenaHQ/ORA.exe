"""Regole della memoria: la skill «memoria» (modificabile dall'utente) o, se manca, le regole di base.

Le usano le proposte in background, gli strumenti di Lumen (memory_guide) e il server MCP delle CLI.
"""
from __future__ import annotations

import logging
import shutil
from pathlib import Path

from . import skills
from .config import load_settings, save_settings

SLUG = "memoria"
BUILTIN = Path(__file__).with_name("builtin_skills") / SLUG
log = logging.getLogger(__name__)

GUIDE = """## Come è fatta la memoria
- Un file Markdown per argomento, con in testa `name` e `description` (una riga che dice cosa contiene il file: serve all'indice).
- File nella radice: `profile.md` (chi è l'utente) e `preferences.md` (come vuole le risposte). Sono sempre nel prompt di ogni chat: tienili brevi, solo fatti validi ovunque.
- Categorie: `topics/` (argomenti generali: hardware, studi, interessi…), `areas/` (ambiti di vita o attività in corso: palestra, esami, viaggi…), `people/` (una persona per file), `projects/<progetto>/` (memoria di un progetto, con `index.md` che lo descrive in una riga).
- Contenuto: elenchi puntati di fatti brevi e concreti, con mese e anno quando un fatto può cambiare (es. "as of Dec 2026").
- Lingua: scrivi SEMPRE in inglese (nomi dei file, name, description e testo), anche se le informazioni arrivano in italiano. Nomi propri, titoli e citazioni restano come sono.

## Cosa salvare
- Sì: fatti stabili sull'utente, preferenze, decisioni prese, stato e scelte dei progetti, persone ricorrenti, strumenti e configurazioni che usa.
- No: chiacchiere, stati momentanei senza valore futuro, cose che l'utente ha solo ipotizzato, dettagli ovvi o già presenti.
- Mai, in nessun file: numeri di carte di pagamento, CVV, PIN, credenziali bancarie.

## Come integrare le nuove informazioni
- Prima cerca dove stanno già: se esiste un file sull'argomento, aggiungi lì (append) o correggi (replace); non creare doppioni.
- Se un'informazione nuova contraddice o aggiorna una vecchia, sostituisci la riga vecchia invece di aggiungerne un'altra.
- Crea un file nuovo solo per un argomento davvero nuovo, nella categoria giusta, con un nome di file breve in minuscolo-con-trattini.
- Se un progetto cambia in modo rilevante, aggiorna anche il suo `index.md`; aggiorna la description di un file se il contenuto cambia molto.
- Non inventare nulla e non spostare informazioni che non c'entrano. Se non serve cambiare niente, restituisci changes vuoto."""


def install() -> bool:
    """Copia la skill nella cartella delle skill alla prima occasione; se l'utente poi la elimina resta eliminata."""
    target = skills.SKILLS_DIR / SLUG
    if target.exists() or load_settings().get("memory_skill_installed"):
        return False
    try:
        shutil.copytree(BUILTIN, target)
    except OSError:
        log.warning("Skill della memoria non installata", exc_info=True)
        return False
    save_settings({"memory_skill_installed": True})
    return True


def text() -> str:
    skill = skills.get_enabled(SLUG, None)
    body = (skill or {}).get("body", "").strip()
    return body or GUIDE
