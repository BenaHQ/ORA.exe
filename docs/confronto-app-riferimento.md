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
| Plugin (pacchetti di skill, MCP e comandi installabili insieme) | ✅ | Plugin |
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
| Worktree Git isolati per attività parallele | ✅ | Attività → Git → Crea worktree |
| Push, pull e pull request | ✅ | Attività → Git (PR tramite la pagina di GitHub o GitLab) |
| Commenti sul diff riga per riga | ❌ | — |

## Unsloth Studio (modelli locali)

| Funzione | Lumen | Dove |
|---|---|---|
| Catalogo GGUF locale con stima VRAM | ✅ | Modelli |
| Ricerca e download dall'hub Hugging Face | ✅ | Modelli, Download |
| Chat con modelli locali, parametri di sampling | ✅ | Chat, Impostazioni chat |
| Tuning dell'engine per modello e benchmark | ✅ | Engine e tuning |
| Confronto tra modelli | ✅ | Modelli → Confronta |
| Fine-tuning (LoRA/QLoRA) | ✅ | Fine-tuning (tramite la CLI di Unsloth Studio) |
| Preparazione dataset | 🟡 | Caricamento file e dataset di Hugging Face, senza editor |
| Esportazione in GGUF dopo l'addestramento | ✅ | Fine-tuning → Esporta |

## Lacune rimaste

1. **Editor dei dataset** (Unsloth Studio): oggi si carica un file pronto o si usa un dataset di Hugging Face.
2. **Commenti sul diff riga per riga** (Codex).
3. **Artifact HTML interattivi** a pannello (Cowork): c'è l'anteprima HTML dei file, non un pannello dedicato.