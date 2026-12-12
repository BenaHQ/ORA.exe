# Lumen Studio

Un'app locale in stile Unsloth Studio (senza la parte di training) per usare modelli in locale con **llama.cpp**, **Strata** o **Extensa**, più gli abbonamenti Claude / ChatGPT / Gemini (via Antigravity) tramite le loro CLI ufficiali.

## L'app

Lumen Studio è un'app desktop Tauri: una shell in Rust (`desktop/src-tauri`) con la finestra WebView2, l'icona nella tray e il browser integrato, più il backend Python (`backend/`) che serve l'interfaccia React (`frontend/`) su 127.0.0.1. Non serve Chrome né Edge: WebView2 è un componente di Windows.

Chiudere la finestra non ferma l'app: il backend (e il modello caricato) restano attivi nella tray. Dall'icona: clic per riaprire la finestra, tasto destro per vedere il modello caricato, scaricarlo (libera la VRAM) o uscire.

### Installazione

Esegui `Lumen Studio_<versione>_x64-setup.exe`: installa l'app per l'utente corrente (senza permessi di amministratore) con il collegamento nel menu Start. Il setup contiene già tutto ciò che serve all'app (Python 3.12 con le sue librerie e l'interfaccia): niente da installare a parte, nessun servizio esterno. Al primo avvio, se sul PC non c'è llama.cpp, Lumen scarica da sé la build adatta all'hardware (CUDA con una GPU NVIDIA, Vulkan con AMD o Intel Arc, altrimenti CPU) e ne mostra l'avanzamento in Impostazioni → Engine; gli altri engine (Strata, Extensa, audio, immagini) si installano solo se li scegli tu. Il setup non è firmato: Windows SmartScreen può chiedere conferma ("Ulteriori informazioni" → "Esegui comunque").

Dove stanno i file dell'app installata:

| Cosa | Percorso |
|---|---|
| Programma | `%LOCALAPPDATA%\Lumen Studio` |
| Dati (chat, impostazioni, memoria, modelli scaricati) | `%LOCALAPPDATA%\studio.lumen.desktop\data` |
| llama.cpp scaricato da Lumen | `%LOCALAPPDATA%\studio.lumen.desktop\data\engines\llamacpp` |
| Log | `%LOCALAPPDATA%\studio.lumen.desktop\logs` (`shell.log` con le fasi di avvio, `server.log`) |

Il disinstallatore chiede se eliminare anche i dati. Per portare i dati di un'installazione dal repo, chiudi Lumen e copia il contenuto di `<repo>\data` in `%LOCALAPPDATA%\studio.lumen.desktop\data`.

### Creare l'installer

Servono Rust (`winget install Rustlang.Rustup`), i Visual Studio Build Tools con "Sviluppo desktop C++", Node.js e uv.

```powershell
npm --prefix desktop install
npm --prefix desktop run build
```

Il comando (`desktop/scripts/prepare-bundle.ps1`) compila l'interfaccia, prepara in `desktop\build\runtime` un Python 3.12 autonomo con le librerie del backend alle versioni di `backend/uv.lock` (lo rifà solo se cambiano) e produce `desktop\src-tauri\target\release\bundle\nsis\Lumen Studio_<versione>_x64-setup.exe` (circa 80 MB).

### Sviluppo dal repo

```powershell
.\start.ps1
```

Allinea l'ambiente Python (`uv sync`), compila l'interfaccia e la shell se mancano e apre l'app. In questa modalità i dati stanno in `<repo>\data` e il venv in `%LOCALAPPDATA%\LumenStudio\venv`. Opzioni:

- `-Rebuild` ricompila interfaccia e shell
- `-NoBrowser` avvia solo il server su http://127.0.0.1:8890, senza finestra (debug)

Per fermare tutto (app ed engine) da terminale, sia dal repo sia installata:

```powershell
.\stop.ps1
```

## Cosa c'è

| Sezione | Cosa fa |
|---|---|
| **Chat** | Streaming, ragionamento comprimibile con livello di effort (per i modelli locali i livelli sono letti dal chat template; per Claude, Codex e Antigravity si sceglie modello ed effort dal selettore), immagini (modelli con mmproj), statistiche tok/s, modifica/rigenera, compattazione del contesto automatica e manuale |
| **Modelli** | I tuoi GGUF (cache Hugging Face, `data/models` e le cartelle aggiunte in Impostazioni) con stima "sta in GPU / GPU+RAM"; ricerca e download dall'hub HF con proiettore visione |
| **Engine e tuning** | Una pagina per modello: scegli l'engine (llama.cpp o Strata) e regoli i parametri raggruppati (contesto, KV cache, MoE/offload, batch, ragionamento, visione, speculative decoding, RoPE, avanzate). Comando generato visibile, log in tempo reale, benchmark con storico. Le impostazioni restano salvate per modello e per engine |
| **Conoscenza** | Indice locale globale o per progetto. Ricerca per parole e significato su documenti, immagini, audio e video con EmbeddingGemma 2 |
| **Memoria** | Fatti che il modello salva e ritrova tra le chat |
| **Skill** | Formato SKILL.md (compatibile con Claude Code, importabili) |
| **Anteprima** | Pagine HTML, SVG e Markdown create dal modello in un pannello accanto alla chat, in un iframe isolato, con vista codice e apertura in una finestra a parte |
| **Plugin** | Pacchetti di skill, comandi / e server MCP nel formato di Claude Code e Cowork: da ZIP, da cartella o dai plugin di Claude già presenti sul PC. I server MCP arrivano spenti |
| **Tool e MCP** | Ricerca web, lettura pagine, file e Python in una cartella di lavoro, browser integrato, server MCP (stesso JSON di Claude Desktop) |
| **Progetti** | Istruzioni, documenti e cartella di lavoro condivisi dalle chat del progetto |
| **Connettori** | Posta, calendario e archivi pronti da collegare: Microsoft 365 (Outlook, calendario, OneDrive, con accesso tramite codice Microsoft), Google Workspace (Gmail, Calendar, Drive, Documenti, Fogli), Notion, GitHub e cartelle del PC. Lumen scrive la configurazione MCP, mostra lo stato e permette di attivare, modificare o rimuovere ogni connettore; la modalità solo lettura è attiva per impostazione predefinita |
| **Documenti creati** | Libreria di tutti i file prodotti nelle chat (Word, Excel, PowerPoint, PDF, email, pagine, immagini) con filtro per tipo, ricerca, anteprima e collegamento alla chat d'origine |

