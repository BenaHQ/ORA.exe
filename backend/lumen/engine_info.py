"""Spiegazioni estese delle voci di tuning, mostrate dall'icona "i" nella pagina Engine e tuning."""
from __future__ import annotations

LLAMA_INFO = {
    "ctx_size": (
        "Quanti token il modello tiene in memoria in una volta: prompt, file allegati, cronologia della chat e risposta. "
        "Ogni token occupa spazio nella KV cache, quindi raddoppiare il contesto raddoppia la memoria della cache. "
        "Se la cache non sta più in VRAM, llama.cpp sposta layer o expert sulla CPU e la generazione rallenta. "
        "0 usa il massimo dichiarato dal modello. Consiglio: tieni il valore più basso che ti basta davvero "
        "(32k per chat normali, 128k+ solo per documenti lunghi o agenti)."
    ),
    "n_gpu_layers": (
        "Quanti layer del modello caricare sulla GPU (-ngl). La GPU è molto più veloce della CPU, quindi più layer "
        "in VRAM = più token al secondo. 'auto' lascia decidere a llama.cpp insieme ad 'Adatta alla memoria'; "
        "'all' o 99 forza tutto in VRAM (errore o rallentamento se non ci sta). Con i modelli MoE conviene di solito "
        "tenere tutti i layer su GPU e spostare solo gli expert in RAM con le opzioni MoE."
    ),
    "fit": (
        "Con 'on' llama.cpp misura la VRAM libera all'avvio e regola da solo i parametri che non hai impostato "
        "(layer su GPU, expert su CPU, contesto) per non sforare. È il modo più sicuro di partire. "
        "Mettilo su 'off' solo se imposti a mano -ngl e gli expert su CPU e vuoi controllo totale."
    ),
    "flash_attn": (
        "Flash Attention calcola l'attenzione a blocchi senza creare la matrice completa: meno VRAM e prompt più veloci, "
        "soprattutto con contesti lunghi. È anche necessaria per quantizzare la cache V. Lasciala 'on' sulle GPU NVIDIA "
        "recenti; 'off' solo per diagnosticare problemi."
    ),
    "cache_type_k": (
        "Formato in cui vengono salvate le chiavi (K) della KV cache. f16 è esatto ma occupa il doppio di q8_0. "
        "q8_0 dimezza la memoria con perdita di qualità trascurabile ed è il compromesso consigliato. "
        "q4_0/q4_1/iq4_nl risparmiano ancora ma peggiorano la qualità sui contesti lunghi: sconsigliati."
    ),
    "cache_type_v": (
        "Formato dei valori (V) della KV cache, stesso discorso delle chiavi: q8_0 è il consigliato. "
        "Quantizzare la V richiede Flash Attention attiva. Tieni K e V allo stesso formato salvo esperimenti."
    ),
    "kv_offload": (
        "Tiene la KV cache in VRAM (default). Disattivandolo (-nkvo) la cache va in RAM: libera VRAM per pesi ed expert, "
        "ma ogni token deve leggere la cache attraverso il bus PCIe e la generazione rallenta molto con contesti lunghi. "
        "Ha senso solo con contesti enormi su schede piccole."
    ),
    "load_mode": (
        "Come il file del modello viene letto dal disco. 'mmap' mappa il file in memoria (avvio veloce, il sistema può "
        "scaricarne parti se serve RAM); 'mlock' blocca i pesi in RAM così Windows non li sposta mai nel file di paging "
        "(utile con expert su CPU, ma serve RAM libera sufficiente); 'dio' legge direttamente senza cache di sistema. "
        "'auto' va bene nella maggior parte dei casi."
    ),
    "cpu_moe": (
        "Mette in RAM tutti gli expert dei layer MoE, lasciando in VRAM solo attenzione e parti condivise. Permette di "
        "far girare modelli molto più grandi della VRAM, ma la CPU deve calcolare gli expert: velocità limitata dalla "
        "banda della RAM. Se il modello quasi ci sta in VRAM, usa invece 'Expert su CPU (primi N layer)' con un N piccolo."
    ),
    "n_cpu_moe": (
        "Sposta in RAM solo gli expert dei primi N layer. È la manopola principale per i MoE: parti da un valore che fa "
        "stare tutto in VRAM con un po' di margine e abbassalo finché la VRAM regge. Ogni layer riportato su GPU "
        "aumenta i token/s. Se la VRAM si riempie del tutto Windows usa la memoria condivisa e la velocità crolla: "
        "in quel caso aumenta N. 0 = disattivo."
    ),
    "moe_cache_mib": (
        "Riserva questa quantità di VRAM come cache per gli expert usati più spesso, mentre gli altri restano in RAM. "
        "Funziona bene perché in una conversazione pochi expert vengono scelti molto più spesso degli altri. "
        "'auto': prima dell'avvio Lumen misura la VRAM con llama-fit-params (tutti gli expert in RAM) e dà alla cache "
        "quella che resta, lasciando il margine del fit. La salta se la divisione per layer terrebbe già in VRAM "
        "almeno l'80% degli expert o se lo spazio è sotto il minimo utile; il contesto non viene mai ridotto. "
        "Più cache = più hit sulla GPU = più velocità."
    ),
    "moe_cache_cpu_share": (
        "Quando un expert non è nella cache VRAM, llama.cpp può copiarlo sulla GPU oppure calcolarlo direttamente sulla CPU. "
        "Questo valore è la quota calcolata dalla CPU. Valori più alti riducono il traffico PCIe ma caricano la CPU. "
        "0 lascia il default dell'engine; cambialo solo confrontando i benchmark."
    ),
    "override_tensor": (
        "Regola esperta (-ot) per decidere dove va ogni tensore, nel formato pattern=buffer, ad esempio 'exps=CPU' "
        "per mettere in RAM tutti gli expert o 'blk\\.(1[0-9])\\.ffn_.*_exps=CPU' per solo alcuni layer. "
        "Sovrascrive le scelte automatiche: usala solo se sai quali tensori spostare."
    ),
    "batch_size": (
        "Numero massimo di token che llama.cpp elabora in un unico passaggio logico durante la lettura del prompt. "
        "Valori alti accelerano i prompt lunghi. Non influisce sulla velocità di generazione. 2048 è un buon default."
    ),
    "ubatch_size": (
        "Dimensione del micro-batch che arriva davvero alla GPU durante la lettura del prompt. Più alto = prefill più "
        "veloce (soprattutto con expert su CPU, perché ogni expert viene copiato meno volte) ma più VRAM per i buffer. "
        "512 è sicuro; prova 1024-2048 se hai VRAM libera e leggi spesso documenti lunghi."
    ),
    "threads": (
        "Thread CPU usati durante la generazione. Conta solo per la parte calcolata dalla CPU (expert in RAM). "
        "Di solito il meglio è il numero di core fisici, non logici: troppi thread si contendono la banda della RAM. "
        "-1 = automatico."
    ),
    "threads_batch": (
        "Thread CPU usati durante la lettura del prompt (prefill). Qui più thread aiutano di più che in generazione. "
        "-1 = stesso valore dei thread di generazione."
    ),
    "parallel": (
        "Quante richieste il server può servire contemporaneamente. Il contesto totale viene diviso tra gli slot: "
        "con 128k e 4 slot ogni richiesta ha 32k. Per uso personale tieni 1, a meno che agenti o sotto-agenti "
        "lavorino in parallelo."
    ),
    "cache_reuse": (
        "Permette di riusare parti della KV cache anche quando l'inizio del prompt cambia, spostandole (KV shifting) invece "
        "di ricalcolarle. Utile se la chat viene compattata o modificata spesso. Il valore è il blocco minimo di token "
        "riutilizzabile; 0 = disattivo (viene comunque riusato il prefisso identico)."
    ),
    "jinja": (
        "Usa il template di chat Jinja incluso nel GGUF. È necessario per tool calling, ragionamento separato e formati "
        "moderni. Disattivalo solo per modelli vecchi con template rotti."
    ),
    "reasoning": (
        "Attiva o spegne il ragionamento (thinking) dei modelli che lo supportano. 'off' risponde subito e consuma meno "
        "token; 'on' pensa prima di rispondere ed è più accurato sui problemi difficili; 'auto' segue il modello."
    ),
    "reasoning_format": (
        "Come il server restituisce il ragionamento. 'deepseek' lo mette in un campo separato (reasoning_content), così "
        "Lumen lo mostra a parte e non finisce nella risposta. 'none' lo lascia dentro al testo."
    ),
    "reasoning_budget": (
        "Numero massimo di token che il modello può spendere a pensare prima di rispondere. Limitarlo velocizza le "
        "risposte e evita ragionamenti infiniti, ma può ridurre la qualità sui problemi complessi. -1 = illimitato."
    ),
    "chat_template_kwargs": (
        "Parametri JSON passati al template di chat, ad esempio {\"enable_thinking\": false} per spegnere il "
        "ragionamento dei Qwen. Le chiavi disponibili dipendono dal template del modello."
    ),
    "chat_template_file": (
        "Percorso di un file .jinja che sostituisce il template incluso nel GGUF. Utile quando il template originale "
        "ha bug con i tool o il ragionamento."
    ),
    "mmproj": (
        "File del proiettore multimodale (mmproj) che trasforma le immagini in token leggibili dal modello. Lumen lo "
        "trova da solo se sta accanto al GGUF. Lascialo vuoto per non caricare la visione e risparmiare memoria."
    ),
    "mmproj_offload": (
        "Calcola le immagini sulla GPU (veloce). Disattivandolo il proiettore resta in RAM e usa la CPU: libera qualche "
        "centinaio di MB di VRAM per il modello, ma l'analisi delle immagini diventa più lenta."
    ),
    "spec_type": (
        "Decodifica speculativa: un modello piccolo o una testa MTP propone alcuni token e il modello grande li verifica "
        "tutti insieme. Quando le proposte sono giuste ottieni più token per passo, con risposta identica. "
        "'draft-mtp' usa la testa MTP accanto al modello (consigliato se presente); ngram non richiede file e aiuta su "
        "testo ripetitivo come il codice."
    ),
    "model_draft": (
        "File GGUF del modello draft o della testa MTP. Deve avere lo stesso vocabolario del modello principale. "
        "Occupa VRAM in più: se il modello principale perde layer su GPU per far spazio al draft, l'accelerazione si annulla."
    ),
    "spec_draft_n_max": (
        "Quanti token il draft propone a ogni passo. Più token = più guadagno quando indovina, più lavoro sprecato "
        "quando sbaglia. 2-4 è tipicamente il punto migliore; verifica con il benchmark."
    ),
    "rope_scaling": (
        "Metodo per estendere il contesto oltre quello di addestramento. 'yarn' è il migliore per i modelli che lo "
        "prevedono, 'linear' è più semplice e perde più qualità. Vuoto = usa il valore scritto nel modello."
    ),
    "rope_scale": (
        "Fattore di estensione del contesto: 2 raddoppia la lunghezza utile, 4 la quadruplica. Valori alti riducono la "
        "precisione sui contesti brevi. 0 = dal modello."
    ),
    "yarn_orig_ctx": (
        "Lunghezza del contesto originale di addestramento usata da YaRN per calcolare l'estensione. Va cambiata solo "
        "se il GGUF non la riporta correttamente. 0 = dal modello."
    ),
    "split_mode": (
        "Con più GPU decide come dividere il modello: 'layer' assegna layer interi a ogni scheda (semplice, poco traffico), "
        "'row' e 'tensor' dividono ogni matrice (più veloce solo con collegamenti molto rapidi tra le schede). "
        "Con una sola GPU non ha effetto."
    ),
    "tensor_split": (
        "Proporzione del modello per ciascuna GPU, ad esempio '3,1' mette tre quarti sulla prima e un quarto sulla "
        "seconda. Utile con schede di VRAM diversa."
    ),
    "main_gpu": (
        "Indice della GPU che fa i calcoli principali e tiene i buffer temporanei. Con una sola scheda lascia 0."
    ),
    "warmup": (
        "Esegue un passaggio a vuoto all'avvio per caricare i kernel e scaldare la cache: la prima risposta è più rapida. "
        "Disattivalo solo per avviare il server qualche secondo prima."
    ),
    "extra_args": (
        "Flag aggiuntivi di llama-server scritti come sulla riga di comando, per opzioni che non hanno una voce dedicata. "
        "Vengono aggiunti in fondo al comando generato e possono sovrascrivere le altre impostazioni."
    ),
}

