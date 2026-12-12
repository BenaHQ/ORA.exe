# Lumen Studio e le app di riferimento

Confronto con Claude Cowork (e ChatGPT Work per il lavoro d'ufficio), Codex app e Unsloth Studio (stato all'8 dicembre 2026). ✅ presente, 🟡 parziale, ❌ assente.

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
| Browser integrato | ✅ | Pannello Browser dal vivo (come «Browser use» di Unsloth): controllo manuale, Stop, approvazioni nel pannello, permessi per sito, screenshot, Richiedi modifiche, file allegati accanto alla chat |
| Domande di chiarimento | ✅ | Schede di domanda in chat |
| Plugin (pacchetti di skill, MCP e comandi installabili insieme) | ✅ | Plugin |
| Anteprima di artifact HTML interattivi | ✅ | Pannello Anteprima (si apre da solo quando il modello crea HTML, SVG o Markdown) |
| Creazione di documenti Word, fogli Excel e presentazioni PowerPoint | ✅ | Strumento File: `create_document`, `create_spreadsheet` (formule, totali, grafici), `create_presentation` (9 layout, 5 temi, note) |
| Grafici in presentazioni e relazioni, visibili in anteprima | ✅ | Layout `chart` di `create_presentation`/`edit_presentation` e blocco ```chart di `create_document`/`edit_document` (grafici nativi modificabili); l'anteprima disegna i grafici di Word, Excel e PowerPoint |
| Lettura di Excel e PowerPoint con valori calcolati | ✅ | `read_file`, allegati, Conoscenza |
| Anteprima dei file Office nell'app | ✅ | Pannello Anteprima, Attività → File |
| Esportazione in PDF e apertura nell'app di Office | ✅ | Pulsanti dell'anteprima, strumento `export_pdf` (richiede Microsoft Office) |
| Stile dell'ufficio (logo, colore, carattere, piè di pagina) | ✅ | Impostazioni → Documenti Office |
| Libreria dei file creati | ✅ | Documenti creati |
| Attività di esempio per iniziare | ✅ | Schermata iniziale della chat |
| Riordino di cartelle (sposta e rinomina senza sovrascrivere) | ✅ | Strumento `move_file` |
| Modifica di fogli Excel esistenti (righe, stati, totali, grafici) | ✅ | Strumento `edit_spreadsheet` |
| Evidenziazioni automatiche ed elenchi a discesa in Excel | ✅ | `edit_spreadsheet` con op `highlight` (formattazione condizionale: scadenze, soglie, duplicati, scale di colori, barre, riga intera, condizioni su altre colonne), `clear_highlights` e `dropdown`; l'anteprima mostra colori e regole come Excel |
| Riepiloghi e tabelle pivot con formule vive | ✅ | `edit_spreadsheet` con op `pivot`: foglio raggruppato per colonna con SOMMA.PIÙ.SE/CONTA.PIÙ.SE/MEDIA.PIÙ.SE, % sul totale e grafico; l'anteprima calcola anche queste formule |
| Modifica di documenti Word esistenti (sezioni, sostituzioni, aggiunte) | ✅ | Strumenti `edit_document` e `document_outline` |
| Modifiche come revisioni di Word (accetta/rifiuta) e commenti a margine | ✅ | `edit_document` con `track_changes` e l'operazione `comment`; i commenti esistenti si leggono e si vedono in anteprima |
| Confronto tra versioni con revisioni evidenziate | ✅ | Strumenti `compare_documents` (Word, PDF, testo) e `compare_spreadsheets` (Excel e CSV, celle cambiate evidenziate) |
| Modifica di presentazioni esistenti (testo, note, diapositive nuove nel tema del file) | ✅ | Strumento `edit_presentation` |
| Lavoro sui PDF (moduli, unione, divisione, pagine, numeri, filigrane, password) | ✅ | Strumenti `edit_pdf`, `combine_pdfs`, `split_pdf`, `pdf_form_fields`; attività di esempio PDF |
| Documenti da modello e stampa unione | ✅ | Strumenti `fill_template` e `template_fields` |
| Bozze email con allegati da rivedere e inviare | ✅ | Strumento `create_email_draft`, anteprima e Apri in Posta |
| Inviti di calendario per riunioni e scadenze | ✅ | Strumento `create_calendar_event` (.ics con partecipanti, link, promemoria e ricorrenze), anteprima e Apri in Calendario |
| Connettori a posta, calendario e archivi come in ChatGPT Work | ✅ | Connettori: Microsoft 365, Google Workspace, Notion, GitHub, cartelle del PC (server MCP configurati da un modulo, con accesso e stato) |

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

Fine-tuning, dataset e addestramento sono esclusi di proposito: Lumen è pensata per chi usa i modelli, non per chi li addestra.

## Lacune rimaste

1. **Ambienti cloud gestiti** (Codex): Lumen usa una seconda istanza configurata dall’utente per eseguire i turni su un computer remoto.