### Documenti Office

Con lo strumento **File** attivo il modello consegna file veri invece di incollare il testo in chat:

- `create_document` crea un documento Word da Markdown, con titoli, elenchi, tabelle, citazioni, immagini e interruzioni di pagina (`<!-- pagebreak -->`).
- `create_spreadsheet` crea un foglio Excel con più fogli, intestazioni, filtri, riga dei totali, formati numerici, larghezze delle colonne e grafici (colonne, barre, linee, torta). Numeri, percentuali, importi in euro e date all'italiana diventano valori veri.
- `create_presentation` crea una presentazione PowerPoint 16:9 con diapositive di titolo, sezione, contenuto, due colonne, tabella, immagine, grafico, citazione, numeri chiave e chiusura, con note del relatore e cinque temi. Il layout `chart` inserisce un grafico vero di PowerPoint (colonne, barre, linee, aree, torta, anello, colonne impilate), modificabile e con i dati incorporati, nei colori del tema; si può aggiungere anche a una presentazione esistente con `edit_presentation`. Anche nei documenti Word un blocco ```chart inserisce un grafico vero di Word, sia in `create_document` sia in `edit_document`. L'anteprima disegna i grafici di Word, PowerPoint ed Excel invece di rimandare all'app di Office.
- `export_pdf` converte Word, Excel o PowerPoint in PDF con Microsoft Office, se installato.
- `edit_spreadsheet` modifica un Excel esistente senza ricrearlo: celle, nuove righe (inserite sopra la riga Totale, con totali, filtro e grafici che si allargano), aggiornamento o eliminazione delle righe che corrispondono a un valore, nuovi fogli, formati e larghezze. Le formule si spostano come in Excel. Con `destination` salva una copia. L'operazione `pivot` crea un foglio di riepilogo (tabella pivot) raggruppato per una colonna — totale, conteggio, media, massimo o minimo, % sul totale, primi N, grafico — con formule SOMMA.PIÙ.SE/CONTA.PIÙ.SE collegate ai dati, che restano giuste quando i dati cambiano. L'operazione `highlight` aggiunge formattazione condizionale (scadenze passate o vicine, soglie, testo, duplicati, primi N, scale di colori, barre, anche sulla riga intera e con condizioni su altre colonne) e il risultato elenca le righe evidenziate oggi; `dropdown` aggiunge elenchi a discesa o limiti a numeri e date. Regole e elenchi seguono le righe aggiunte o eliminate, e l'anteprima mostra i colori delle celle e delle regole.
- `edit_document` modifica un Word esistente conservando stili e impaginazione: sostituisce testo (anche spezzato tra stili diversi, in tabelle e intestazioni), aggiunge contenuti dopo un paragrafo o in fondo a una sezione, riscrive una sezione intera, aggiunge in fondo ed elimina paragrafi. `document_outline` mostra i titoli delle sezioni.
- `edit_presentation` modifica un PowerPoint esistente: sostituisce testo, riscrive titolo e punti di una diapositiva, aggiorna le note, aggiunge (nello stesso tema o layout del file), sposta ed elimina diapositive, rinumerando i contatori «n / totale».
- `create_calendar_event` prepara inviti di calendario `.ics` (orari in ora italiana, partecipanti, link della videochiamata, promemoria, ricorrenze, eventi di più giorni) da aprire in Outlook o nel calendario, con anteprima nell'app; come per le email, Lumen non invia nulla.
- `compare_spreadsheets` confronta due versioni di un Excel o CSV abbinando le righe per una colonna chiave (scelta da sola se non indicata): righe aggiunte, eliminate e celle cambiate con la differenza, in un Excel con riepilogo e la nuova versione evidenziata (il commento mostra il valore precedente).
- `edit_pdf`, `combine_pdfs`, `split_pdf` e `pdf_form_fields` lavorano sui PDF senza programmi esterni: compilano moduli (anche resi non modificabili), uniscono, dividono, estraggono, ruotano e riordinano pagine, aggiungono numeri di pagina, filigrane e timbri, e proteggono con password AES-256.
- Con `track_changes` `edit_document` registra le modifiche come revisioni vere di Word (barrato e sottolineato con autore, da accettare o rifiutare in Word) e lascia attive le Revisioni; l'operazione ``comment`` aggiunge commenti a margine. Anteprima e lettura dei documenti mostrano il testo revisionato e i commenti esistenti.
- `compare_documents` confronta due versioni (Word, PDF o testo) e crea un Word con le revisioni evidenziate: aggiunte sottolineate in blu, eliminazioni barrate in rosso, con l'elenco delle modifiche nella risposta.
- `fill_template` compila un modello Word, PowerPoint o Excel con segnaposto `{{campo}}` (anche spezzati tra stili diversi, nelle tabelle e nelle intestazioni). Funziona anche in serie, come la stampa unione: un documento per ogni riga di un elenco o di un file `.xlsx`/`.csv`, con nomi come `Lettera {{Cliente}}.docx`. `template_fields` elenca i campi di un modello.
- `create_email_draft` prepara una bozza `.eml` con destinatari, testo formattato e allegati della cartella di lavoro. Si apre in Outlook o nell'app di posta predefinita per essere rivista e inviata: Lumen non invia nulla.
- `move_file` sposta o rinomina un file senza mai sovrascrivere, utile per riordinare cartelle.

`read_file` legge anche Excel e PowerPoint, con i valori calcolati delle formule. I file Office si vedono in anteprima nei pannelli **Anteprima** e **Attività → File**, con i pulsanti per aprirli nell'app di Office, esportarli in PDF o mostrarli nella cartella.

In **Impostazioni → Documenti Office** scegli lo stile dell'ufficio: nome dell'azienda, colore principale, carattere, tema delle presentazioni, piè di pagina e logo. Lumen li applica a tutti i documenti creati.

Nella schermata iniziale della chat, le **attività di esempio** (Documenti, Excel e dati, Presentazioni, Ricerca, Organizza, Codice) preparano il messaggio e attivano gli strumenti giusti; il primo segnaposto tra parentesi quadre resta selezionato per essere sostituito subito.

In **Modelli → Confronta** puoi inviare lo stesso prompt a due, tre o quattro modelli locali o API. Scegli una prova per un controllo rapido o tre per confrontare le mediane. Lumen conserva risposte, tempi, conteggi disponibili ed errori nella cronologia del confronto.

Con **Utilizzo degli strumenti**, gli stessi modelli ricevono tre casi in italiano. Le prove misurano la scelta dello strumento, due chiamate in sequenza e la capacità di rispondere quando i dati sono già nel prompt. I risultati mostrano gli argomenti, i dati restituiti e l’esito di ogni caso. **Riusa casi e modelli** ripete le stesse varianti. Le chiamate usano dati sintetici e passano dagli stessi adattatori di streaming della chat.

Ogni nuova prova conserva le impostazioni di confronto e i valori principali di avvio del motore. Con **Riusa prompt e modelli** prepari una nuova esecuzione. Con **Confronto di riferimento** affianchi due esecuzioni con lo stesso prompt e vedi le differenze di configurazione e tempi per i modelli in comune.

In **Engine e tuning → Verifica piano di avvio** puoi leggere il piano di Strata per i valori nel pannello, compresi MTP, contesto, visione, riserva VRAM e file richiesti. Per la riserva VRAM, lascia il campo vuoto per usare il valore di Strata oppure inserisci `0` per chiedere esplicitamente zero MiB.

In **Modelli**, i GGUF numerati compaiono come un’unica voce. Il catalogo conta le parti con lo stesso nome e lo stesso totale e indica quelle mancanti prima del caricamento. Per le immagini cerca il proiettore associato nella cartella del modello o nella radice del suo snapshot Hugging Face. Se l’abbinamento è ambiguo puoi impostare il file in **Engine e tuning**.

In **Download** puoi mettere in pausa un trasferimento e riprenderlo anche dopo aver riavviato Lumen. Ogni trasferimento resta legato alla revisione Hugging Face da cui è iniziato. Lumen conserva le sottocartelle dello snapshot e aggiunge al catalogo ogni file dopo il controllo della dimensione e, quando disponibile, dell’impronta pubblicata dall’hub.

Con **MOSS Transcribe** e **audio.cpp** installati, **Modelli → Trascrivi** restituisce il testo con tempi e parlanti quando disponibili. Puoi anche allegare un file audio in chat o chiedere all’assistente di leggerlo dalla cartella di lavoro. La conversione e la trascrizione avvengono sul PC. Il modello scelto per la chat riceve il testo trascritto. Nei progetti con permessi attivi l’assistente legge soltanto i file autorizzati.

Con **Qwen Image 2.1**, encoder di testo e VAE già nel catalogo, **Modelli → Genera** produce un PNG con stable-diffusion.cpp. Puoi scegliere dimensioni, passaggi e seed. In chat, **Strumenti → Immagini locali** permette al modello di generare un PNG nella cartella di lavoro. La dimensione predefinita in chat è 256×256 per ridurre la pressione sulla VRAM. Le regole di scrittura del progetto si applicano anche al PNG generato e i file esistenti vengono conservati.

### Permessi

Le modalità **Chiedi**, **Intelligente**, **Automatico** e **Accesso completo** determinano le richieste di conferma. Puoi scegliere eccezioni per i singoli tool. Durante la chat la richiesta appare nella conversazione.

Il browser integrato funziona come «Browser use» di Unsloth Studio. Si attiva dal menu **Strumenti** del compositore, dove compare il chip **Browser**, e richiede un modello che usi gli strumenti.

- **Browser vero**: come il WebView2 di Unsloth è un Chrome/Edge reale, non headless, con la finestra fuori schermo, e si usa dal pannello. Dalla barra si può scrivere un indirizzo o una ricerca (DuckDuckGo). Se un sito chiede una verifica anti-bot, il pannello lo segnala: la completi tu e il modello prosegue.
- **Ricerca dell'agente**: `web_search` interroga motori espliciti a due livelli (Wikipedia, Brave, DuckDuckGo, Mojeek, Startpage, poi Grokipedia e Yahoo) e in ultima istanza l'API di Wikipedia. Non serve una chiave; la chiave Brave resta facoltativa.
- **Vista dal vivo**: il pannello accanto alla chat mostra in diretta cosa fa il modello. Puoi cliccare, scorrere e scrivere direttamente nella pagina.
- **Stop**: con **Stop** fermi il modello, completi tu un passaggio (per esempio un accesso o un pagamento) e poi gli chiedi di continuare.
- **Approvazioni**: accessi, invii di moduli, acquisti ed eliminazioni chiedono conferma nel pannello con Consenti / Nega. Una richiesta senza risposta scade dopo 2 minuti.
- **Screenshot**: con `browser_screenshot` i modelli con visione vedono la pagina. Gli altri lavorano su testo ed elementi numerati.
- **Richiedi modifiche**: trascini un riquadro sulla pagina e la parte selezionata arriva nel compositore come citazione con immagine. Funziona anche sui file allegati aperti nel pannello (PDF, Word, Excel, PowerPoint, testi, immagini).
- **Permessi** (Estensioni → Tool e MCP → Browser): navigazione con eccezioni per sito, azioni, download, clic senza etichetta, cronologia e script.
- **Limiti**: il browser apre solo siti pubblici http/https, mai localhost, rete privata o `file://`. Usa un profilo separato dal tuo Chrome e una sola scheda. Password, dati di pagamento e caricamenti di file li inserisci tu.
- **Accesso completo** salta le conferme. Siti e download bloccati restano bloccati e gli script chiedono sempre.

