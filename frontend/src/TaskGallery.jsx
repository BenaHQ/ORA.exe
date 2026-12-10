import { useState } from 'react'
import {
  BookOpen, Briefcase, CalendarDays, ChartColumn, ClipboardList, Code, FileSignature, FileSpreadsheet, FileStack, FileText, Files, FormInput, Highlighter,
  FolderKanban, GitCompare, Globe, Languages, Mail, Monitor, NotebookPen, Pencil, Presentation, ScanSearch, Scissors, Search, Sheet, Stamp, Table2,
} from 'lucide-react'

/**
 * Attività pronte, come la pagina iniziale di Cowork: un clic scrive la richiesta nel composer
 * (le parti tra [parentesi] sono da completare) e attiva gli strumenti che servono.
 */
export const TASK_CATEGORIES = [
  {
    id: 'docs', label: 'Documenti', icon: FileText, tasks: [
      { icon: FileText, title: 'Relazione in Word', hint: 'Da appunti o file allegati a un documento impaginato',
        text: 'Scrivi una relazione in Word su [argomento], con introduzione, punti principali, una tabella riassuntiva e conclusioni. Usa i file allegati come fonte. Salvala come relazione.docx.', tools: ['files'] },
      { icon: FileSignature, title: 'Lettera formale', hint: 'Tono professionale, in Word',
        text: 'Scrivi una lettera formale a [destinatario] per [scopo]. Tono cortese e professionale, massimo una pagina. Salvala come lettera.docx.', tools: ['files'] },
      { icon: Mail, title: 'Bozza di email', hint: 'Pronta da aprire in Outlook, con allegati',
        text: 'Prepara una bozza email per [destinatario e indirizzo] su [argomento]. Tono [cordiale/formale], breve e chiara. Allega [file della cartella di lavoro, se servono].', tools: ['files'] },
      { icon: Files, title: 'Lettere in serie da un modello', hint: 'Stampa unione da Word ed Excel',
        text: 'Usa il modello [modello.docx] con i campi {{...}} e i dati di [elenco.xlsx]: crea un documento per ogni riga nella cartella lettere, con nome «Lettera {{Nome}}». Prima dimmi quali campi hai trovato e se ne manca qualcuno.', tools: ['files'] },
      { icon: NotebookPen, title: 'Verbale di riunione', hint: 'Dagli appunti a decisioni e azioni',
        text: 'Trasforma questi appunti in un verbale di riunione in Word con partecipanti, punti discussi, decisioni e tabella delle azioni (chi, cosa, entro quando). Salvalo come verbale.docx.\n\nAppunti:\n[incolla qui gli appunti]', tools: ['files'] },
      { icon: Pencil, title: 'Aggiorna un documento Word', hint: 'Modifica sezioni senza perdere l’impaginazione',
        text: 'Nel documento [nome.docx] riscrivi la sezione [titolo] in modo più chiaro, sostituisci [vecchio testo] con [nuovo testo] e aggiungi in fondo [contenuto]. Salva le modifiche in una copia con il suffisso -rev.', tools: ['files'] },
      { icon: FileSignature, title: 'Rivedi un contratto', hint: 'Modifiche come revisioni di Word da accettare',
        text: 'Rivedi il contratto [nome.docx] dal punto di vista di [cliente/fornitore]: correggi [clausole o aspetti da migliorare] e segna ogni modifica come revisione di Word, così posso accettarla o rifiutarla, e spiega il motivo con un commento a margine. Salva come [nome]-revisionato.docx e riassumi le modifiche proposte con il motivo.', tools: ['files'] },
      { icon: GitCompare, title: 'Confronta due versioni', hint: 'Revisioni evidenziate, come in Word',
        text: 'Confronta [versione-1.docx] con [versione-2.docx]: crea il documento con le revisioni evidenziate e riassumi le modifiche più importanti, segnalando quelle che cambiano importi, date o obblighi.', tools: ['files'] },
      { icon: Languages, title: 'Traduci un documento', hint: 'Mantiene titoli, elenchi e tabelle',
        text: 'Traduci in [lingua] il documento allegato mantenendo titoli, elenchi e tabelle. Salva la traduzione come documento Word con lo stesso nome e il suffisso della lingua.', tools: ['files'] },
    ],
  },
  {
    id: 'data', label: 'Excel e dati', icon: Sheet, tasks: [
      { icon: FileSpreadsheet, title: 'Analizza un foglio Excel', hint: 'Totali, tendenze e anomalie',
        text: 'Analizza il file Excel allegato: descrivi cosa contiene, calcola totali e medie per [colonna o categoria], segnala anomalie e tendenze. Poi crea analisi.xlsx con un riepilogo e un grafico.', tools: ['files'] },
      { icon: Sheet, title: 'Crea un foglio di calcolo', hint: 'Con formule, totali e formattazione',
        text: 'Crea un foglio Excel per [scopo, es. budget mensile] con le colonne [elenco colonne], alcune righe di esempio, formule per i totali e formati per importi e date. Salvalo come foglio.xlsx.', tools: ['files'] },
      { icon: ChartColumn, title: 'Report dai dati', hint: 'Grafici e commento per la direzione',
        text: 'Dai dati allegati prepara un report per la direzione: tre messaggi chiave, una tabella con i numeri principali e un grafico in Excel. Poi riassumi tutto in report.docx.', tools: ['files'] },
      { icon: Pencil, title: 'Aggiorna un Excel esistente', hint: 'Aggiunge righe e aggiorna stati, senza rifarlo',
        text: 'Nel file [nome.xlsx] aggiungi queste righe: [dati]. Poi segna come [stato] le righe di [cliente o codice] e controlla che i totali siano corretti. Non ricreare il file: modificalo.', tools: ['files'] },
      { icon: Highlighter, title: 'Evidenzia le scadenze', hint: 'Colori automatici ed elenchi a discesa',
        text: 'Nel file [nome.xlsx] evidenzia in rosso le righe scadute ancora aperte e in giallo quelle che scadono nei prossimi [15] giorni, usando la formattazione condizionale così i colori si aggiornano da soli. Nella colonna [Stato] aggiungi un elenco a discesa con [Aperta, Pagata, Sollecitata].', tools: ['files'] },
      { icon: Table2, title: 'Riepilogo per categoria', hint: 'Tabella pivot con formule e grafico',
        text: 'Nel file [nome.xlsx] crea un riepilogo di [importo o fatturato] per [cliente, mese o categoria], dal più alto al più basso, con la % sul totale e un grafico. Usa formule collegate ai dati, così il riepilogo resta giusto quando aggiungo righe.', tools: ['files'] },
      { icon: GitCompare, title: 'Confronta due file Excel', hint: 'Differenze riga per riga',
        text: 'Confronta [primo.xlsx] e [secondo.xlsx]: trova righe aggiunte, eliminate e valori cambiati, abbinando le righe per [colonna chiave, es. Codice]. Crea il file di confronto con le celle cambiate evidenziate e riassumi le differenze più importanti.', tools: ['files'] },
      { icon: ClipboardList, title: 'Unisci e pulisci elenchi', hint: 'Duplicati, formati e colonne coerenti',
        text: 'Unisci gli elenchi allegati in un unico foglio Excel: rimuovi i duplicati, uniforma nomi, date e numeri di telefono, e segnala in un secondo foglio le righe dubbie. Salva come elenco-pulito.xlsx.', tools: ['files'] },
    ],
  },
  {
    id: 'slides', label: 'Presentazioni', icon: Presentation, tasks: [
      { icon: Presentation, title: 'Presentazione da zero', hint: 'Struttura, contenuti e note del relatore',
        text: 'Crea una presentazione PowerPoint di [numero] diapositive su [argomento] per [pubblico]. Includi copertina, agenda, contenuti con al massimo 5 punti per diapositiva, una diapositiva di numeri chiave e una di chiusura, con note del relatore. Tema aziendale. Salvala come presentazione.pptx.', tools: ['files'] },
      { icon: FileText, title: 'Da documento a slide', hint: 'Riassume un file in una presentazione',
        text: 'Trasforma il documento allegato in una presentazione PowerPoint di circa 10 diapositive, con i messaggi principali, una tabella riassuntiva e le note del relatore. Salvala come sintesi.pptx.', tools: ['files'] },
      { icon: ChartColumn, title: 'Risultati del trimestre', hint: 'KPI, confronto e prossimi passi',
        text: 'Prepara una presentazione sui risultati del trimestre con questi numeri: [incolla i dati]. Usa una diapositiva di KPI, una tabella di confronto con il trimestre precedente e una con i prossimi passi. Salvala come risultati.pptx ed esportala anche in PDF.', tools: ['files'] },
      { icon: Pencil, title: 'Aggiorna una presentazione', hint: 'Modifica slide esistenti mantenendo lo stile',
        text: 'Aggiorna la presentazione [nome file].pptx: sostituisci [vecchio testo] con [nuovo testo], aggiungi dopo la diapositiva [numero] una diapositiva su [argomento] e aggiorna le note del relatore. Mantieni tema e impaginazione e salvala come nuova versione.', tools: ['files'] },
    ],
  },
  {
    id: 'pdf', label: 'PDF', icon: FileStack, tasks: [
      { icon: FormInput, title: 'Compila un modulo PDF', hint: 'Campi, caselle e versione non modificabile',
        text: 'Compila il modulo [modulo.pdf] con questi dati: [nome, indirizzo, codice fiscale, date…]. Prima elencami i campi che trovi e quelli per cui manca un dato, poi salva la versione compilata come [modulo-compilato.pdf].', tools: ['files'] },
      { icon: FileStack, title: 'Unisci in un unico PDF', hint: 'Anche da Word, Excel e PowerPoint',
        text: 'Unisci in un unico PDF, in questo ordine: [file 1], [file 2], [file 3]. Esporta prima in PDF i file Office, aggiungi i numeri di pagina e salva tutto come fascicolo.pdf.', tools: ['files'] },
      { icon: Scissors, title: 'Dividi o estrai pagine', hint: 'Un file per sezione o per pagina',
        text: 'Dividi [documento.pdf] in file separati: [pagine 1-3, 4-10, 11-fine oppure una pagina per file]. Mettili nella cartella [nome cartella].', tools: ['files'] },
      { icon: Stamp, title: 'Filigrana e protezione', hint: 'BOZZA, timbri e password',
        text: 'Su [documento.pdf] aggiungi la filigrana «[BOZZA/RISERVATO]», il timbro «[testo]» in alto a destra sulla prima pagina e i numeri di pagina. Salva una copia protetta con la password [password].', tools: ['files'] },
    ],
  },
  {
    id: 'research', label: 'Ricerca', icon: Search, tasks: [
      { icon: Globe, title: 'Ricerca con fonti', hint: 'Sintesi dal web con citazioni',
        text: 'Fai una ricerca approfondita su [argomento]: confronta almeno 5 fonti affidabili e recenti, riassumi i punti principali con le citazioni e salva il risultato in ricerca.docx.', tools: ['web', 'files'] },
      { icon: Briefcase, title: 'Analisi della concorrenza', hint: 'Tabella di confronto tra aziende',
        text: 'Confronta [azienda] con i suoi principali concorrenti: prodotti, prezzi, punti di forza e di debolezza. Metti il confronto in concorrenza.xlsx e scrivi una sintesi di una pagina.', tools: ['web', 'files'] },
      { icon: ScanSearch, title: 'Riassumi documenti', hint: 'PDF, Word o scansioni allegati',
        text: 'Riassumi i documenti allegati: per ciascuno scrivi lo scopo, i punti chiave e le scadenze o cifre importanti. Alla fine elenca le cose da fare.', tools: ['files', 'knowledge'] },
      { icon: BookOpen, title: 'Cerca nei miei documenti', hint: 'Domande sulla conoscenza caricata',
        text: 'Cerca nei miei documenti: [domanda]. Cita le pagine da cui prendi le informazioni.', tools: ['knowledge'] },
    ],
  },
  {
    id: 'organize', label: 'Organizza', icon: FolderKanban, tasks: [
      { icon: FolderKanban, title: 'Riordina una cartella', hint: 'Sottocartelle e nomi coerenti',
        text: 'Guarda i file nella cartella di lavoro e proponi come riordinarli in sottocartelle con nomi coerenti (per esempio AAAA-MM-GG_descrizione). Mostrami il piano e, quando lo approvo, sposta e rinomina i file.', tools: ['files'] },
      { icon: CalendarDays, title: 'Invito a una riunione', hint: 'Da aprire in Outlook, con link e promemoria',
        text: 'Prepara l’invito per la riunione «[titolo]» il [giorno] alle [ora], durata [minuti], con [partecipanti e indirizzi email]. Luogo o link: [sala o videochiamata]. Nella descrizione metti l’ordine del giorno: [punti]. Prepara anche una bozza email di accompagnamento.', tools: ['files'] },
      { icon: CalendarDays, title: 'Piano della settimana', hint: 'Priorità, scadenze e tempi',
        text: 'Aiutami a pianificare la settimana. Ecco impegni e attività: [elenco]. Ordina per priorità, stima i tempi e crea piano-settimana.xlsx con un giorno per colonna.', tools: ['files'] },
      { icon: ClipboardList, title: 'Estrai dati da fatture', hint: 'Da PDF a una tabella Excel',
        text: 'Leggi le fatture allegate ed estrai fornitore, numero, data, imponibile, IVA e totale. Metti tutto in fatture.xlsx con una riga per fattura e i totali in fondo.', tools: ['files'] },
    ],
  },
  {
    id: 'code', label: 'Codice', icon: Code, tasks: [
      { icon: Globe, title: 'Novità su llama.cpp', hint: 'Ricerca web',
        text: 'Cerca le ultime novità su llama.cpp e riassumile', tools: ['web'] },
      { icon: Code, title: 'Script Python', hint: 'Scrivi ed esegui',
        text: 'Scrivi ed esegui uno script Python che calcola i primi 20 numeri primi', tools: ['files'] },
      { icon: BookOpen, title: 'KV cache q8_0 e f16', hint: 'Spiegazione',
        text: 'Spiegami la differenza tra KV cache q8_0 e f16', tools: [] },
      { icon: Monitor, title: 'Usa il browser', hint: 'Naviga e riporta',
        text: 'Apri wikipedia.org e dimmi qual è la voce in evidenza oggi', tools: ['browser'] },
    ],
  },
]

export default function TaskGallery({ onPick }) {
  const [category, setCategory] = useState(TASK_CATEGORIES[0].id)
  const current = TASK_CATEGORIES.find((c) => c.id === category) || TASK_CATEGORIES[0]
  return (
    <div className="task-gallery">
      <div className="task-tabs" role="tablist" aria-label="Tipi di attività">
        {TASK_CATEGORIES.map((c) => (
          <button key={c.id} type="button" role="tab" aria-selected={c.id === category}
            className={`task-tab ${c.id === category ? 'on' : ''}`} onClick={() => setCategory(c.id)}>
            <c.icon size={14} /> {c.label}
          </button>
        ))}
      </div>
      <div className="task-grid" role="tabpanel">
        {current.tasks.map((t) => (
          <button key={t.title} type="button" className="task-card" onClick={() => onPick(t)} title={t.text}>
            <span className="task-icon"><t.icon size={16} /></span>
            <span className="task-text"><span className="task-title">{t.title}</span><span className="task-hint">{t.hint}</span></span>
          </button>
        ))}
      </div>
    </div>
  )
}
