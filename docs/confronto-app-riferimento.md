# Lumen Studio e le app di riferimento

Confronto con Claude Cowork, Codex app e Unsloth Studio (stato al 7 dicembre 2026). ✅ presente, 🟡 parziale, ❌ assente.

## Cowork (lavoro su file e attività)

| Funzione | Lumen | Dove |
|---|---|---|
| Cartella di lavoro per chat e progetto | ✅ | Attività → File |
| Progetti con istruzioni, documenti e memoria | ✅ | Progetti |
| Skill (SKILL.md) richiamabili con / | ✅ | Skill, composer |
| Connettori MCP | ✅ | Tool e MCP |
| Attività pianificate | ✅ | Attività pianificate, `/pianifica` |
| Turni in background, coda, notifiche desktop | ✅ | Attività delle chat, Impostazioni → Chat |
| Piano con avanzamento e approvazione | ✅ | Modalità Piano, Attività → Avanzamento |
| Permessi (chiedi, intelligente, automatico, completo) | ✅ | Composer |
| Browser integrato | ✅ | Pannello Browser |
| Domande di chiarimento | ✅ | Schede di domanda in chat |
| Plugin (pacchetti di skill, MCP e comandi installabili insieme) | ❌ | — |
| Anteprima di artifact HTML interattivi | 🟡 | Anteprima HTML nella scheda File |

## Codex app (lavoro sul codice)

| Funzione | Lumen | Dove |
|---|---|---|
| Diff delle modifiche del modello | ✅ | Attività → Modifiche |
| Stato Git, diff, commit, cronologia | ✅ | Attività → Git |
| Annulla modifiche per file | ✅ | Attività → Git |
| Code review dal modello | ✅ | Attività → Git, `/revisione` |
| Terminale integrato | ✅ | Ctrl+J, `/terminale` |
| Apri in editor e terminale esterni | ✅ | Apri in |
| Comandi / | ✅ | Composer |
| CLI Codex e Claude come motore | ✅ | Abbonamenti cloud |
| Rami della conversazione | ✅ | Crea ramo da qui |
| Worktree Git isolati per attività parallele | ❌ | — |
| Push e pull request | ❌ | — |
| Commenti sul diff riga per riga | ❌ | — |

## Unsloth Studio (modelli locali)

| Funzione | Lumen | Dove |
|---|---|---|
| Catalogo GGUF locale con stima VRAM | ✅ | Modelli |
| Ricerca e download dall'hub Hugging Face | ✅ | Modelli, Download |
| Chat con modelli locali, parametri di sampling | ✅ | Chat, Impostazioni chat |
| Tuning dell'engine per modello e benchmark | ✅ | Engine e tuning |
| Confronto tra modelli | ✅ | Modelli → Confronta |
| Fine-tuning (LoRA/QLoRA) | ❌ | — |
| Preparazione dataset | ❌ | — |
| Esportazione in GGUF dopo l'addestramento | ❌ | — |

## Lacune principali

1. **Fine-tuning** (Unsloth Studio). Richiede l'ambiente Python di Unsloth con CUDA. È la lacuna più grande ma anche la più costosa: va deciso se integrare Unsloth Studio, già installato, invece di replicarlo.
2. **Worktree per attività parallele** (Codex). Ogni chat potrebbe lavorare in un worktree del repository del progetto, con merge alla fine.
3. **Plugin** (Cowork). Un pacchetto installabile che unisce skill, server MCP e comandi.
4. **Push e pull request** (Codex). Richiede credenziali GitHub e va confermato dall'utente a ogni invio.