In **Modifica progetto → Applica permessi cartella** puoi scegliere l’accesso predefinito dell’assistente e aggiungere eccezioni per le sottocartelle. Vince la regola del percorso più specifico. Le regole valgono anche per le citazioni `@file` e la copia delle risorse delle skill. Per allegare file, consenti la lettura di `allegati`.

La modalità usa modelli locali o API. Per il progetto disattiva le CLI, Python, il browser integrato per l’assistente e le chiamate MCP, che usano permessi propri. Le azioni dirette dell’utente nella scheda File e i contenuti già presenti nella cronologia restano accessibili.

Lo strumento **Eliminazione file** chiede conferma per ogni file anche con **Accesso completo**. Se il file cambia durante l’attesa, serve una nuova conferma. La scheda **Attività → Modifiche** conserva il ripristino quando è disponibile una copia del file. Nella scheda **Git**, **Revisione del modello** fa rivedere al modello locale le modifiche non registrate e mostra le segnalazioni per gravità; con **Automatica** la revisione parte da sola dopo ogni risposta che modifica file. Scegliendo **Ramo** invece di **Modifiche**, il modello rivede tutto il lavoro del ramo rispetto a main (commit compresi), come in una pull request. Su GitHub, **Pubblica sulla PR** la invia come revisione con commenti sulle righe della pull request aperta del ramo (dopo una conferma). Ogni segnalazione si può aggiungere ai commenti da inviare al modello. Passando il mouse su una riga del confronto (in **Modifiche** o **Git**) puoi lasciare un commento; i commenti si inviano al modello tutti insieme con **Invia al modello**, come in una revisione.

