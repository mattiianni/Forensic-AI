# Forensic Tools — Blueprint di ricostruzione

> Documento destinato a un agente IA (o a uno sviluppatore) che debba **ricostruire l'app da zero** o
> **completarla**. Contiene requisiti, decisioni già prese con l'utente, architettura, contratti di ogni
> modulo, API, formati su disco, procedura di build, specifiche grafiche, insidie già scoperte e stato
> di avanzamento. Dove il codice esiste, questo documento ne descrive il contratto: il codice resta la
> fonte di verità per i dettagli.
>
> Lingua dell'interfaccia e dei messaggi: **italiano**. Ultimo aggiornamento: 2026-11-11.

---

## 1. Cosa è l'app

**Forensic Tools** è un'app macOS **nativa, standalone e 100% offline** per professionisti forensi
(CTU, periti, investigatori AML). In alto ha **tre grandi tab** (macro-aree), scelte dall'utente:

| # | Area | Scopo | Usa IA |
|---|------|-------|--------|
| 1 | **PDF** | Replica al 100% l'app *Pdf50* (github.com/mattiianni/Pdf50): carica cartelle/file → converte in PDF → OCR italiano → unisce → divide oltre 50 MB; post-elaborazione: comprimi, dividi per dimensione o per range, estrai testo. | No |
| 2 | **Ricerca** | Campo di testo stile chat (come i grandi LLM). Risponde **solo** cercando nei documenti caricati e **nient'altro**: risposte testuali precise, ricavate incrociando i documenti. **Nessuna** analisi, deduzione, ipotesi o commento. **Ogni dato riporta “File ___, pagina ___”.** Se il dato non c'è, lo dice. | Sì (modello locale + embedding) |
| 3 | **Forensic AI** | L'app esistente: estrazione entità/relazioni con LLM, grafo (link analysis), chat ibrida con cammini minimi, dossier CTU in 7 capitoli, pattern AML, UBO FollowTheMoney, riconciliazione finanziaria DuckDB, timeline, anagrafiche, console SQL, export. | Sì |

Le tre aree condividono **un unico “fascicolo”** di documenti (caricati una volta, disponibili ovunque),
salvato su disco e riapribile.

### 1.1 Decisioni vincolanti prese con l'utente

1. **Architettura**: finestra macOS nativa (pywebview → WKWebView) + interfaccia HTML/CSS/JS scritta a mano
   secondo le **Apple Human Interface Guidelines** + backend Python (Flask su 127.0.0.1). Niente Streamlit,
   niente browser esterno, niente SwiftUI.
2. **Icone**: **solo Material Symbols** (Rounded), font incluso localmente. **Vietate emoji** e icone “vecchie”
   ovunque nell'interfaccia (anche nei messaggi mostrati all'utente: il backend ripulisce le emoji
   prodotte dai motori esistenti).
3. **Coerenza grafica** totale fra le tre aree (stesso design system).
4. **Solo Apple Silicon (arm64)**. L'utente ha **abbandonato completamente Intel**: non aggiungere supporto x86_64.
5. **Tutto incluso nell'app**: Python, librerie, Ollama, modelli IA, **Tesseract con italiano**, **Ghostscript**,
   **pango** (per weasyprint). **Niente LibreOffice** (scelta esplicita: conversione Office via
   mammoth/weasyprint/fpdf2, o Microsoft Word se presente).
6. **Nessuna risorsa da internet a runtime** (niente CDN, niente Google Fonts).
7. **Fascicoli persistenti** su disco.
8. **Ricerca**: ibrida (significato + parole esatte) con citazioni “File X, pagina N”.
9. **Modello predefinito automatico in base alla RAM** (≥15 GB → gemma4:12b; ≥12 GB → qwen3.5:9b; meno → llama3.2:3b),
   sempre modificabile dall'utente. Contesto (`num_ctx`) ridotto per evitare swap.