STRATA_INFO = {
    "family": (
        "Famiglia di modelli del catalogo Strata da scaricare quando non usi un modello già installato. Per i modelli "
        "nella sezione 'Strata installati' viene scelta automaticamente e la voce è nascosta."
    ),
    "model": (
        "Variante (quantizzazione) del catalogo, ad esempio iq3_xxs, iq4_xs o UD-Q4_K_XL. Le varianti più piccole "
        "stanno meglio in VRAM e RAM e sono più veloci; quelle più grandi sono più precise. Per i modelli installati "
        "viene presa dal modello scelto."
    ),
    "preset": (
        "Nome di un preset salvato con 'strata launch --save-preset'. Le altre voci di questa pagina modificano il "
        "preset solo per questo avvio."
    ),
    "context": (
        "Quanto testo il modello ricorda in una volta. Strata tiene in VRAM solo una parte della KV cache (16k celle per "
        "layer) e mette il resto in RAM bloccata: a 128k sono circa 1,3 GB di RAM, a 256k circa 2,6 GB. "
        "Quella RAM viene presa prima dell'arena degli expert, quindi un contesto più grande aumenta il rischio che "
        "l'arena non ci stia e Strata legga gli expert dal disco (molto più lento). La velocità di generazione con "
        "conversazioni brevi non cambia tra 64k e 128k. Consiglio: 128k; scendi a 64k se l'avviso RAM compare spesso."
    ),
    "kv": (
        "Formato della KV cache (la memoria della conversazione). int8 è il default di Strata: metà memoria di fp16 con "
        "qualità praticamente identica. k8v4 e q4_0 risparmiano altra memoria ma degradano la qualità sui contesti lunghi "
        "e nei benchmark non hanno dato più velocità: sconsigliati. fp16 è esatto ma raddoppia la memoria."
    ),
    "parallel": (
        "Quante richieste Strata serve contemporaneamente. Ogni richiesta in più riserva KV cache e riduce la VRAM per la "
        "cache degli expert. Per uso personale 1 è il più veloce; aumentalo solo se agenti o sotto-agenti lavorano in "
        "parallelo. 0 = Strata decide in base alla scheda."
    ),
    "mtp": (
        "Multi-Token Prediction: una piccola testa aggiuntiva (circa 0,9 GB di VRAM) propone 2-3 token alla volta e il "
        "modello li verifica in un colpo solo. La risposta è identica, ma escono più token per passo. "
        "Su questo PC con Qwen4 IQ3_XXS: circa 72-77 tok/s con MTP contro 56-60 senza. "
        "Spegnilo solo se la VRAM non basta per avviare il modello."
    ),
    "drafting": (
        "Quale sistema propone i token in anticipo. 'mtp' usa la testa MTP del modello; 'dflash2' è un drafter separato "
        "disponibile solo per alcuni modelli (Qwen3.8-Flash-Next); 'auto' sceglie il migliore disponibile; 'off' "
        "disattiva la decodifica speculativa. Per Qwen4-35B-A3B scegli 'mtp' (o 'auto', che porta allo stesso risultato)."
    ),
    "vision": (
        "Permette al modello di leggere immagini. 'on' sceglie da solo: sotto i 24 GB di VRAM usa il lettore su CPU. "
        "'cpu' carica la torre visiva in RAM e la calcola con la CPU; 'gpu' la mette in VRAM togliendo spazio alla cache "
        "degli expert; 'off' non la carica. Su un PC con 8 GB di VRAM la visione consuma memoria che serve agli expert: "
        "nei benchmark su questo PC la generazione è scesa da 25 a 17 tok/s (IQ4_XS) con 'cpu'. "
        "Consiglio: 'off' per la massima velocità, attivala solo quando devi analizzare immagini."
    ),
    "tune": (
        "Calibrazione: al primo avvio Strata prova diverse impostazioni interne (kernel, quota CPU/PCIe, dimensione dei "
        "passi) e salva le più veloci per questa scheda. 'quick' impiega meno tempo, 'thorough' prova più combinazioni. "
        "Il risultato viene riusato agli avvii successivi, ma va rifatto a ogni aggiornamento dell'engine: con "
        "'thorough' su questo PC la stima era di circa 100 minuti. La calibrazione misura nelle condizioni del momento: "
        "se la RAM non basta per l'arena degli expert misura la modalità lenta e i risultati valgono poco. "
        "'skip' usa i valori predefiniti di Strata, che su questo PC davano già 70-77 tok/s. "
        "Consiglio: 'skip', oppure 'quick' con le altre app chiuse."
    ),
    "expert_cache": (
        "Quanti expert tenere in VRAM. Qwen4-35B-A3B ha 10.240 expert (40 layer x 256), ma ogni token ne usa solo pochi: "
        "quelli più usati restano sulla GPU, gli altri vengono presi dalla RAM. 'auto' usa tutta la VRAM che resta dopo "
        "pesi, KV cache, MTP e riserva (circa 1.500-1.900 expert su 8 GB). Un numero fisso più alto rischia di "
        "esaurire la VRAM; più basso lascia VRAM inutilizzata. Lascia 'auto'."
    ),
    "reserve_vram_mib": (
        "VRAM lasciata libera di proposito per Windows, il desktop e le altre app. Con 0 Strata riempie la scheda fino a "
        "circa 100 MB liberi: se poi un'altra app chiede VRAM, Windows sposta memoria della GPU nella RAM di sistema e la "
        "generazione può crollare a pochi token al secondo. Con 512 MiB restano ~600 MB liberi e la velocità misurata "
        "è la stessa (72-77 tok/s), perché si perdono solo ~400 expert in cache. Consiglio: 512. "
        "Vuoto = valore di Strata."
    ),
    "ram_keep_gib": (
        "Strata tiene gli expert che non stanno in VRAM in un'arena in RAM (circa 13 GB per Qwen4 IQ3_XXS). L'arena viene "
        "creata solo se, dopo averla allocata, resta libera almeno questa quantità di RAM per le altre app. Se non ci "
        "sta, Strata legge gli expert dall'SSD a ogni token e la generazione crolla (su questo PC da 70-77 a 14-18 tok/s). "
        "Prima dell'arena Strata occupa già circa 4 GB (pesi comuni, KV cache in RAM, buffer), quindi la RAM libera "
        "necessaria prima di caricare il modello è circa 17,5 GB + questo valore. Dalla versione 0.1.77 Strata usa "
        "6 GiB: su un PC da 32 GB servirebbero ~23,5 GB liberi, quasi impossibile con browser e altre app aperte. "
        "0 = arena ogni volta che ci sta, come Strata 0.1.75 quando questo modello andava a 70-77 tok/s; le altre app "
        "possono però finire più spesso nel file di paging. Consiglio su questo PC: 0, e chiudi le app pesanti prima "
        "di caricare il modello. Vuoto = valore di Strata."
    ),
    "ple_table": (
        "Quale versione della lookup table n-gram (PLE) usare. I GGUF di Unsloth (UD-IQ3_XXS, UD-IQ4_XS, UD-Q4_K_XL) "
        "la includono nel secondo file, quantizzata in Q4 (10,7 GB). Strata pubblica anche la stessa tabella in Q8_0 "
        "(20,3 GB): ogni riga ha più bit, quindi il contributo della tabella a ogni token è più vicino al modello "
        "originale e le risposte sono un po' più precise. I pesi del modello non cambiano: cambia solo questa tabella. "
        "Costi: 20,3 GB su disco e righe grandi il doppio da leggere a ogni token. Con la lettura da SSD (default) la "
        "RAM usata non cambia e la velocità dovrebbe restare simile, perché conta la latenza dell'SSD più dei byte; "
        "con 'Tutta in RAM' servirebbero 20,3 GB di RAM, impossibile su questo PC. "
        "'Decide Strata' usa la tabella fornita col modello (Q4) per i GGUF Unsloth; per le build Strata "
        "(Compact/Balanced/Ultra) sceglie Q8_0 solo se la RAM può contenerla. Con Q8_0 su un GGUF Unsloth, Lumen passa il "
        "file a Strata con --set ple-gguf; se manca compare il pulsante per scaricarlo dal repository ufficiale di Strata. "
        "Per le build Strata la scelta diventa --ple q8 e il download lo fa Strata."
    ),
    "ple_io": (
        "Qwen4-35B-A3B ha, oltre ai pesi, una 'lookup table' n-gram (PLE, per-layer embeddings) di circa 10,7 GB: per "
        "ogni token ogni layer legge da questa tabella alcune righe scelte in base alle parole precedenti. Le letture "
        "sono piccole e sparse, quindi conta la latenza più della banda. "
        "'SSD (direct)' è il default di Strata su Windows: legge le righe dall'SSD senza passare dalla cache di sistema, "
        "così la tabella non occupa RAM (su questo PC circa 65.000 righe al secondo, sufficiente). "
        "'Cache di Windows (mmap)' mappa il file: le righe lette restano in RAM finché ce n'è, ma competono con l'arena "
        "degli expert per la RAM libera. 'Tutta in RAM' carica e blocca all'avvio tutti i 10,7 GB: nessuna lettura "
        "dall'SSD durante prompt e generazione. Strata la attiva da solo solo su Linux e con almeno 16 GB di RAM in più "
        "del necessario; il guadagno misurato è un prompt da 4K token circa il 18% più rapido e +0,8% in generazione. "
        "Su questo PC (29,6 GB) tabella + arena + Strata superano la RAM: con 'Tutta in RAM' l'arena degli expert non "
        "entra più e la generazione crolla (il calibratore di Strata scarta questa scelta sui PC con poca RAM: -61%). "
        "'Decide Strata' = SSD su Windows. Consiglio su questo PC: Decide Strata."
    ),
    "ple_row_cache_mib": (
        "Cache in RAM delle righe della lookup table già lette, per non rileggerle dall'SSD (ogni riga è 90 byte). "
        "Il default di Strata è circa 1 milione di righe (~90 MiB). Una cache più grande aiuta con conversazioni lunghe "
        "che ripetono gli stessi termini, al costo di RAM che viene tolta prima dell'arena degli expert: su questo PC, "
        "dove la RAM è il collo di bottiglia, conviene lasciarla al default. È una via di mezzo tra 'SSD' e "
        "'Tutta in RAM'. Vuoto = default di Strata."
    ),
    "idle_unload": (
        "Dopo quanti secondi senza richieste Strata libera la memoria del modello. Utile se usi il PC anche per altro "
        "(giochi, editing), ma la richiesta successiva dovrà ricaricare il modello. 0 = non scaricare mai."
    ),
    "vram_elastic": (
        "Quando un'altra applicazione chiede VRAM, Strata cede parte della cache degli expert invece di costringere "
        "Windows a spostare memoria nella RAM condivisa (che rallenta tutto). Quando la VRAM torna libera la cache si "
        "riempie di nuovo. Consiglio: attivo sui portatili e sui PC usati anche per altro."
    ),
    "gpu": (
        "Indici delle schede video da usare, ad esempio 0 oppure 0,1. Con una sola GPU lascia vuoto."
    ),
    "extra_args": (
        "Altri flag di 'strata launch', ad esempio --set prefill=2048 o --set STRATA_ARENA_RAM_WAIT_S=60. "
        "Vengono aggiunti al comando così come li scrivi. Usali per opzioni avanzate senza una voce dedicata."
    ),
}


def apply(fields: list[dict], info: dict[str, str]) -> None:
    for field in fields:
        if field["key"] in info:
            field["info"] = info[field["key"]]