### Turni in background

Puoi cambiare chat, ricaricare la pagina o chiudere la finestra mentre un turno è attivo. Quando riapri la chat, ritrovi la risposta in corso, le richieste di approvazione e i messaggi in coda. **Interrompi** ferma il turno corrente. I messaggi in coda partono in ordine quando quel turno termina.

Il compositore salva le bozze di testo, immagini e file nel browser, separandole per chat e per nuovo messaggio di progetto. Puoi cambiare pagina e ritrovarle riaprendo Lumen con lo stesso profilo del browser. I file vengono caricati nella chat all’invio. Se due finestre modificano la stessa bozza, Lumen conserva una copia recuperabile.

Fai clic sul conteggio accanto al campo di composizione per vedere l’ordine dei messaggi in coda, modificarne il testo o rimuoverli prima che partano.

Da **Attività delle chat** nella barra laterale vedi i turni in corso, i messaggi in coda e le chat che attendono una risposta o un’approvazione. Seleziona una voce per aprire la chat e intervenire.

I modelli locali e API con supporto agli strumenti possono chiedere chiarimenti nella scheda **Domande del modello**. Scegli un’opzione, scrivi una risposta libera o salta la richiesta per far proseguire il turno. Le risposte inviate entrano nella cronologia.

Dopo un riavvio del backend, **Richieste recuperate** mostra i messaggi rimasti in coda e i turni interrotti, con la bozza della risposta quando disponibile. Con **Invia** o **Riprendi** scegli cosa eseguire con il modello selezionato. Lumen continua dalla cronologia salvata e chiede una nuova approvazione quando lo prevedono i permessi della chat.

