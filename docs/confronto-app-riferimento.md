# Lumen Studio e le app di riferimento

Confronto con Claude Cowork, Codex app e Unsloth Studio (stato al 7 dicembre 2026). ✅ presente, 🟡 parziale, ❌ assente.

## Cowork (lavoro su file e attività)

| Funzione | Lumen | Dove |
|---|---|---|
| Cartella di lavoro per chat e progetto | ✅ | Attività → File |
| Progetti con istruzioni, documenti e memoria | ✅ | Progetti |
| Ricerca locale per parole e somiglianza tra documenti e media | ✅ | Conoscenza, con EmbeddingGemma 2 e riferimenti da immagine, clip video o traccia audio |
| Skill (SKILL.md) richiamabili con / | ✅ | Skill, composer |
| Connettori MCP | ✅ | Tool e MCP |
| Attività pianificate | ✅ | Attività pianificate, `/pianifica` |
| Turni in background, coda, notifiche desktop | ✅ | Attività delle chat, Impostazioni → Chat |
| Piano con avanzamento e approvazione | ✅ | Modalità Piano, Attività → Avanzamento |
| Permessi (chiedi, intelligente, automatico, completo) | ✅ | Composer |
| Browser integrato | ✅ | Pannello Browser |
| Domande di chiarimento | ✅ | Schede di domanda in chat |
| Plugin (pacchetti di skill, MCP e comandi installabili insieme) | ✅ | Plugin |
| Anteprima di artifact HTML interattivi | ✅ | Pannello Anteprima (si apre da solo quando il modello crea HTML, SVG o Markdown) |

## Codex app (lavoro sul codice)

| Funzione | Lumen | Dove |
|---|---|---|
| Diff delle modifiche del modello | ✅ | Attività → Modifiche |
| Stato Git, diff, commit, cronologia | ✅ | Attività → Git |
| Annulla modifiche per file | ✅ | Attività → Git |
| Code review dal modello | ✅ | Attività → Git, `/revisione` |
| Revisione automatica delle modifiche | ✅ | Attività → Git → Revisione del modello → Automatica (modello locale, dopo ogni risposta che modifica file) |
| Revisione di tutto il ramo, come una PR | ✅ | Attività → Git → Revisione del modello → Ramo |
| Revisione pubblicata come commenti sulla PR di GitHub | ✅ | Revisione del ramo → Pubblica sulla PR (con GitHub CLI o `GH_TOKEN`) |
| Terminale integrato | ✅ | Ctrl+J, `/terminale` |
| Apri in editor e terminale esterni | ✅ | Apri in |
| Comandi / | ✅ | Composer |
| CLI Codex e Claude come motore | ✅ | Abbonamenti cloud |
| Rami della conversazione | ✅ | Crea ramo da qui |
| Worktree Git isolati per attività parallele | ✅ | Attività → Git → Crea worktree |
| Push, pull e pull request | ✅ | Attività → Git: PR creata direttamente con GitHub CLI o `GH_TOKEN`, altrimenti pagina di GitHub/GitLab già compilata |
| Commenti sul diff riga per riga | ✅ | Attività → Modifiche o Git, poi «Invia al modello» |
| Revisione delle pull request su GitHub | ✅ | Attività → Git → Rivedi pull request GitHub, con pubblicazione dei commenti selezionati |
| Esecuzione su un computer remoto | ✅ | Attività remote della chat, con una seconda istanza Lumen raggiungibile via SSH |

## Unsloth Studio (modelli locali)

| Funzione | Lumen | Dove |
|---|---|---|
| Catalogo GGUF locale con stima VRAM | ✅ | Modelli |
| Ricerca e download dall'hub Hugging Face | ✅ | Modelli, Download |
| Chat con modelli locali, parametri di sampling | ✅ | Chat, Impostazioni chat |
| Uso di modelli già serviti da altre applicazioni | ✅ | Connessioni API compatibili con OpenAI, Ollama nativo, Anthropic Messages e Gemini GenerateContent |
| Tuning dell'engine per modello e benchmark | ✅ | Engine e tuning |
| Confronto tra modelli | ✅ | Modelli → Confronta |
| Fine-tuning (LoRA/QLoRA) | ✅ | Fine-tuning (tramite la CLI di Unsloth Studio) |
| Preparazione dataset | ✅ | Fine-tuning → File sul PC → Nuovo o Modifica (editor degli esempi JSONL/JSON) |
| Generazione di esempi con un modello (Data Recipes) | ✅ | Editor del dataset → Genera (usa il modello locale caricato) |
| Esportazione in GGUF dopo l'addestramento | ✅ | Fine-tuning → Esporta |

## Lacune rimaste

1. **Ambienti cloud gestiti** (Codex): Lumen usa una seconda istanza configurata dall’utente per eseguire i turni su un computer remoto.