10. **Uso personale/interno**: app non firmata con Developer ID (firma ad-hoc), licenze AGPL (Ghostscript, PyMuPDF) accettate.
11. **Nome**: “Forensic Tools”. Icona: `build/icon-source.png` (valigetta + lente con impronta, fornita dall'utente).
12. L'area **PDF deve restare identica a Pdf50** nel comportamento (“è perfetta così”): cambia solo la grafica.

---

## 2. Struttura del repository

```
Forensics AI Offline/            (repository git, branch main)
├── BLUEPRINT.md                 questo documento
├── main.py                      ingresso: env → Ollama → Flask → finestra nativa
├── requirements.txt             dipendenze Python (runtime 3.11)
├── server/
│   ├── runtime.py               percorsi, strumenti inclusi, Ollama privato, scelta modello, stato sistema
│   ├── app.py                   create_app(): UI statica + API fascicoli/ricerca/stato
│   ├── jobs.py                  job in background + stream SSE (protocollo Pdf50)
│   ├── store.py                 archivio fascicoli/documenti su disco
│   ├── pipeline.py              acquisizione documenti → PDF → OCR → pagine → indice
│   ├── search.py                indice FTS5+embedding, ricerca ibrida, risposta con citazioni
│   ├── pdf_area.py              blueprint Flask: motore Pdf50 (pipeline + post-elaborazione)
│   └── forensic_area.py         blueprint Flask: analisi forense, grafo, chat, dossier, export
├── core/                        motore di Pdf50 copiato (converter, ocr, p7m, merge, split, compress, extract)
├── forensic/                    motori storici: ai_engine, graph_manager, ftm_engine, parser, logger
├── ui/
│   ├── index.html               struttura: toolbar, sidebar fascicolo, 3 aree
│   ├── app-icon.png             icona 256 px per la toolbar
│   ├── css/app.css              design system (token, controlli, card, popover, modali, markdown)
│   ├── css/areas.css            stili specifici delle tre aree
│   ├── js/app.js                nucleo FT: API, SSE, aree, fascicolo, modelli, drop, popover/modali/toast
│   ├── js/pdf.js                porting di static/js/app.js di Pdf50 (oggetto globale PDF)
│   ├── js/ricerca.js            chat Ricerca (oggetto RC)
│   ├── js/forensic.js           area Forensic (oggetto FX)
│   └── vendor/                  marked 12.0.2, DOMPurify 3.1.6, vis-network 9.1.2, Material Symbols Rounded woff2
├── build/
│   ├── icon-source.png, AppIcon.icns
│   ├── bundle_tools.py          copia tesseract/gs/pango da conda-forge nel runtime dell'app
│   ├── launcher.c               eseguibile nativo del bundle (§3.4)
│   └── build_app.sh             assemblaggio dist/Forensic Tools.app (+ --zip sulla Scrivania)
├── models/                      modelli Ollama (NON in git, ~16 GB)
├── lib/Ollama.app               runtime Ollama (NON in git; si usa Contents/Resources/ollama)
└── wheels/                      vecchio archivio wheel (NON in git; usato solo come ripiego)
```

La vecchia app Streamlit (`app.py`, `start.sh`, `setup_environment.sh`, launcher e `.app` precedenti) è stata rimossa;
resta nella cronologia git (commit `419ff90`). `README.md` è ancora quello vecchio e va riscritto.
`dist/` (bundle generato) è escluso da git.

---

## 3. Runtime e strumenti inclusi

### 3.1 Layout del bundle (obiettivo)

```
Forensic Tools.app/Contents/
├── Info.plist                   CFBundleName "Forensic Tools", CFBundleIdentifier it.forensictools.app,
│                                LSMinimumSystemVersion 15.0, LSArchitecturePriority arm64, icona AppIcon
├── MacOS/Forensic Tools         launcher C (vedi 3.4)
└── Resources/
    ├── AppIcon.icns
    ├── app/                     main.py, server/, core/, forensic/, ui/
    ├── runtime/arm64/python/    Python 3.11 portatile con site-packages installati
    ├── runtime/arm64/tools/     bin/{tesseract,gs} lib/*.dylib share/{tessdata,ghostscript}
    ├── ollama/                  contenuto di lib/Ollama.app/Contents/Resources (binario `ollama` + librerie)
    └── models/                  blobs/ manifests/ (gemma4:12b, qwen3.5:9b, llama3.2:3b, embeddinggemma)
```

`server/runtime.py` riconosce il bundle se `APP_DIR.name == "app"` e `Resources/runtime` esiste; in sviluppo
ripiega su `~/.ft-build/tools-arm64` e su `lib/Ollama.app/...` e `models/` del repository.

### 3.2 Python

- **python-build-standalone** 3.11 (astral-sh), asset `cpython-3.11.18+20261110-aarch64-apple-darwin-install_only.tar.gz`.
  Ha `lib/libpython3.11.dylib` (serve al launcher) e SQLite con **FTS5** (verificato).
- In sviluppo è estratto in `~/.ft-build/py-aarch64/python`; le dipendenze si installano con
  `python3 -m pip install -r requirements.txt` direttamente nel suo site-packages (nessun venv).
- Versioni verificate: Flask 3.1.3, pywebview 6.2.1 (pyobjc 13), pymupdf 2.1, ocrmypdf 17.14, weasyprint 70, numpy, duckdb, networkx, ollama.

### 3.3 Tesseract, Ghostscript, pango

- **Fonte: conda-forge `osx-arm64`**, non Homebrew. Motivi scoperti: Homebrew installato fuori da `/opt/homebrew`
  (serve sudo, non disponibile) compila tutto dal sorgente; inoltre Homebrew non pubblica più bottle x86.
  I pacchetti conda-forge usano `@rpath` + `LC_RPATH @loader_path/../lib`, quindi sono spostabili senza
  riscrivere gli install name.
- Comandi (micromamba scaricato da `https://micro.mamba.pm/api/micromamba/osx-arm64/latest`):
  ```bash
  ./bin/micromamba create -y -r ~/.ft-build/mamba -p ~/.ft-build/conda-arm64 \
      --platform osx-arm64 -c conda-forge tesseract ghostscript pango
  python3 build/bundle_tools.py ~/.ft-build/conda-arm64 ~/.ft-build/tools-arm64
  ```
- `build/bundle_tools.py`: copia `bin/tesseract`, `bin/gs` e la **chiusura delle dipendenze** (`otool -L`)
  più le librerie che weasyprint apre con `dlopen` (gobject, pango, harfbuzz, harfbuzz-subset, fontconfig, pangoft2);
  crea gli **alias** `libpango-1.0.dylib` e `libpangoft2-1.0.dylib` (weasyprint cerca quei nomi);
  scarica **tessdata_best** `ita` e `eng` (8,6 MB + 15 MB) da `github.com/tesseract-ocr/tessdata_best`
  (in caso di errore usa i modelli “fast” di conda), copia `osd`, `configs`, `tessconfigs`, `pdf.ttf`
  e `share/ghostscript`; firma ad-hoc tutto. Risultato ≈127 MB.
- Variabili impostate da `runtime.setup_environment()`: `PATH` (tools/bin in testa), `TESSDATA_PREFIX`,
  `GS_LIB`, `FONTCONFIG_FILE` (generato in `~/Library/Caches/Forensic Tools/fontconfig/fonts.conf` con i font di
  sistema), `DYLD_FALLBACK_LIBRARY_PATH` (tools/lib), `OLLAMA_HOST`.
- **Attenzione**: `DYLD_FALLBACK_LIBRARY_PATH` viene letto da dyld **solo all'avvio del processo**. Per questo
  il launcher deve impostarlo e poi rieseguire se stesso (3.4). In sviluppo va esportato nella shell prima di
  lanciare Python.

### 3.4 Launcher nativo (fatto: `build/launcher.c`)

`build/launcher.c`, compilato `clang -arch arm64 -O2 -o "Forensic Tools" launcher.c`:
1. Ricava `Resources/` da `_NSGetExecutablePath`.
2. Se `FT_LAUNCHED` non è impostata: imposta `PYTHONHOME=Resources/runtime/arm64/python`,
   `DYLD_FALLBACK_LIBRARY_PATH=Resources/runtime/arm64/tools/lib:/usr/lib`, `PYTHONDONTWRITEBYTECODE=1`,
   `FT_LAUNCHED=1` e fa `execv` di se stesso con argomenti `[exe, "-I", "Resources/app/main.py"]`
   (scarta argomenti `-psn_*` di LaunchServices).
3. Altrimenti `dlopen("…/python/lib/libpython3.11.dylib")` e chiama `Py_BytesMain(argc, argv)`.
   Così il processo resta `Contents/MacOS/Forensic Tools`, cioè `NSBundle.mainBundle` è l'app: nome nel Dock e
   nel menu, icona corretta. Il passaggio degli argomenti fa funzionare anche i sottoprocessi Python
   (`sys.executable` = launcher, es. multiprocessing di ocrmypdf o `python -m docx2pdf`).
4. Firma ad-hoc del bundle intero: `codesign --force --deep -s - "Forensic Tools.app"`.

### 3.5 Ollama (avviato in un thread: la finestra non lo attende)

- Si usa il binario universale `lib/Ollama.app/Contents/Resources/ollama` (`ollama serve`), **non** `open -a`
  (che non passa le variabili d'ambiente). Porta privata **127.0.0.1:11439**, così non interferisce con un
  Ollama di sistema.
- Variabili: `OLLAMA_MODELS=<Resources>/models`, `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MAX_LOADED_MODELS=2`
  (chat + embedding), `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0`, `OLLAMA_KEEP_ALIVE=15m`.
  Log in `~/Library/Logs/Forensic Tools/ollama.log`. Il processo viene chiuso all'uscita (`atexit`).
- Modelli: `gemma4:12b` (predefinito, runner MLX, nvfp4), `qwen3.5:9b`, `llama3.2:3b`, **`embeddinggemma`** (embedding multilingue, ~620 MB,
  scaricato con `OLLAMA_MODELS=$PWD/models ollama pull embeddinggemma` usando il binario incluso).
- Prefissi embeddinggemma: documenti `"title: none | text: …"`, query `"task: search result | query: …"`.
- `runtime.context_budget(model)`: gemma4/qwen3.5 → 8192 (16384 con ≥24 GB); altri 8192. `runtime.chat_extra(model)` passa
  `think=False` ai modelli con capacità «thinking» (letta da `/api/show`).

### 3.5b Portabilità (verificata) e requisiti del Mac di destinazione

- **Requisiti**: Mac Apple Silicon (M1 o successivi), **macOS 15 Sequoia o successivo**, circa 17 GB liberi, RAM consigliata ≥ 16 GB.
  La soglia macOS 15 deriva da `pikepdf` (dipendenza di ocrmypdf, compilato con minos 15.0); Ghostscript conda richiede 14.5,
  Ollama 14.0, Python e Tesseract 11.0. Le librerie MLX “v4” di Ollama (minos 26.2) vengono caricate solo dove supportate.
- **Nessuna dipendenza dal Mac di build**: nessun percorso assoluto nel bundle (verificato con grep e `otool -L`; gli script
  `python/bin/*` con shebang assoluti vengono eliminati in build). Font usati da fpdf2/fontconfig: font di sistema presenti
  in ogni macOS.
- **Prova eseguita**: app clonata in un'altra cartella, `~/.ft-build` rinominata, avvio → OCR di un PDF scansionato,
  indicizzazione, risposta della Ricerca con «File, pagina»: tutto con le sole risorse interne.
- **Gatekeeper**: l'app ha firma ad-hoc (non notarizzata). Se arriva da AirDrop/download/email è in quarantena: al primo avvio
  usare clic destro → Apri (o Impostazioni di Sistema → Privacy e sicurezza → “Apri comunque”), oppure
  `xattr -dr com.apple.quarantine "Forensic Tools.app"`. Copiata da disco esterno di norma non serve.
- **Primo avvio di una copia nuova**: macOS verifica il sigillo dell'intero bundle (16 GB, modelli inclusi): può richiedere
  1–2 minuti. Per questo la finestra si apre subito e Ollama parte in un thread; i moduli Python sono precompilati in build
  (`compileall`) perché il bundle firmato è in sola lettura (`PYTHONDONTWRITEBYTECODE=1`).

### 3.6 Dati utente

- Fascicoli: `~/Library/Application Support/Forensic Tools/fascicoli/<fid>/` (vedi §5).
- Preferenze: `~/Library/Application Support/Forensic Tools/stato_app.json`
  (`fascicolo_corrente`, `model`, `area`, `sidebar_hidden`).
- Log: `~/Library/Logs/Forensic Tools/` (`forensic_YYYY-MM-DD.log`, `ollama.log`).
- Cache: `~/Library/Caches/Forensic Tools/` (fontconfig, storage WebKit).

---

## 4. Backend

### 4.1 `main.py`
1. `runtime.setup_environment()` **prima** di importare webview/ollama.
2. `webview.settings`: `DRAG_REGION_SELECTOR=".drag"`, `DRAG_REGION_DIRECT_TARGET_ONLY=True`
   (solo l'elemento `.drag` stesso trascina la finestra, non i pulsanti contenuti), `ALLOW_DOWNLOADS=True`.
3. `runtime.start_ollama()`; Flask su porta libera in un thread (`threaded=True`).
4. `webview.create_window("Forensic Tools", url, js_api=NativeAPI(), width=1440, height=920, min_size=(1100,700),
   background_color` scuro/chiaro secondo `defaults read -g AppleInterfaceStyle`, `text_select=True`).
5. All'evento `shown` (e a ogni cambio di tema, tramite `NativeAPI.set_appearance(dark)`), via PyObjC su
   `window.native` (NSWindow): `setTitlebarAppearsTransparent_(True)`, `setTitleVisibility_(1)` (titolo nascosto),
   `setTitlebarSeparatorStyle_(1)` (nessun separatore), `setAppearance_` Aqua/DarkAqua e `setBackgroundColor_` uguale
   al colore pieno della toolbar (`--toolbar-solid`: #F6F6F8 chiaro, #28282A scuro). La barra nativa con i semafori
   resta sopra la toolbar HTML e appare come un'unica toolbar unificata.
   **Non usare `NSWindowStyleMaskFullSizeContentView`**: WKWebView finisce sotto la barra del titolo e la parte alta
   dell'interfaccia viene tagliata (bug visto e segnalato dall'utente).
6. All'evento `loaded`: `window.dom.document.events.drop += DOMEventHandler(_on_drop, True, True)`.
   pywebview inserisce in ogni file `pywebviewFullPath` (percorso reale, anche cartelle); `_on_drop` chiama
   `FT.onNativeDrop(paths)` in JS.
7. `NativeAPI` (esposta come `window.pywebview.api`): `choose_folder()`, `choose_files(multiple)`,
   `save_file(filename)` → percorso o null, `set_title()`, `zoom()` (doppio clic sulla toolbar → `NSWindow.zoom_`).

### 4.2 `server/jobs.py` — job in background
- `create(kind, label, fid, **meta) → job_id`; `run(job_id, target, *args)` esegue `target(job_id, *args)` in un
  thread, cattura le eccezioni come evento `fatal_error` e chiude con `eos`.
- `emit(job_id, event)` aggiunge `ts`; `progress(job_id, fraction, message)` aggiorna anche lo stato
  riassuntivo per l'indicatore attività.
- `stream(job_id)` → risposta SSE `text/event-stream`, parametro `?cursor=N` per riprendere; ogni evento ha `idx`;
  heartbeat ogni 10 s.
- `active(fid)` → job in corso (`id, kind, label, progress, message, elapsed`); pulisce quelli finiti da più di 1 h.
- Tipi di evento usati: `progress`, `log`, `step`, `scan_done`, `split_progress`, `folder_start`, `done`,
  `fatal_error`, `eos`, `heartbeat`, `docs_changed`, `token` (streaming LLM), `sources` (Ricerca), `graph_fact` (chat forense).

### 4.3 `server/store.py` — archivio su disco
Funzioni: `create/get/rename/delete/list_all/current_or_default/touch`, `new_doc/doc/update_doc/list_docs/
find_doc_by_source/delete_doc`, `save_pages/load_pages/doc_text/doc_pdf`, `load_json/save_json`,
`app_state/set_app_state`. Scritture atomiche (file `.tmp` + `os.replace`), lock rientrante.
Controllo anti path-traversal sugli id (`fdir`, `ddir`).

### 4.4 `server/pipeline.py` — acquisizione nel fascicolo
`expand_paths(paths)`: espande le cartelle ricorsivamente (salta i file nascosti) tenendo le estensioni supportate:
estensioni di Pdf50 (`core.file_scanner.SUPPORTED_EXTENSIONS`) + strutturati
(`.csv .xlsx .xls .xml .ofx .qfx .mt940 .camt .bai2 .json`) + testo (`.txt .log .eml .md`).

`process_document(fid, doc_id, src, job_id, base, weight)`:
1. Copia l'originale in `documenti/<id>/originale<ext>`.
2. `.p7m` → `core.p7m_handler.extract_p7m` e si prosegue sul contenuto (`firmato=True`).
3. **Strutturati**: testo da `forensic.parser.analizza_ed_estrai`; pagine = un foglio Excel per pagina
   (etichetta `Foglio «Nome»`) oppure sezioni da 3000 caratteri (`Sezione N`); per csv/xlsx/xls genera anche un PDF
   di visualizzazione (senza OCR).
4. **Testo semplice**: sezioni da 3000 caratteri.
5. **Altro**: `core.converter.convert_to_pdf` → testo per pagina con PyMuPDF; **OCR solo se** ci sono pagine con
   meno di 40 caratteri (`core.ocr_processor.apply_ocr`, un OCR alla volta tramite semaforo), poi rilettura delle pagine;
   salva `documento.pdf`. Se la conversione di un `.docx` fallisce, ripiega sul testo da python-docx.
6. Salva `pagine.json`, aggiorna i metadati e indicizza (`search.index_document`). Stato finale `pronto`,
   oppure `avviso` (nessun testo) o `errore` (messaggio).

`ingest_job(job_id, fid, paths)`: crea subito tutti i record (`stato=in_coda`, visibili nella sidebar), sostituisce i
documenti con la stessa sorgente, li elabora in sequenza ed emette `docs_changed`.
`register_pdf(fid, source, ready_pdf)`: usata dall'area PDF per registrare un file già convertito e passato all'OCR
(nessun secondo OCR). `index_pending_job(job_id, fid, doc_ids)`: indicizza i documenti registrati.

### 4.5 `server/search.py` — Ricerca
- **Indice** `index.sqlite` per fascicolo: tabella `chunks(id, doc_id, page, label, text, emb BLOB float32 normalizzato)`
  + `chunks_fts` FTS5 a contenuto esterno (`tokenize='unicode61 remove_diacritics 2'`) con trigger di insert/delete.
- **Chunking**: passaggi da ~1100 caratteri con sovrapposizione di 180, tagliati a fine frase/paragrafo, **sempre
  dentro una singola pagina** (così la citazione di pagina è esatta).
- Embedding a lotti da 24 via `client.embed(model="embeddinggemma")`; senza modello di embedding resta solo la
  ricerca per parole (`semantico=False` sul documento).
- `search(fid, query, k=10, doc_ids, per_doc=5, termini, min_k=3)` (rifatta dopo le prove con l'utente):
  - FTS5 `bm25` top 80 su domanda + termini: ogni parola anche **per radice** (`_stem`: «acquisito» → `"acquis"*`,
    trova acquisizione/acquisto); senza stopword italiane.
  - **Correzione dei nomi** (`correggi`): parole della domanda assenti dall'indice → parola più simile del
    vocabolario FTS (`fts5vocab`, `difflib` cutoff 0.8; «mannelli» → «manelli»). Le forme corrette si
    **aggiungono** alla ricerca, non sostituiscono (altrimenti «soldi» diventerebbe «soli»).
  - coseno embedding top 80 (peso RRF 1.2), fusione RRF k=60.
  - **Numero di passaggi variabile**: oltre i primi 3, si tiene un passaggio solo se il coseno è entro
    `SOGLIA_SIM=0.12` dal migliore o se è tra i primi 5 per parole chiave. Prima erano sempre 12: l'utente
    lo ha notato («perché sempre 12 passaggi?») e il rumore peggiorava le risposte.
  - passaggi consecutivi della stessa pagina vengono **uniti** (`_unisci`, toglie la sovrapposizione).
- `answer_job(job_id, fid, domanda, model, doc_ids)`:
  - `riformula()`: chiamata JSON breve al modello → domanda autonoma (risolve «l'ha acquisita?» e le correzioni
    dell'utente) + 3–8 termini di ricerca con sinonimi giuridico-societari;
  - `k = clamp(4, 10, budget_chars // 2200)`;
  - storia passata **dentro il messaggio utente** come “CONVERSAZIONE PRECEDENTE (può contenere errori)”, senza
    citazioni; più “(Domanda completa: …)” e le eventuali correzioni dei nomi;
  - prompt di sistema (`SYSTEM`, 10 regole): leggere tutti i passaggi; se «quando» la risposta inizia con la data;
    se il fatto non esiste con quel nome riportare i fatti equivalenti in ordine cronologico e dirlo; **ogni data o
    importo va preso dal passaggio che lo riferisce a quel fatto**; `[n]` dopo ogni dato; niente analisi;
  - `temperature=0`, `num_predict=1200`, `think=False` per i modelli con capacità «thinking» (`runtime.chat_extra`);
  - post-elaborazione deterministica `cita()`: `[n]` → `(File <nome>, pagina N)`;
  - **citazioni letterali** `estrai_citazioni(grezzo, fonti)`: per ogni affermazione (testo prima di ogni gruppo
    `[n]`) si sceglie nel passaggio n la frase (o due frasi consecutive, con penalità) che condivide più date/importi
    (peso 3), nomi propri (2) e parole (1, per radice); soglia 2. Risultato: per ogni fonte citata
    `{riferimento, doc_id, pagina, citazioni:[frasi esatte]}` → evento `done.citazioni` e salvato nel messaggio.
    Le frasi sono copiate dal documento, quindi non possono essere inventate dal modello.
  - Se non trova passaggi risponde senza chiamare il modello.
- Storia in `ricerca.json` (`{"messaggi":[{role, content, fonti?, citazioni?, modello?, secondi?}]}`).

### 4.5b Scelta del modello (prove sulle domande reali dell'utente, novembre 2026)
Banco di prova: fascicolo reale di 10 documenti; 17 domande con fatti attesi verificati leggendo gli atti (semplici,
conversazione con domande di seguito, refusi nei nomi, incrociate, trabocchetto) + 12 domande nuove di controllo.
| Modello | Fatti corretti | s/domanda | Note |
|---|---|---|---|
| gemma4:12b | 27/29, poi 29/29 dopo la regola 3 del prompt; 21/21 sul set di controllo | ~30 | **mai** date o cariche attribuite al fatto sbagliato; prudente |
| qwen3.5:9b | 27/29 | ~21 | più rapido ma attribuisce date del Prato ad Alpha, cariche sbagliate |
| qwen2.5:14b | 9/11 (set ridotto) | ~55 | vecchio (2024), swap su 16 GB, inventava dettagli («Mario Politano») → rimosso |
| qwen2.5:7b | — | — | stessa generazione, rimosso |
Il punteggio per parole chiave non basta: le risposte vanno lette, perché l'errore pericoloso in ambito forense è il
dato vero attribuito al fatto sbagliato. Gli script di prova sono descritti in §9.

### 4.5c Suggerimento sotto «non risulta» (richiesta dell'utente)
Se la risposta contiene «non risulta/non sono presenti…», `avviso_non_risulta()` aggiunge un avviso (campo `avviso`
del messaggio, banner arancione con icona `spellcheck`): «Forse intendevi «Manelli» (hai scritto «mannelli»)» solo per
correzioni che negli atti sono **nomi propri** (`_nome_proprio`: la parola compare con l'iniziale maiuscola), elenco
delle parole della domanda assenti da tutti i documenti (`parole_assenti`), invito a controllare nomi/sigle/date o a
usare un sinonimo.

### 4.5d Lezioni dai documenti reali (visure CCIAA, atti registrati, bilanci depositati — 3.447 pagine)
Prove fatte con le raccolte reali dell'utente («PDF per IA»: CCIAA Tutte, Atti Registrati Tutti, Bilanci). Esito
finale su Gemma 4 12B: 19/19 fatti corretti sui documenti grezzi; sulle relazioni 25/29 e 20/21 al punteggio
automatico, quasi tutti falsi allarmi (date in altro formato). Unico errore residuo noto: «quando avviene
l'acquisizione di Alpha?» → «non risulta» (il modello si irrigidisce sulla parola; la domanda successiva funziona).
- **OCR (core/ocr_processor.py)**: `skip_text` di ocrmypdf saltava le **scansioni con timbro digitale** del Registro
  Imprese (testo vero «Archivio Ufficiale delle C.C.I.A.A.» sopra un'immagine): ~630 pagine illeggibili, anche in
  Pdf50 originale. Ora `pagine_da_ocr()` sceglie le pagine: < 40 caratteri, oppure immagine ≥ 50% della pagina con
  < 1.500 caratteri, oppure `testo_illeggibile()` (font con codifica errata, es. «VFDGt HQWUR» = «scad. entro»:
  poche stopword o molti token misti). OCR **forzato solo su quelle pagine** (`force_ocr=True, pages=…`).
- **Avanzamento OCR reale**: plugin `core/ocr_progress.py` (hook `get_progressbar_class`, caricato per **nome di
  modulo** `core.ocr_progress`, non per percorso: altrimenti è un'altra copia del modulo e la callback non arriva)
  → «OCR italiano · pagina x di y» nel fascicolo e nell'area PDF. `OMP_THREAD_LIMIT=1`.
- **Avvisi**: «PDF non leggibile in N pagine su M … OCR italiano in corso con il motore di Pdf50» (log warning),
  «✓ OCR completato» / «✗ OCR non riuscito»; meta del documento `pagine_ocr` → «OCR su N pag.» nella barra laterale.
- **Barra per documento**: `meta.json` ha `progresso` (0..1) aggiornato da pipeline e indicizzazione; la barra
  laterale mostra messaggio + percentuale + barra sottile e si aggiorna ogni 1,5 s finché un documento non è pronto,
  anche se il lavoro è partito da un altro processo.
- **Parole spezzate** a fine riga negli atti OCR («DI-\nLETTANTISTICA», «Regi- stro») ricomposte da `_ricomponi()`
  prima dell'indicizzazione.
- **Soggetto del brano**: ogni brano di una pagina con **timbro ufficiale** del Registro Imprese inizia con
  `⟦RAGIONE SOCIALE · C.F. …⟧` (`_TIMBRI`: «estratto dal Registro Imprese in data … / NOME / Codice Fiscale …»,
  «Bilancio aggiornato al … / NOME / Codice fiscale: …», «ID: … / data / NOME SPA» degli atti; nome anche su due
  righe; ragione sociale pulita da `mappa_codici_fiscali()`). **Mai dal testo libero**: nelle relazioni il primo
  codice fiscale citato non è il soggetto (prova fallita: il modello rispondeva «non risulta»). Le citazioni
  tolgono l'intestazione; il prompt spiega che indica la società della pagina.
- **Dizionario** `_SINONIMI` ricavato dalle diciture reali (cariche: «NOMINA CARICA E/O QUALIFICA», «CESSAZIONE
  DALLA CARICA», «POTERI ATTRIBUITI», «institore»; soci: «comunicazione elenco soci», «trasferimento ed altre
  operazioni su quote»; bilancio: «Totale valore della produzione», «Utile (perdita) dell'esercizio», «esigibili
  oltre l'esercizio successivo», «Lettera di Patronage», «Dati sull'occupazione»; tribunale; PEC; rating…).
  Radice con `$` = parola esatta. Attenzione alle radici ambigue (errori trovati: «cost» prendeva «costituzione»,
  «soci» prendeva «società», «controll» sia partecipazioni sia sindaci, «certific» la revisione).
  `espansioni()` prende un termine per gruppo a giro, massimo 8. Le espansioni vanno in una **lista FTS separata
  con peso 0,6** (mescolate alla domanda la coprivano) e nella seconda interrogazione per significato.
  Glossario delle diciture anche nel prompt `RIFORMULA`.
- **Situazione attuale** («oggi», «attuale», «in carica»…): lista FTS che premia le pagine di riepilogo delle visure
  («DATI ANAGRAFICI», «impresa in cifre», «elenco amministratori»…) con i nomi della domanda; regola 11 del prompt
  (dato più recente con data di ciascuna fonte, i vecchi come precedenti).
- **Seconda lettura**: se la risposta è «non risulta» ma i passaggi contengono nomi propri della domanda, il modello
  rilegge con `RILETTURA`; si tiene la nuova risposta solo se contiene riferimenti [n].
- **Nomi storpiati dal modello** («Humaniva» per «Humanativa»): `correggi_nomi_risposta()` sostituisce le parole con
  iniziale maiuscola assenti dal vocabolario con il nome proprio quasi identico degli atti (difflib ≥ 0,85).
- **Colonne dei prospetti di bilancio** (regola 12 del prompt): prima colonna = esercizio del bilancio, seconda =
  esercizio precedente. Senza la regola il modello attribuiva al 2025 il valore del 2024 (errore trovato sui debiti
  tributari di Alpha). Batteria «erario / variazioni / trust / sintesi CMC-Manelli»: 10 risposte su 11 corrette dopo
  la regola; la sintesi è corretta ma incompleta (6 passaggi letti per volta).
- Tempi misurati (M1 Pro 16 GB): acquisizione di 3.447 pagine con ~700 pagine di OCR in 25,7 min; ~11k brani;
  reindicizzazione ~9 min; risposta ~35–40 s.

### 4.6 `server/pdf_area.py` — motore Pdf50
Generato copiando **letteralmente** da Pdf50 `app.py` le funzioni `_convert_and_ocr`, `_save_or_split`,
`_run_unified`, `_run_per_folder` e le route `/api/post/*`, con queste sole modifiche:
`_emit`→`jobs.emit`, `_is_cancelled`→`jobs.is_cancelled`, stato del job via `jobs.meta`, prefisso URL `/api/pdf/`,
e un hook dopo l'OCR di ogni file: `_register_in_fascicolo(job_id, src, ocr_pdf)` (se l'opzione
“Aggiungi al fascicolo” è attiva); a fine pipeline `_index_registered` avvia l'indicizzazione.
Route aggiunte: `POST /api/pdf/scan {path}`, `POST /api/pdf/prepare-files {paths}` (PDF singolo → modalità PDF
diretta; altrimenti symlink in una cartella temporanea), `POST /api/pdf/cleanup-temp`, `POST /api/pdf/start`
(`source_path, output_path, mode, folder_name, source_is_temp, fid, add_to_fascicolo`), `GET /api/pdf/system-info`.
Post-elaborazione: `/api/pdf/post/{compress,split-size,split-ranges,page-count,extract-text}` (identiche a Pdf50).

### 4.7 `core/` — motore Pdf50 (copiato) e modifiche
Copiato dal repository Pdf50. Modifiche a `core/converter.py` (bug reali):
1. **fpdf2 ≥ 2.7**: `multi_cell(0, …)` lasciava il cursore al margine destro (“Not enough horizontal space”).
   Aggiunto `new_x="LMARGIN", new_y="NEXT"` a ogni `multi_cell`.
2. **Unicode**: i font core Helvetica sono solo Latin-1 (“€” mandava in errore la conversione XLSX, e l'errore veniva
   nascosto). Aggiunti `_new_fpdf()` (registra Arial di sistema da `/System/Library/Fonts/Supplemental` come font
   `UNI`) e `_set_font()`; sostituiti tutti gli `FPDF(...)`/`set_font('Helvetica', …)`. Errori XLSX ora riportati.
3. **DOCX**: nuovo passo 2, *mammoth → HTML → weasyprint* (usa pango incluso, conserva titoli, elenchi e tabelle),
   prima del ripiego *mammoth → testo → fpdf2*. Ordine: Word (docx2pdf, se installato) → weasyprint → fpdf2.
Test eseguiti: DOCX, XLSX (con €), TXT, PNG → PDF; OCR italiano su scansione sintetica (testo riconosciuto
perfettamente); compressione Ghostscript.

### 4.8 `forensic/` — motori storici adattati
- Import di pacchetto (`from forensic.logger import log`, ecc.); log in `~/Library/Logs/Forensic Tools`, senza
  handler su console (eliminava le righe duplicate).
- `graph_manager.py`: rimossa la dipendenza pyvis; `genera_html_mappa`/`esporta_grafo_html` sostituite da
  **`dati_vis()`** → `{nodi:[{id,label,tipo,cf_piva,fonti,size}], archi:[{id,from,to,label,dettagli,fonte,valore}]}`.
- `ai_engine.py`:
  - client Ollama privato (`runtime.client()`) e `_opzioni(model, …)` con `num_ctx` da `context_budget`;
  - rimossi i parametri fissi “Metal M1 Pro”;
  - **timer di sicurezza calcolato dal primo token**, non dall'avvio. Prima il dossier veniva interrotto durante
    la lettura dell'input (log reale: “1 token in 317 s”). Limiti di generazione: blocco 240 s, deduzioni 300 s, dossier 900 s;
  - **budget di caratteri** calibrato sul contesto: `caratteri_per_contesto(model, riserva_token)` ≈ (ctx − riserva) × 2,6;
    l'estrazione ri-spezza i blocchi, il dossier divide il budget fra i documenti, le deduzioni troncano di conseguenza;
  - rimossa la scrittura di `logs/ultimo_dossier_unificato.md` (percorso relativo).

### 4.9 `server/forensic_area.py`
- Stato in `forensic/stato.json`: `{ordine:[doc_id], storico:[{doc_id,file,analisi,caratteri,secondi,modello,timestamp}],
  chat:[…], dossier, dossier_ts, dossier_modello}`; estrazioni grezze dell'IA in `forensic/estrazioni/<doc_id>.json`.
- **Il grafo non viene serializzato**: `grafo(fid)` lo ricostruisce rigiocando `aggiungi_dati` sulle estrazioni salvate,
  nell'ordine di analisi (così si rigenerano anche FtM, DuckDB e timeline). Cache in memoria per fascicolo.
- Route (`<fid>` = fascicolo):
  `POST /api/forensic/<fid>/analyze {doc_ids?, model}` (senza `doc_ids` analizza i documenti pronti non ancora analizzati),
  `POST …/reset`, `GET …/overview`, `GET|POST|DELETE …/chat`, `GET|POST …/dossier`, `GET …/graph` (+ `cicli`),
  `GET …/patterns` (`centralita, ubo, finanza, schemi`), `GET …/timeline`, `GET …/registry`
  (`trasversali, soggetti, ftm`), `POST …/sql {query}`, `POST …/export {tipo, path}` con
  `tipo ∈ ftm | cytoscape | mermaid_td | mermaid_lr | dossier | sessione`.
- Chat forense: stessa logica deterministica di prima (riconoscimento dei soggetti, `analizza_contatti` per contatti,
  `calcola_partecipazioni` per quote/cariche), il riscontro viene emesso come `graph_fact`; risposta in streaming.
- I messaggi di avanzamento passano da `_pulisci()` (rimuove emoji e “[Fase x/y]”).

### 4.10 `server/app.py` — altre API
`GET /` (index.html), `GET /ui/<file>`, `GET /api/status`, `GET /api/models`, `GET|POST /api/prefs`,
`GET /api/jobs/active?fid=`, `GET /api/jobs/<id>/stream`, `POST /api/jobs/<id>/cancel`,
`GET|POST /api/fascicoli`, `GET|PATCH|DELETE /api/fascicoli/<fid>`, `GET|POST /api/fascicoli/<fid>/documenti`
(POST `{paths}` → job di acquisizione), `DELETE …/documenti/<doc>`, `POST …/documenti/<doc>/reprocess`,
`GET …/documenti/<doc>/pdf`, `GET …/documenti/<doc>/pagine`, `POST …/documenti/<doc>/apri` (Anteprima),
`GET|DELETE /api/ricerca/<fid>`, `POST /api/ricerca/<fid>/ask {question, model, doc_ids?}`,
`POST /api/ricerca/<fid>/cerca {query}` (solo passaggi), `POST /api/reveal {path}` (Finder).

---

## 5. Formati su disco (fascicolo)

```
fascicoli/<fid>/
  fascicolo.json                 {id, nome, creato, aggiornato}
  documenti/<doc_id>/
    meta.json                    {id, nome, sorgente, estensione, stato: in_coda|elaborazione|indicizzazione|pronto|avviso|errore,
                                  messaggio, pagine, caratteri, pagine_senza_testo[], ocr, pdf, firmato, indicizzato,
                                  semantico, passaggi, analizzato, aggiunto, origine?}
    originale.<ext>              copia del file sorgente
    documento.pdf                PDF ricercabile (se disponibile)
    pagine.json                  [{n, label: "Pag. 3" | "Foglio «X»" | "Sezione 2", text}]
  index.sqlite                   chunks + chunks_fts (WAL)
  ricerca.json                   conversazione Ricerca
  forensic/stato.json            vedi 4.9
  forensic/estrazioni/<doc>.json {entita:[{id,tipo,cf_piva}], relazioni:[{sorgente,destinazione,tipo,dettagli,valore_numerico}]}
```

---

## 6. Interfaccia (Apple HIG + Material Symbols)

### 6.1 Design system (`ui/css/app.css`)
- Font di sistema (`-apple-system`, SF Pro Text/Display), corpo 13 px come macOS, `font-variant-numeric: tabular-nums`
  per i numeri.
- **Token** per chiaro/scuro: `--window --toolbar --sidebar --content --elevated --grouped --label --label-2/3/4
  --separator(-strong) --fill(-2,-hover) --accent(#007AFF / #0A84FF) --green --orange --red --purple --teal --indigo`
  (+ varianti `-soft`), ombre `--shadow-1/2/pop`. Tema: Sistema / Chiaro / Scuro (`data-theme` su `<html>`,
  salvato in localStorage).
- Materiali: toolbar e sidebar traslucide (`backdrop-filter: saturate(180%) blur(…)`), separatori da 0,5 px.
- Componenti: `.btn` (primary/plain/danger, lg/xl), `.icon-btn`, `.segmented`, `.switch` (stile macOS),
  `.input`, `.card`, `.stat` (tile), `.chip`, `.list`, `table.grid`, `.progress` (anche indeterminata), `.spinner`,
  `.empty` (stati vuoti con icona), `.banner`, `.popover` + `.menu-item` (evidenziazione con l'accento come i menu
  macOS), `.modal` (+ `.large`), `.toast`, `.drop-zone`, `.md` (markdown, con `.ref` per i riferimenti).
- Icone: `<span class="ms">nome</span>`; `.fill` per la versione piena (stato attivo), dimensioni `.xs .sm .lg .xl .xxl`.
  Font `ui/vendor/material-symbols-rounded.woff2` (asse variabile FILL/wght/GRAD/opsz).
- Testo non selezionabile di default (come un'app nativa); `.selectable` e `.md` selezionabili.

### 6.2 Struttura
- **Toolbar** (66 px sotto la barra nativa, stesso colore pieno; area di trascinamento `.drag`, doppio clic = zoom): a sinistra il pulsante sidebar e il marchio
  (solo la scritta “Forensic Tools”, 26 px bold, senza icona: richiesta dell'utente); al centro le **tre tab giganti** (segmented control grande: icona in riquadro colorato,
  titolo, sottotitolo; colore per area: PDF rosso, Ricerca blu, Forensic viola); a destra l'indicatore attività
  (spinner + job), il selettore modello e le impostazioni (tema e stato dei motori offline).
- **Sidebar Fascicolo** (290 px, nascondibile con ⌘⇧S): selettore del fascicolo (menu: elenco, nuovo, rinomina,
  elimina), pulsanti “File” e “Cartella”, elenco documenti (icona per tipo, nome, metadati “N pag. · OCR · firmato”,
  stato: spinner / spunta / spunta piena se analizzato / avviso / errore), menu contestuale (visualizza, apri con
  Anteprima, mostra nel Finder, rielabora, rimuovi), piè di pagina (archiviazione locale, elaborazioni, tipo di ricerca).
  Trascinare file o cartelle sulla sidebar (o su qualsiasi area tranne la drop zone del PDF) li aggiunge al fascicolo.
- **Visualizzatore documento** (modale grande): PDF in iframe alla pagina citata (`#page=N`) + pannello con il testo
  riconosciuto e le parole del passaggio evidenziate; pulsante “Apri con Anteprima”.
- Scorciatoie: ⌘1/⌘2/⌘3 per le aree, ⌘O aggiungi file, ⌘⇧S sidebar, Esc chiude le modali.

### 6.2b Avanzamento e log (requisito dell'utente: ogni elaborazione ha barra con percentuale all'1% e log errori)

- Componente unico `progressBlock(id, label, frac, msg, actions)` + `setProgress(el, frac, msg)` in `app.js`
  (titolo, percentuale arrotondata all'unità, barra, messaggio, azioni “Log”/“Annulla”).
- Dove compare: sidebar (acquisizione e indicizzazione nel fascicolo), menu Attività in toolbar (in corso + completate di recente
  con conteggio errori/avvisi), area PDF (percentuale complessiva pesata sulle 5 fasi e sulle sottocartelle, oltre alla barra per
  file originale di Pdf50; operazioni dirette), Ricerca e chat forense (fasi: passaggi trovati → lettura → token generati),
  analisi forense, dossier (il motore storico riporta 0,72→1,0: riscalato a 0→1 in `forensic_area._dossier_job`).
- **Finestra di log** `FT.showLog(jobId, titolo)`: stream SSE dall'inizio del job, righe con orario e livello
  (info/successo/avviso/errore colorati), contatori, interruttore “Solo errori e avvisi”. Backend: `jobs.log(job_id, msg, level)`
  usato da pipeline (ogni fase per documento, OCR, pagine senza testo, errori), indicizzazione, analisi forense e dossier;
  le eccezioni non gestite diventano righe di errore. `GET /api/jobs/recent?fid=` elenca i job recenti con errori/avvisi.
- L'area PDF mantiene il proprio pannello log identico a Pdf50 (log comprimibile nel risultato).

### 6.3 Area PDF (`ui/js/pdf.js`, oggetto `PDF`)
Porting di `static/js/app.js` di Pdf50 con **gli stessi id DOM e la stessa logica**. Cambiano solo:
le emoji diventano icone Material; le cartelle si scelgono con il dialogo nativo (`pywebview.api.choose_folder`)
seguito da `/api/pdf/scan`; il trascinamento usa i percorsi reali (`PDF.onNativeDrop(paths)`: una cartella → sorgente;
un PDF → modalità PDF diretta; altri file → `/api/pdf/prepare-files`); le URL hanno il prefisso `/api/pdf/`;
lo stream usa `FT.stream`; c'è lo switch “Aggiungi i documenti anche al fascicolo” (attivo di default); c'è lo switch **“Applica OCR italiano”**
(attivo di default come in Pdf50; spento = i PDF vengono uniti così come sono, parametro `ocr` di `/api/pdf/start`,
documenti registrati nel fascicolo con `ocr=False`; nota: ocrmypdf invalida le firme digitali nei PDF in uscita);
c'è il pulsante “Mostra nel Finder”. Flussi: setup → progresso (5 step: Scansione, Conversione, OCR, Unione,
Salvataggio; barra, file corrente, log) → risultato (statistiche, parti, errori, log comprimibile, post-elaborazione inline).

### 6.4 Area Ricerca (`ui/js/ricerca.js`, oggetto `RC`)
Colonna centrale di 820 px stile chat. Stato iniziale: icona, titolo, frase e suggerimenti di domande. Messaggi
dell'utente in bolle blu a destra; risposta con avatar, testo markdown semplice, riferimenti “(File …, pagina …)”
resi come chip cliccabili che aprono il visualizzatore alla pagina; sotto, **“Da dove proviene la risposta”**: per
ogni fonte citata un riquadro con bordo accento, il riferimento cliccabile (apre il documento alla pagina con la
frase evidenziata) e **tutte** le frasi letterali tra «virgolette» (selezionabili); poi riga meta con pulsante
**Copia** (copia risposta + citazioni, testo semplice e HTML) e modello/tempo; poi “Fonti consultate” comprimibile
(numero, documento, etichetta pagina, estratto). Composer in basso arrotondato con textarea che cresce, invio
con Invio, a capo con Maiusc+Invio, pulsante invia/stop. Barra superiore con l'ambito (“N documenti indicizzati”)
e “Nuova conversazione”. Avviso se nessun documento è indicizzato.

### 6.5 Area Forensic (`ui/js/forensic.js`, oggetto `FX`)
Segmented control secondario: **Panoramica** (tile: entità, relazioni, documenti analizzati, soggetti trasversali,
volumi €, flussi circolari, incongruenze; card “Analizza N documenti nuovi” con avanzamento del job;
report per atto espandibili in markdown), **Chat** (come Ricerca ma con avatar viola e riquadro “Riscontro sul grafo”),
**Dossier CTU** (pulsante compila/aggiorna, progresso con conteggio token, documento in “foglio” markdown,
esporta .md), **Link analysis** (vis-network con colori per tipo, ricerca soggetto, pannello dettagli del nodo,
legenda, cicli evidenziati), **Pattern AML** (tabella centralità, schede UBO con catene, matrice finanziaria,
flussi circolari, incongruenze), **Timeline** (verticale), **Anagrafiche** (soggetti trasversali, registro unificato,
statistiche FtM, console SQL DuckDB), **Esporta** (FtM .ftm.json, Cytoscape .relazioni.json, Mermaid TD/LR,
Dossier .md, Sessione .json → dialogo di salvataggio nativo + `POST …/export`).

---

## 7. Stato di avanzamento

### Fatto e verificato
- [x] Runtime Python 3.11 portatile con tutte le dipendenze (arm64).
- [x] Tesseract (ita/eng best), Ghostscript, pango da conda-forge copiati e funzionanti fuori dall'ambiente conda.
- [x] OCR italiano, compressione Ghostscript, weasyprint, conversioni DOCX/XLSX/TXT/immagini (bug corretti).
- [x] Modello di embedding `embeddinggemma` aggiunto a `models/`.
- [x] Backend completo: runtime, jobs, store, pipeline, search, pdf_area, forensic_area, app.
- [x] **Test end-to-end senza interfaccia** (Flask test client): fascicolo creato; PDF scansionato + XLSX + DOCX acquisiti
      (OCR applicato al solo PDF scansionato), indicizzati con embedding; domanda alla Ricerca con qwen2.5:7b → risposta in
      9 s: “L'amministratore unico di ALFA S.R.L. è MARIO ROSSI, C.F. … (File scan.pdf, pagina 1). Mario Rossi ha
      ricevuto l'importo di € 75.000 (File t.xlsx, foglio «Sheet»).”
- [x] Icona dell'app (`build/AppIcon.icns`), asset vendor locali.
- [x] UI: `index.html`, `css/app.css`, `css/areas.css`, `js/app.js`, `js/pdf.js`, `js/ricerca.js`, `js/forensic.js`.
- [x] `run_dev.sh` e primo avvio reale della finestra (nessun errore lato server).

### Da fare (in ordine)
- [ ] Verifica visiva completa con l'utente (chiaro/scuro, tre aree, trascinamento dal Finder, dialoghi nativi,
      visualizzatore PDF alla pagina citata). Lo screenshot automatico della finestra non è disponibile senza
      il permesso “Registrazione schermo”.
- [x] `build/launcher.c` + `build/build_app.sh`: `dist/Forensic Tools.app` (16 GB) assemblato e avviato con doppio clic:
      launcher → Python incluso → Ollama del bundle sulla porta 11439 con i 4 modelli interni. I modelli sono copiati con
      cloni APFS (`cp -c`); la firma ad-hoc con `--deep` richiede circa un minuto perché sigilla anche i modelli.
      Per aggiornare solo l'interfaccia in sviluppo: `rsync` di `ui/` dentro `Contents/Resources/app/ui/` e di nuovo `codesign`.
- [ ] Zip finale `./build/build_app.sh --zip` (≈16 GB, alcuni minuti).
- [ ] Test sull'app compilata in un account/percorso pulito: nessun accesso a internet (verificare con la rete disattivata),
      acquisizione, OCR, Ricerca, analisi forense, dossier, export, area PDF completa.
- [x] Rimozione dei file della vecchia app Streamlit (recuperabili dal commit 419ff90).
- [ ] Nuovo README per l'utente finale.
- [ ] Facoltativi/futuri: Ricerca limitata a una selezione di documenti (l'API supporta già `doc_ids`); menu dell'app macOS
      (pywebview `menu=`); avviso se la RAM è insufficiente per il 14B; pulizia dei job/cartelle temporanee all'avvio.

---

## 8. Insidie già scoperte (non ripeterle)

1. **Homebrew** senza sudo non installa i bottle (compila tutto); Homebrew non ha più bottle per Intel → usare conda-forge.
2. **PyMuPDF** recente non ha wheel x86_64 (irrilevante ora, ma spiega perché Intel è stato abbandonato).
3. **weasyprint** cerca `libpango-1.0.dylib` / `libpangoft2-1.0.dylib` (senza versione) → servono gli alias.
4. **DYLD_FALLBACK_LIBRARY_PATH** va impostato prima dell'avvio del processo (launcher che rilancia se stesso).
5. **fpdf2**: `multi_cell` richiede `new_x/new_y`; i font core non supportano “€” → font TTF di sistema.
6. **Timer di sicurezza degli LLM**: va misurato dal primo token; con contesti grandi la lettura dell'input (prefill)
   può durare minuti.
7. **14B su 16 GB**: con `num_ctx` 24k e due slot paralleli il Mac usa il disco come memoria → contesto ridotto,
   `OLLAMA_NUM_PARALLEL=1`, cache KV q8_0.
8. **`open -a Ollama.app`** non passa le variabili d'ambiente → avviare direttamente il binario `ollama serve`.
9. **pyvis/CDN e Google Fonts** rompono l'offline → vis-network e font inclusi localmente.
10. Il grafo forense non va serializzato con `esporta_stato/importa_stato` (non ricostruisce FtM): rigiocare le estrazioni.
11. Niente `FullSizeContentView` con pywebview/WKWebView (contenuto tagliato in alto): barra nativa trasparente
    colorata come la toolbar.
12. pywebview: il trascinamento della finestra dalla toolbar HTML richiede `.drag` +
    `DRAG_REGION_DIRECT_TARGET_ONLY=True`; i percorsi dei file trascinati arrivano solo tramite `DOMEventHandler` sul drop
    (`pywebviewFullPath`), non dal `DataTransfer` JavaScript.
13. Le citazioni non vanno fatte scrivere al modello (sbaglia i nomi dei file): il modello usa `[n]`, il server li sostituisce.

---

## 9. Come provare

```bash
# ambiente di sviluppo (una tantum): §3.2 e §3.3
export DYLD_FALLBACK_LIBRARY_PATH=$HOME/.ft-build/tools-arm64/lib:/usr/lib
~/.ft-build/py-aarch64/python/bin/python3 main.py          # FT_DEBUG=1 per l'inspector WebKit
```
Smoke test senza interfaccia: creare un fascicolo con `create_app().test_client()`, `POST /api/fascicoli/<fid>/documenti`
con alcuni file, attendere che `jobs.active(fid)` sia vuoto, poi `POST /api/ricerca/<fid>/ask` e leggere l'evento `done`.

Valutazione della Ricerca (metodo usato in §4.5b; le domande contengono dati del fascicolo, quindi **non** stanno nel
repository): copiare il fascicolo in un fid temporaneo, per ogni domanda `jobs.create` + `search.answer_job(...)` in
sequenza (le domande di una conversazione condividono la storia, le altre la azzerano), confrontare `done.text` con i
fatti attesi (alternative accettabili) e con il testo dei passaggi `sources` per distinguere errori di ricerca da errori
del modello; un modello alla volta (in 16 GB due modelli non stanno insieme in GPU). Leggere sempre le risposte.