### Attività remote via SSH

Da una chat aperta, usa **Attività remote** oppure `/remoto`. Puoi anche partire da un piano già preparato con **Esegui sul remoto** e rivedere il testo prima di inviarlo. Il collegamento richiede una seconda istanza Lumen compatibile, in ascolto su `127.0.0.1` sul computer remoto, e una configurazione OpenSSH con accesso a chiave e host già verificato.

Indica utente e host, oppure un alias di OpenSSH, e la porta dell’app sul computer remoto (di solito 8890). Scegli un modello locale o API disponibile sul remoto e seleziona un progetto remoto oppure una cartella dedicata all’attività. Lumen invia il testo della richiesta. Il turno usa i documenti, gli strumenti e i permessi dell’istanza remota. I file elaborati restano sul remoto.

La chat conserva il riferimento al turno. Quando riapri **Attività remote** puoi controllare lo stato, rispondere alle domande e alle richieste di autorizzazione, interrompere l’esecuzione o copiare la risposta. Il computer remoto continua a lavorare quando chiudi l’app locale. Se un invio perde la connessione, **Verifica e avvia** riusa lo stesso identificativo.

Al termine, **Esamina file** apre il confronto dell’ultima modifica registrata per ogni file. Puoi scaricare la versione registrata o importarla in `allegati/remoto-…` nella chat locale. L’importazione usa i permessi della cartella locale e conserva le copie già esistenti. L’archivio conserva fino a 16 MiB per file e 32 MiB per turno, compresi i file binari.

### Attività pianificate

In **Attività pianificate** puoi far partire un prompt da solo: ogni giorno o in giorni scelti a un orario, a intervalli regolari o una sola volta. Per ogni attività scegli modello (locale, API o CLI), permessi e progetto. A ogni esecuzione Lumen apre una nuova chat con il risultato, contrassegnata dal nome dell'attività; le richieste di approvazione compaiono in **Attività delle chat**. **Esegui ora** avvia subito l'attività.

Lumen deve essere in esecuzione, anche solo nella tray. Se era chiuso all'orario previsto, l'esecuzione persa parte una sola volta alla riapertura.

### Git nella cartella di lavoro

Nel pannello **Avanzamento, file e modifiche → Git** vedi il ramo, i file modificati o nuovi con il loro diff e gli ultimi commit della cartella di lavoro. Puoi inizializzare un repository e registrare tutte le modifiche con un messaggio (Ctrl+Invio). Se Git non ha un'identità configurata, i commit risultano di "Lumen Studio". Per le chat senza progetto il repository resta nella cartella della chat. **Chiedi una revisione** invia al modello della chat il diff delle modifiche non registrate, con la richiesta di una code review che non tocchi i file. Aprendo un file modificato, **Annulla modifiche** lo riporta all'ultimo commit; un file nuovo finisce nel Cestino di Windows, da cui puoi recuperarlo.

Se il repository ha un remoto, la stessa scheda mostra il ramo seguito. **Controlla** fa un fetch, **Pull** applica i commit nuovi solo in avanti, **Push** (o **Pubblica ramo**) invia i commit dopo una conferma. Lumen usa le credenziali Git già configurate sul PC. Con un remoto GitHub o GitLab, **Pull request** propone titolo e descrizione presi dai commit del ramo. Su GitHub la crea direttamente (anche come bozza) se sul PC c'è [GitHub CLI](https://cli.github.com) collegata con `gh auth login` o la variabile `GH_TOKEN`; altrimenti apre la pagina di GitHub o GitLab già compilata.

Nelle chat di un progetto la cui cartella è un repository Git, **Crea worktree** fa lavorare la chat su un ramo `lumen/…` in una cartella separata (`data/worktrees`), partendo dall'ultimo commit del progetto. Il modello, il terminale e la scheda File usano il worktree. La cartella del progetto resta com'è, così più chat possono lavorare in parallelo. Dopo il commit, **Unisci** porta il ramo nel ramo attivo del progetto. In caso di conflitto l'unione viene annullata e la cartella resta intatta. **Rimuovi** elimina il worktree ma conserva il ramo. Anche eliminando la chat il ramo resta, e un worktree con modifiche non registrate non viene cancellato.

Con **Git → Rivedi pull request GitHub**, incolla l’indirizzo di una pull request di un remoto del repository. Lumen usa il modello locale già caricato per rivedere le patch testuali e mostra quanti file ha analizzato. La revisione resta nella chat. Per pubblicare, seleziona i commenti sulle righe aggiunte e conferma con **Pubblica su GitHub**. La pubblicazione usa GitHub CLI oppure `GH_TOKEN` e richiede il permesso di scrittura sulle pull request. Se cambiano i commit della pull request serve una nuova revisione.

### Terminale e app esterne

**Ctrl+J** (o l'icona del terminale nella barra della chat) apre un terminale PowerShell nella cartella di lavoro della chat. I comandi li esegui tu e il modello non li vede; la cartella corrente resta tra un comando e l'altro. Frecce su e giù richiamano i comandi precedenti, Ctrl+C interrompe quello in corso e Ctrl+L pulisce lo schermo.

Dal pulsante **Apri in** puoi aprire la stessa cartella in Esplora file, Windows Terminal o negli editor installati (VS Code, Cursor, Windsurf).

In **Impostazioni → Chat → Notifiche di sistema** puoi ricevere un avviso quando un turno in background termina o aspetta un'approvazione.

### Comandi /

Scrivendo **/** all'inizio del messaggio compaiono i comandi della chat e le skill. `/nuova`, `/piano`, `/compatta`, `/terminale`, `/file`, `/git`, `/versioni` ed `/esporta` aprono la funzione corrispondente. `/revisione [su cosa concentrarsi]` chiede al modello una code review delle modifiche Git non registrate. `/pianifica [richiesta]` crea un'attività pianificata con quel testo. Se una skill ha lo stesso nome di un comando, vale la skill.

### Ricerca nelle conversazioni

Con **Ctrl+K** cerca nei titoli e nel testo di messaggi, risposte, chiarimenti e risultati degli strumenti. I risultati testuali mostrano un estratto e aprono il messaggio, anche se il suo contesto è stato compattato. Dalla ricerca rapida puoi restringere i risultati alla chat aperta.

### Modalità Piano

Attiva **Piano** nel composer con un modello locale o API. Gli strumenti attivi possono consultare file, documenti, memoria e fonti web pubbliche. Il modello può preparare una proposta e aggiornare l’avanzamento della consultazione nel pannello Attività.

Con **Rivedi ed esegui il piano** puoi leggere la proposta e avviare un nuovo turno con il modello selezionato. L’esecuzione riceve il testo confermato e usa i permessi correnti. Per aggiornare una proposta, invia un altro messaggio in modalità Piano.

### Modelli locali nelle chat

Nel selettore **Modelli locali** scegli l’engine e il modello. Quando invii il messaggio, Lumen usa il profilo di **Engine e tuning** e carica il modello se serve. Un turno che richiede un altro modello aspetta che l’engine si liberi. La chat ricorda l’ultimo modello usato, anche quando nel frattempo ne hai caricato un altro.

Puoi passare a un modello API o CLI nella stessa conversazione. Il modello scelto riceve la cronologia della chat secondo le capacità della connessione.

Al cambio di modello, i risultati degli strumenti precedenti arrivano con lo strumento che li ha prodotti, l’esito e le fonti salvate, quando disponibili. **Gestisci contesto** mostra da quale modello arriva il contesto e quanti risultati sono stati inclusi come riferimenti.

### Rami della conversazione

Usa **Crea ramo da qui** su un messaggio per aprire una nuova chat con la storia fino a quel punto. Dal menu della chat puoi copiare l’intera conversazione. Nel ramo puoi scegliere un altro modello e tornare alla chat di origine dal collegamento sotto il selettore.

Le chat di progetto condividono la cartella di lavoro. Per una chat autonoma puoi copiare i file correnti in una cartella separata. La copia riflette lo stato attuale dei file e usa le esclusioni della vista File.

### Contesto della conversazione

Da **Impostazioni chat → Gestisci contesto** puoi leggere il riassunto attivo, scegliere un modello locale o API per compattare e ripristinare il contesto integrale. Lumen conserva i messaggi originali e include nella compattazione il testo degli allegati e i risultati degli strumenti. Dopo il ripristino continua a valere la soglia di compattazione automatica.

L’icona del contesto accanto al campo di scrittura apre lo stesso pannello. Per i modelli locali e API vedi il conteggio in ingresso e in uscita quando il modello li comunica e la stima per componente preparata da Lumen. Se cambi modello, il pannello mostra la nuova finestra disponibile accanto ai dati della richiesta precedente. Per le CLI mostra i caratteri del testo preparato da Lumen e se la sessione è stata ripresa.

Quando una CLI deve aprire una nuova sessione, riceve il riassunto e la cronologia ancora attiva, inclusi i risultati degli strumenti. Se il contesto supera il limite di invio di Lumen, il pannello **Gestisci contesto** permette di compattarlo prima di riprovare.

### Revisione delle modifiche ai file

In **Avanzamento, file e modifiche → Modifiche** puoi aprire il diff di un file. **Annulla ultima modifica** mostra il cambiamento da annullare prima della conferma. Lumen può ripristinare i file modificati o eliminati e rimuovere quelli creati, quando ha potuto registrare le versioni necessarie. Se il file è cambiato dopo l’ultima modifica registrata, l’operazione si ferma.

Le versioni utilizzabili per il ripristino vengono salvate per i nuovi turni e per file fino a 256 KiB, entro il budget di acquisizione della cartella. I diff delle chat precedenti restano consultabili.

### Memoria e skill nei progetti

In **Modifica progetto → File di istruzioni** puoi scegliere `AGENTS.md` o `CLAUDE.md` dalla radice della cartella. Lumen legge il file all’inizio di ogni turno, secondo i permessi di lettura del progetto, e lo aggiunge alle istruzioni scritte nell’app. Dalla pagina del progetto puoi aprire l’anteprima. Il limite è 16 KiB di testo UTF-8.

La pagina **Memoria** permette di assegnare un ricordo a un progetto, dargli priorità e risalire alla chat che lo ha salvato. Nelle chat di progetto il modello cerca nei ricordi globali e in quelli del progetto. Quando salva un ricordo, l'ambito predefinito è il progetto della chat. Puoi disattivare il richiamo nelle impostazioni della singola chat.

In **Skill** puoi importare pacchetti da `~/.claude/skills`, `~/.agents/skills` o dalla cartella skill di Codex e visualizzare i file inclusi. Nelle impostazioni di un progetto puoi scegliere quali skill rendere disponibili. Con i modelli che usano gli strumenti di Lumen, una skill caricata può leggere le sue risorse testuali o copiarne una nella cartella di lavoro, secondo i permessi della chat.

**Importa pacchetto** accetta uno ZIP, un file `.skill` o un singolo `SKILL.md`. Ogni archivio installa una skill e conserva i file contenuti nella cartella del manifest. Se l’identificativo è già presente, puoi sceglierne un altro. **Esporta ZIP** scarica il manifest originale e le risorse della skill.

### Ricerca web e fonti

In **Conoscenza**, scegli **Immagine di riferimento** per cercare per somiglianza con EmbeddingGemma 2. Il filtro del tipo di contenuto vale anche per le ricerche testuali. L’immagine usata come domanda viene elaborata sul PC e la raccolta conserva i documenti aggiunti tramite il caricamento. Il riepilogo sopra i risultati mostra il metodo effettivo e segnala quando l’indice non è disponibile per il filtro scelto.

Con **Clip audio o video di riferimento** puoi partire da un file fino a 64 MiB e scegliere l’intervallo da confrontare. Per i video puoi usare le immagini (fino a 12 secondi) oppure la traccia audio (fino a 20 secondi, come per i file audio). Il confronto avviene localmente e il file di riferimento viene rimosso dopo l’estrazione della clip.

Il pannello **Fonti** raccoglie i risultati web e i passaggi consultati nei documenti. Le citazioni ai documenti aprono l’estratto salvato nella chat. Per i PDF indicizzati per pagina puoi aprire anche l’originale alla pagina corrispondente. In **Conoscenza**, **Aggiorna indice** verifica il contenuto dei documenti già caricati prima di indicizzarli per pagina.

Su Windows, Lumen usa l’OCR locale sulle pagine PDF prive di testo incorporato. Le pagine riconosciute sono contrassegnate con **OCR** in ricerca e nelle fonti della chat. Il riconoscimento usa le lingue OCR installate in Windows e dà precedenza alle preferenze del profilo. Se alcune pagine non vengono elaborate, **Aggiorna indice** ripete il riconoscimento dal PDF archiviato.

Lo stesso OCR legge i PDF allegati o citati in chat e i PDF aperti dall’assistente nella cartella di lavoro. Clicca sul nome dell’allegato nel messaggio per sfogliare il testo pagina per pagina. Con lo strumento **File** attivo puoi chiedere anche al modello di leggere una singola pagina. Nei progetti con permessi attivi la lettura dell’assistente avviene solo per i percorsi autorizzati.

Per gli allegati lunghi, Lumen indicizza il testo completo nella chat e passa al modello gli estratti pertinenti alla richiesta, entro lo spazio stimato disponibile. Puoi chiedere un altro passaggio in un turno successivo o indicare il nome del file e la pagina. L’archivio segue la versione della conversazione e può essere consultato anche dopo una compattazione.

Le citazioni dei file della chat aprono l’estratto salvato, con il numero di pagina e l’indicazione OCR quando disponibili. **Apri pagina del PDF** verifica che il file corrisponda alla versione citata prima di mostrare l’anteprima.

In **Impostazioni → Ricerca web** puoi scegliere regione, numero di risultati e motore. DDGS è il motore predefinito. Per Brave Search API indica il nome della variabile d'ambiente che contiene la chiave e avvia Lumen con la variabile già disponibile.

Il lettore web segue fino a cinque reindirizzamenti e legge risposte fino a 8 MB. In modalità **Chiedi**, aprire un indirizzo locale con il lettore richiede conferma.

## Connessioni API

In **Impostazioni → Connessioni API**, scegli il tipo di connessione. Per un server compatibile con OpenAI, usa l'URL di base del server, ad esempio `http://127.0.0.1:1234/v1`. Per Anthropic Messages e Gemini GenerateContent Lumen propone gli indirizzi ufficiali. Inserisci l'ID del modello oppure importalo dal catalogo restituito dal server. I modelli salvati appaiono in **Modelli via API** nel selettore della chat.

Se il server richiede una chiave, indica il **nome** della variabile d'ambiente e avvia Lumen con la variabile già disponibile. Esempi comuni sono `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` e `GEMINI_API_KEY`. Lumen salva il nome della variabile e legge il valore a ogni connessione. Per un server remoto con autenticazione, usa HTTPS.

Le connessioni API usano lo streaming per le risposte testuali. In **Impostazioni per modello** puoi modificare finestra di contesto, budget di generazione, immagini e strumenti senza cambiare i predefiniti per gli altri modelli. Un campo numerico vuoto eredita la connessione. Per un server compatibile con OpenAI puoi scegliere il parametro usato per il budget.

Il catalogo mostra i dati dichiarati quando disponibili per Anthropic, Gemini e OpenRouter. Usa **Applica dati del catalogo** per copiarli nel profilo e regola i limiti prima di salvare. Quando selezioni un modello API, Lumen invia il contesto della chat al server indicato e applica i permessi ai tool disponibili per quel modello.

Con **Ollama**, Lumen propone `http://127.0.0.1:11434` e cerca i modelli già presenti sul server. L’aggiunta dal catalogo importa il supporto a strumenti, immagini e ragionamento quando dichiarato dal modello. In chat puoi scegliere i livelli di ragionamento esposti dal modello. La finestra di contesto e il budget di generazione restano modificabili nel profilo e, se impostati, vengono inviati a Ollama con la richiesta.

## Engine

**llama.cpp**: lo gestisce Lumen. Se manca lo scarica dalle release ufficiali di ggml-org (checksum verificato) in `data/engines/llamacpp/<build>` e propone gli aggiornamenti in Impostazioni → Engine. Puoi indicare un altro `llama-server` in Impostazioni; non vengono usate installazioni di altre app.

Default scelti in base ai benchmark su RTX 5060 Laptop 8 GB:

| Modello | Config | Generazione | Prefill |
|---|---|---|---|
| Inkling 2 Mini IQ3_XXS | `--fit on`, 32k, KV q8_0 | ~20–21 tok/s | ~430 tok/s |
| Inkling 2 Mini | `-cmoe` | 16 tok/s | 326 tok/s |
| Inkling 2 Mini | + DSpark | 7 tok/s | — |
| Gemma 4 26B-A4B Q4_K_XL | `--fit on`, 32k | 40 tok/s | 420 tok/s |
| Gemma 4 26B-A4B Q4_K_XL | + MTP | **48 tok/s** | 380 tok/s |

Per questo il draft MTP si attiva da solo quando è presente accanto al modello, DSpark no.

**Extensa**: engine C++/CUDA per Qwen4-35B-A3B NVFP4 (pesi safetensors) con il drafter DFlash2. Lumen trova `extensa.exe` e i modelli nella cartella `extensa-local` accanto all'app (eseguibile in `extensa-*/build`, pesi in `models`); percorsi diversi si indicano in Impostazioni → Engine. Il drafter viene abbinato da solo al modello della stessa famiglia. Avvia `extensa serve` sulla porta 8093 con il runtime CUDA e MSVC portabile di `extensa-local`; contesto, VRAM lasciata libera, finestra speculativa, thread CPU e rilascio della GPU dopo inattività si regolano in **Engine e tuning**. Su RTX 5060 Laptop il modello è pronto in circa 30 s e genera intorno ai 50-60 tok/s.

Nel selettore dei modelli, scegliendo un modello locale parte un conto alla rovescia di 15 secondi: se non invii nulla e non cambi scelta, il modello si carica da solo. **Ora** lo carica subito, la × annulla (si caricherà al primo messaggio).

**Strata** ([Niko1221/Strata](https://github.com/Niko1221/Strata), MIT): supportato ma non ancora installato. Nella pagina Engine, scegliendo Strata compare il pulsante di installazione, che esegue l'installer ufficiale dopo una conferma. In alternativa:

```powershell
irm https://github.com/Niko1221/Strata/releases/latest/download/install.ps1 | iex
```

## Abbonamenti cloud

L'app lancia le CLI ufficiali, con il tuo login: nessun token passa da Lumen. Installale e fai il login una volta nel terminale, poi sceglile dal selettore modelli in chat.

```powershell
irm https://claude.ai/install.ps1 | iex
```

```powershell
npm.cmd install -g @openai/codex
```

```powershell
winget install Google.AntigravityCLI
```

Poi `claude` (`/login`), `codex.cmd login`, `agy` (al primo avvio accedi con Google).

In **Impostazioni → Abbonamenti cloud → Approvazioni di Codex nella chat**, puoi usare il protocollo app-server in modalità **Chiedi**. Le richieste di comando, modifica file e rete appaiono nella conversazione e ogni conferma vale per una singola richiesta. Codex parte dalla propria sandbox in sola lettura. I comandi approvati seguono le regole della CLI. Per i progetti con permessi cartella, scegli un modello locale o API.

`npm.cmd` e `codex.cmd` evitano l'errore "l'esecuzione di script è disabilitata" di PowerShell; in alternativa, una volta sola: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

Per Google si usa **Antigravity CLI** (`agy`) e non più la Gemini CLI, che non accetta più il login Google per gli account personali. Lumen la lancia in modalità headless (`--input-format stream-json --output-format stream-json`): i tool che in Antigravity richiedono approvazione vengono rifiutati, a meno di regole `permissions.allow` in `~/.gemini/antigravity-cli/settings.json`. Le chat vecchie che usavano Gemini passano da sole ad Antigravity.

## Dati

Tutto resta in `data/`: database SQLite (chat, progetti, memoria, indice documenti), `settings.json`, `mcp.json`, skill, download, profilo del browser. L'ambiente Python sta in `%LOCALAPPDATA%\LumenStudio\venv` (percorso corto, necessario su Windows).

## Struttura

- `backend/lumen/`: FastAPI. `engines.py` (schemi parametri e processi), `chat.py` (loop agente, compattazione, CLI), `tools.py` (strumenti e permessi), `rag.py`, `models_hub.py`, `mcp_client.py`, `browser.py` e `browser_policy.py` (browser integrato e permessi), `skills.py`
- `frontend/src/`: React + Vite. Stile e token di colore ripresi da Unsloth Studio (verde `#17b88b`, Inter / Space Grotesk / JetBrains Mono, tema scuro e chiaro)
