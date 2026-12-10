# Ponte `ias serve` (contratto 1.3.0)

`ias serve` è il processo figlio con cui l'app macOS parla al motore (ADR-0008). Il modulo vive in
`src/immersive_studio/serve/`, fuori da `core/`, e usa la pipeline solo dall'esterno.

```
ias serve --workdir ~/Library/Application\ Support/ImmersiveAIStudio/studio-data
ias serve --write-schema schemas/serve-1.3.0.schema.json   # rigenera lo schema pubblicato
```

## Trasporto

* Un oggetto JSON per riga, UTF-8. Richieste su stdin: `{"id", "method", "params"}` (`id` stringa o
  intero). Sul canale dati (stdout): risposte `{"id", "result"}`, errori
  `{"id", "error": {"code", "message", "data"}}` ed eventi non richiesti `{"event", "data"}`.
* **Canale protetto** (lezione del PR #21): all'avvio stdin e stdout reali vengono duplicati su
  descrittori privati non ereditabili; fd 1 viene dirottato su stderr e fd 0 su `/dev/null`, e
  `sys.stdout` punta a stderr. `print()`, librerie C e sottoprocessi (ffmpeg, `say`, Blender, uv)
  finiscono quindi su stderr e nessun figlio può leggere le richieste. Ogni riga è scritta intera,
  sotto lock, con flush. Tutti i log vanno su stderr.
* Le richieste sono servite su un piccolo pool di thread: le risposte possono arrivare in ordine
  diverso da quello delle richieste, l'`id` le abbina.
* EOF su stdin (o `shutdown`): il server annulla le run attive, attende gli ultimi eventi ed esce con 0.
* I segreti si leggono solo dall'ambiente (`RUNPOD_API_KEY`, ...); i valori delle variabili con
  KEY/TOKEN/SECRET/PASSWORD nel nome vengono oscurati in ogni messaggio in uscita.

## Versione e schema

`hello` restituisce `{"protocol": "1.3.0", "engine": <versione del pacchetto>, "capabilities": [...]}`.
Lo schema completo è `schemas/serve-1.3.0.schema.json`: `$defs/request` per le righe del client,
`$defs/message` per quelle del server, `$defs/results/<metodo>` per i risultati, `$defs/events/<evento>`
per i dati degli eventi. È generato dal codice (`serve/schema.py`); test e CI falliscono se la copia
nel repo non è aggiornata. Un cambio incompatibile alza la versione maggiore e il nome del file.

**1.1.0** (aggiunta compatibile con 1.0.0): la stima è divisa in voce, musica e render
(`breakdown`), con `audio_uncalibrated` e `run_spent_eur`; il controllo di approvazione scatta per
qualunque componente a pagamento (non solo il render); l'importo approvato diventa un tetto di spesa
del run applicato dal motore. `schemas/serve-1.0.0.schema.json` resta come riferimento del contratto
precedente e non viene più rigenerato.

**1.2.0** (aggiunta compatibile con 1.1.0; ogni aggiunta è annunciata da una capacità in `hello`):

| Capacità | Aggiunta |
|---|---|
| `runs.list` | metodo `runs.list`: elenco dei run del workdir, dal più recente |
| `run.archive` | metodo `run.archive` (copia versionata degli export, mai sovrascritta); `run.start` accetta `archive` e `archive_dir`; anche `ias run --archive [DIR]` |
| `run.stage.started` | evento `run.stage` con `status: "started"` all'inizio di ogni fase calcolata |
| `run.log` | `run.start` e `run.status` riportano `log`, il file di testo con l'uscita del processo del run |
| `run.job.latest_frame` | `run.job` e i job di `run.status` riportano `latest_frame` |
| `run.cancel.remote` | `run.cancel` annulla anche i job RunPod in corso e ne salda il costo; esito in `run.finished.remote` |

Le sei capacità sono sempre annunciate da un server 1.2.0 (`run.cancel.remote` agisce solo con
`RUNPOD_API_KEY`). Nuovo stato `interrupted`, nuovo codice di errore `not_archivable`. Parametri nuovi
tutti facoltativi, campi vecchi invariati: un client 1.1.0 continua a funzionare (test dedicato).
Nessuna opzione nuova entra nell'impronta del run: i `run_id` esistenti non cambiano (test con i
valori calcolati su `main`). `schemas/serve-1.1.0.schema.json` resta come riferimento e non viene
più rigenerato.

**1.3.0** (aggiunta compatibile con 1.2.0; ogni aggiunta è annunciata da una capacità in `hello`):

| Capacità | Aggiunta |
|---|---|
| `run.audio` | opzione `audio: "local" \| "runpod"` su `estimate` e `run.start` (vedi "Destinazione dell'audio") |
| `ledger.owner` | ogni job del registro audio condiviso porta il run che lo ha inviato (`run_id`) e quello che lo possiede ora (`owner`); l'annullamento remoto ferma e salda solo i job del proprio run |
| `runpod.status` | metodo `runpod.status`: configurazione, salute, immagine e freschezza degli endpoint render e audio (solo letture gratuite) |
| `run.blocked.early` | `run.start` a pagamento rifiutato subito con `not_configured` o `brief_not_approved`, prima del controllo di approvazione |

Le quattro capacità sono sempre annunciate da un server 1.3.0. Nuovi codici di errore `not_configured`
e `brief_not_approved`. **Cambio di comportamento per i client 1.2.0**: un `run.start` a pagamento
senza chiave o endpoint RunPod ora risponde `not_configured` invece di `approval_required` (prima il
run partiva e si fermava `blocked` nel processo figlio, senza spesa). Tutto il resto è invariato:
`audio` omesso = comportamento 1.2.0 (anche per `ias run`), nessun parametro nuovo obbligatorio,
campi vecchi invariati (test dedicato sul file 1.2.0). `audio` non entra nell'impronta del run: i
`run_id` non cambiano (stesso test della 1.2.0). Correzioni del motore nella stessa versione:
chiusura che copre l'annullamento remoto più lento e un annullamento dopo la fine del lavoro che non
cambia più l'esito (vedi "Annullamento"). `schemas/serve-1.2.0.schema.json` resta come riferimento e
non viene più rigenerato.

## Metodi

| Metodo | Parametri principali | Risultato |
|---|---|---|
| `hello` | – | protocollo, versione motore, capacità (`render.blender.local`, `render.runpod`, `audio.runpod`, `spend.runpod_billing`, `estimate.breakdown`, `approval.run_cap`, ...) |
| `plugins.list` | – | id, versione, descrizione, template, generatori, numero di validatori |
| `brief.validate` | `brief` (percorso) o `brief_text` | `valid`, `issues[]` con `severity`, `code`, `message`, `path` (JSON pointer), `line`, `column` |
| `estimate` | opzioni di run | stima di `Pipeline.estimate`: `breakdown` (`voice`, `music`, `render`), `total_eur` (somma delle tre), `paid`, `audio_uncalibrated`, `run_spent_eur`, `deliveries`, spesa del mese, cap |
| `run.start` | opzioni di run + `approval`, `archive`, `archive_dir` | `run_id` subito, `paid`, stima usata per l'approvazione, `log` |
| `run.status` | `run_id` | stato (`running`, `cancelling`, `passed`, `failed`, `blocked`, `cancelled`, `error`, `interrupted`, `unknown`), fasi, job, `log` |
| `run.cancel` | `run_id` | `cancelled`, stato |
| `run.outputs` | `run_id` | export, report QA (md/json), manifest, crediti |
| `runs.list` | `production_id`, `workdir`, `limit` (facoltativo; senza limite se assente) | `runs[]`, dal più recente (vedi sotto) |
| `run.archive` | `run_id`, `dest`, `workdir` | `{run_id, path}`: nuova cartella di versione |
| `spend.month` | – | registro locale + billing RunPod (solo con `RUNPOD_API_KEY`, altrimenti `runpod_status: no_key`) |
| `runpod.status` | – | `{key, render, audio}` (1.3.0, vedi sotto) |
| `shutdown` | – | `{"ok": true}`, poi uscita |

Opzioni di run: `brief`/`brief_text`, `workdir`, `quality` (`preview`/`draft`/`cinematic`), `gpu`
(`local`/`runpod`), `audio` (`local`/`runpod`, 1.3.0), `deliveries`, `fps`, `scale`, `aa`, `plugins`,
`monthly_cap`.

**Destinazione dell'audio (1.3.0, `run.audio`).** Con `audio: "local"` voce e musica usano solo i
motori gratuiti di questa macchina: i provider RunPod (`runpod.qwen3_tts`, `runpod.ace_step_music`)
non vengono nemmeno registrati, anche con `RUNPOD_API_KEY` e `IAS_RUNPOD_AUDIO_ENDPOINT` presenti. La
stima mostra voce e musica gratuite, `paid_components` non contiene voce né musica e, con un render
gratuito, il run parte senza approvazione e non fa alcuna richiesta di rete. Con `audio: "runpod"`
voce e musica vanno sull'endpoint audio RunPod (a pagamento, con approvazione); se manca la chiave o
l'endpoint il `run.start` viene rifiutato con `not_configured` invece di ripiegare in silenzio su un
motore gratuito (la stima invece mostra il motore che verrebbe usato, cioè quello gratuito).
Senza `audio` vale la regola 1.2.0: RunPod ogni volta che chiave ed endpoint audio sono impostati.
`audio` non entra nell'impronta: il `run_id` dipende solo da `allow_paid`, quindi un run gratuito e
uno a pagamento hanno `run_id` diversi come prima. La cache delle fasi resta corretta perché ogni
fase `tts:*` e `music` ha nella chiave il motore usato (`engine`): cambiare destinazione ricalcola
voce e musica. Con lo stesso `run_id` (render a pagamento in entrambi i run) si può passare da un
motore all'altro e tornare indietro:
- ogni motore scrive in una cartella sua (`audio/voice-<motore>/`, `audio/music-<motore>/`), quindi
  un motore non sovrascrive mai le clip dell'altro;
- le fasi `tts:*`, `music` e `mix` registrano l'impronta (sha256) dei file prodotti e si riusano solo
  se il file contiene ancora quei byte, altrimenti si rifanno;
- il mix ha nella chiave il contenuto di ogni clip: la voce appena pagata finisce sempre nel master,
  nel video consegnato e nel manifest;
- tornando a RunPod le clip già pagate vengono dalla cache audio: nessun job, costo 0.

Se le due voci hanno durate diverse cambia la sceneggiatura, quindi anche il render: passare da un
motore all'altro può far rifare (e pagare) il render, come mostra la stima. Le fasi registrate prima
della 1.3.0 restano valide (`tts:*` e `music`, senza impronta, finché il file esiste); il `mix` di
ogni run esistente viene rifatto una volta (gratis, locale).

**Rifiuto anticipato (1.3.0, `run.blocked.early`).** Un `run.start` che spenderebbe viene rifiutato
prima di stimare, prenotare o avviare qualunque cosa, in quest'ordine:
1. `not_configured`: manca `RUNPOD_API_KEY` o l'endpoint di un componente a pagamento richiesto
   (render con `gpu: runpod`: `IAS_RUNPOD_ENDPOINT`; voce e musica con `audio: "runpod"` e un brief che
   le usa: `IAS_RUNPOD_AUDIO_ENDPOINT`). `data`: `{"components": [...], "missing": {"render": ["RUNPOD_API_KEY", "IAS_RUNPOD_ENDPOINT"], ...}}`,
   solo nomi di variabili, mai valori.
2. `brief_not_approved`: qualità che richiede un brief approvato (`cinematic`) senza
   `approval: approved` nel brief. `data`: `{"quality", "approval"}`.
3. poi il controllo di approvazione di sempre (`approval_required`, `approval_exceeded`, `over_budget`,
   `billing_unavailable`).
Un run gratuito non viene mai rifiutato in anticipo (un `cinematic` locale non approvato si ferma
`blocked` nel processo del run, come prima). Se il processo del run si ferma (`PipelineBlocked`) dopo
aver prenotato una spesa, la prenotazione viene rilasciata (test).

**`runpod.status` (1.3.0).** `{}` →
`{key: bool, render: E, audio: E}` con
`E = {configured, endpoint, health: {status: "ok"|"error"|"not_configured", workers: {idle, running, throttled}|null, jobs: {in_queue, in_progress}|null, error}, image, fresh, fresh_detail}`.
`key` dice solo se `RUNPOD_API_KEY` c'è (il valore non esce mai); `endpoint` è l'id dall'ambiente
(`IAS_RUNPOD_ENDPOINT`, `IAS_RUNPOD_AUDIO_ENDPOINT`), non un segreto. Solo letture gratuite, timeout
di 5 s ciascuna: `GET /v2/{endpoint}/health` (nessun job), poi elenco endpoint e template dell'API di
amministrazione (letti una volta per entrambi) per l'immagine del template dell'endpoint configurato.
`workers` e `jobs` vengono da `workers.idle/running/throttled` e `jobs.inQueue/inProgress` della
risposta `/health`. Non solleva mai: un errore finisce in `health.error` (segreti oscurati) e
l'immagine resta `null`. `fresh` segue la regola di `.github/workflows/gpu-render.yml`: il commit del
tag dell'immagine deve contenere l'ultimo commit che tocca i percorsi di
`.github/worker-code-paths.txt` (render) o `.github/audio-worker-code-paths.txt` (audio)
(`git merge-base --is-ancestor`: 0 → `true`, 1 → `false`). È `null`, con il motivo in `fresh_detail`,
quando non si può calcolare: endpoint non configurato, immagine sconosciuta, tag che non è un commit,
motore non avviato da un checkout git dei propri sorgenti, commit non presente nella storia locale.
Mai `true` per difetto.

**Job a pagamento.** Se la run spende per voce, musica o render (voce e musica sono a pagamento
quando `IAS_RUNPOD_AUDIO_ENDPOINT` e `RUNPOD_API_KEY` sono impostati e `audio` non è `local`; il render con `gpu: runpod`),
`run.start` senza `approval: {"approved_total_eur": x}` viene rifiutato (`approval_required`, con
`data.components`, ad esempio `["voice", "music"]`, e `data.backend`) prima di stimare o chiamare
qualunque servizio. Con l'approvazione il server ristima: se la stima nuova supera `x` di oltre
1 % + 0,01 EUR risponde `approval_exceeded` (con la stima nuova da mostrare); poi controlla cap mensile
e budget (`over_budget`) e, solo se c'è la chiave, legge la spesa reale RunPod (`billing_unavailable`
se non riesce). Solo allora `allow_paid` diventa vero.

**Tetto di spesa del run.** `x` è la spesa nuova di questo tentativo (il `total_eur` della stima, che
non conta voce e musica già in cache). Il server passa al motore `approved_total_eur` = quanto i
tentativi precedenti dello stesso `run_id` hanno già speso + `x` × 1,01 + 0,01: nessuna prenotazione
può portare la spesa cumulativa del run (registrata + prenotata) oltre questo tetto. Dopo la voce
reale il numero di frame è esatto: se musica e render non rientrano più, il run si ferma (`blocked`)
prima di musica e render, e la voce pagata resta in cache per il tentativo successivo.

**Stima.** `estimate` non chiama mai un servizio a pagamento: con una voce a pagamento la durata
delle battute viene dalle clip in cache o, se mancano, dal numero di parole. Ogni componente di
`breakdown` riporta `paid`, `eur` e i dettagli (voce: battute totali, in cache e mancanti, caratteri,
job; musica: `cached`, durata; render: backend, secondi GPU). Il costo audio è un modello con margine
largo, configurabile via ambiente (`IAS_RUNPOD_AUDIO_EUR_PER_S`, `IAS_AUDIO_TTS_S_PER_CHAR`,
`IAS_AUDIO_DESIGN_S`, `IAS_AUDIO_MUSIC_S_PER_S`, `IAS_AUDIO_COLD_START_S`, `IAS_AUDIO_MARGIN`):
`audio_uncalibrated` resta vero finché non c'è un costo reale misurato su un provino.

**Stati.** `running` e `cancelling` valgono per un run vivo in questo server. Per gli altri lo stato
viene dallo store (`passed`, `failed`, `cancelled`); se lo store dice ancora "in corso" ma nessun
processo di questo server possiede il run, vale l'esito scritto dall'ultimo tentativo `ias serve`
(`<workdir>/serve/<run_id>.result.json`, se è più recente dell'ultima fase), altrimenti `interrupted`
(processo morto, server chiuso, oppure un run lanciato da un altro processo, ad esempio `ias run`).
Prima della 1.2.0 questo caso era `unknown`; `unknown` resta per un run senza riga nello store.

**`runs.list`.** Sola lettura, economico, non solleva mai errori per una cartella di run danneggiata
(i campi illeggibili diventano `null` o vuoti). Ogni riga:
`{run_id, production_id, state, started, finished, quality, backend, deliveries, exports, cost_eur, archives}`.
* Orari in secondi epoch (come le fasi). `started`: avvio del tentativo in corso in questo server,
  altrimenti l'ultima scrittura del file spec di `ias serve` o la creazione del run nello store.
  `finished`: fine dell'ultimo tentativo (`null` per `running`, `cancelling`, `interrupted`, `unknown`).
  Ordine: attività più recente prima.
* `quality`, `deliveries`: dalla configurazione salvata nello store (o dal file spec, o dalle chiavi
  degli export del manifest); `backend`: dai job di render del run, altrimenti dalla regola della
  pipeline applicata a qualità e `gpu` salvate. `null` se non noti.
* `exports`: `{formato: percorso assoluto}` dei soli file esistenti. `cost_eur`: spesa registrata
  (`committed`) del run nel ledger, tutti i tentativi. `archives`: cartelle di versione sotto
  `<workdir>/exports/<run_id>/`, `{path, created}` (`created` dal nome della cartella, UTC), dalla più vecchia.

**Archivio.** `run.archive` usa `delivery.archive.archive_exports`: export per formato, `manifest.json`,
`quality_report.md`, `CREDITS.txt` in `<dest>/<run_id>/<AAAAMMGG-hhmmss>[-N]/`, mai sovrascritta.
Destinazione predefinita `<workdir>/exports`. Errori: `run_not_found`, `run_active` (run in corso),
`not_archivable` (nessun manifest o export mancante: run mai completato). Con `run.start`
`archive: true` (e `archive_dir` facoltativo, ignorato senza `archive`) il processo del run archivia
dopo un run **riuscito**: `run.finished.result.archive` = cartella (o `null`), `result.archive_error` =
motivo di un errore. Un errore di archiviazione non cambia mai l'esito (`passed` resta `passed`, anche
per un run pagato). L'opzione resta nel file spec del ponte, fuori da `StudioConfig`: il `run_id` non
cambia. Da riga di comando: `ias run BRIEF --archive` (cartella predefinita), `ias run BRIEF --archive DIR`
o `--archive=DIR`; stessa regola, stesso codice di uscita del run, l'errore va su stderr e in `archive_error`.

**Concorrenza (1.2.0).** `estimate` e `run.start` dello stesso workdir sono serializzati nel server
(condividono la cartella di lavoro della stima e lo store); il processo di un run attivo resta
separato. Lo store SQLite attende fino a 30 s un altro scrittore invece di fallire con "database is
locked" e ritenta la creazione concorrente di un database nuovo. Ogni run ha sempre un `run.finished`:
se il processo muore all'avvio o il controllo del run fallisce, l'esito è `error` con il messaggio
(e il gruppo di processi del run viene terminato se è ancora vivo); una lettura del progresso che
trova lo store occupato viene solo saltata.

**Log del run.** Stdout e stderr del processo del run passano da una pipe: il server li scrive in
`<workdir>/serve/<run_id>.log` (in coda, con una riga d'intestazione per tentativo) e li inoltra al
proprio stderr. I valori segreti dell'ambiente vengono oscurati riga per riga con la stessa regola dei
messaggi; l'ambiente non viene mai scritto nel log.

## Eventi

| Evento | Dati |
|---|---|
| `server.ready` | protocollo, versione motore, pid |
| `run.stage` | `started` all'inizio di una fase calcolata (`finished` ed `error` nulli), poi `computed` o `failed` con orari; `cached` per una fase presa dalla cache (senza `started`) |
| `run.job` | job di render: stato, tentativi, `frames_done` / `frames_total`, `latest_frame` |
| `run.finished` | esito `passed` / `failed` / `blocked` / `cancelled` / `error`, `result` uguale a quanto stampa `ias run`, messaggio, problemi QA, `remote` |

Il progresso si ricava osservando dall'esterno lo store SQLite (`stages`, `jobs`) e le cartelle dei
fotogrammi mentre la run gira in un processo figlio.

**Inizio delle fasi.** All'inizio di una fase calcolata la pipeline scrive nello store una riga
`running` (senza `finished`) che la fine sostituisce; cache e ripresa non cambiano (la riga `running`
non entra mai in `stage_cache`). Se una fase inizia e finisce tra due letture (0,3 s) il ponte invia
comunque `started` prima di `computed`. Una fase rimasta `running` di un processo che non esiste più è
riportata `interrupted` da `run.status` (scritto nello store dopo un annullamento, deciso in lettura
dopo un crash): non resta mai "in corso" per sempre. Un client tratta come interrotta ogni fase
`started` senza esito quando arriva `run.finished`.

**`latest_frame`.** Percorso assoluto dell'ultimo PNG completo del job (`null` se nessuno). Regola
semplice: a job finito il PNG più recente; durante il render il più recente solo se non cambia da
almeno 2 s, altrimenti il precedente (Blender scrive il file sul posto; i file vuoti sono esclusi).

**Annullamento.** Termina l'intero gruppo di processi della run (SIGTERM, poi SIGKILL dopo 5 s). I job
non finiti di un backend gratuito vengono rimossi; quelli di un backend a pagamento vengono marcati
`failed` e mai rimessi in coda (nessun doppio pagamento). Le fasi rimaste `running` diventano
`interrupted`.

**Annullamento dopo la fine del lavoro (1.3.0).** Il processo del run scrive il proprio esito
(`passed` o `failed`) appena la pipeline finisce, prima di archiviare. Un `run.cancel` che arriva
durante la copia in archivio interrompe solo la copia (la cartella di versione parziale viene tolta)
e non cambia nulla: l'esito resta `passed`, lo store resta `done`, nessun job remoto viene toccato,
`result.archive` è `null` e `result.archive_error` lo spiega (si può archiviare di nuovo con
`run.archive`). Il run rilanciato prende tutto dalla cache: costo 0, nessun invio (test).

**Chiusura (1.3.0).** Con EOF su stdin o `shutdown` il server annulla le run attive e aspetta il loro
`run.finished`, annullamento remoto compreso: tutti gli annullamenti remoti hanno una scadenza comune
(attesa della terminazione 5 s + 3 s per il log + 66 s, cioè tre job al caso peggiore di 22 s:
`POST /cancel` e tre `GET /status` da 5 s con due pause da 1 s), poi fino a 35 s per il saldo nello
store. Un job il cui annullamento al caso peggiore non sta più nella scadenza non viene toccato e resta
`submitted`: il run successivo si riaggancia e ne registra il costo. Il saldo avviene prima della
scrittura del registro: se il processo muore in mezzo, il job resta `submitted` su disco ma è già
contato per ID remoto, e il riaggancio non lo conta una seconda volta. Mai un job saldato a metà.
Prima della 1.3.0 l'attesa era fissa a 15 s per run.
La chiusura funziona anche quando l'app è già uscita (stdin a EOF, stdout e stderr senza lettore):
ogni scrittura di eventi o di log che fallisce (EPIPE) viene ignorata, e annullamento remoto, saldo e
scrittura del registro vanno avanti lo stesso (test con un server orfano vero).

**Annullamento remoto** (`run.cancel.remote`): solo per un run a pagamento e solo con
`RUNPOD_API_KEY`; senza chiave il comportamento è quello della 1.1.0 (job remoti non toccati,
prenotazioni lasciate in `reserved`, riaggancio al run successivo) e `remote` è `null`. Dopo la morte
del processo (il server è l'unico a scrivere i registri) il server cerca i job remoti in corso, cioè
con ID già salvato da T1/T3 e stato `submitted`: render nel `runpod_jobs.json` della cartella dei
fotogrammi di ogni job di render pagato del run, audio in `<workdir>/cache/audio/runpod_jobs.json`.
Il registro audio è condiviso da tutti i run della cartella di lavoro (1.3.0, `ledger.owner`): ogni
job porta `run_id` (il run che lo ha inviato) e `owner` (il run che lo ha inviato o, dopo un
riaggancio, quello che si è riagganciato). L'annullamento tocca solo i job con `owner` uguale al run
annullato; un job senza proprietario (scritto prima della 1.3.0) o di un altro run resta `submitted`
e si riaggancia al run successivo, e il suo costo non viene mai attribuito al run annullato. Le voci
vecchie senza questi campi si leggono come prima (versione del registro invariata).
Per ognuno: `POST /v2/{endpoint}/cancel/{id}` e poi `GET /status/{id}` (timeout 5 s, al massimo 3 letture).
* Stato terminale di errore (`CANCELLED`, ...): il tempo riportato (`executionTime` + `delayTime`) è
  registrato nel registro e il job è marcato `failed`: il run successivo non si riaggancia e non lo
  rimette in coda (un job nuovo richiede una nuova approvazione). Poi il saldo per ID remoto.
* `COMPLETED` (finito prima dell'annullamento), stato illeggibile o richiesta fallita: il job resta
  `submitted`, così il run successivo si riaggancia e ne registra il costo (mai perso, mai ripagato).
Il saldo usa `Store.commit_billed` sulla prenotazione aperta del run per quel fornitore
(`render.runpod`, `runpod.qwen3_tts`, `runpod.ace_step_music`): ogni job fatturato dei registri letti
non ancora in `billed_jobs` (compresi i blocchi già finiti nel tentativo annullato) è contato una sola
volta e la prenotazione viene chiusa (`committed`, o `released` se non c'è nulla di nuovo). `run.cancel`
risponde subito; l'esito arriva in `run.finished.remote`:
`{"cancelled": [{kind, remote_id, status, billed_ms, cost_eur}], "not_cancelled": [{kind, remote_id, error}], "settled_eur"}`
(`null` se non c'era nulla da fare). Un errore remoto non blocca né fa fallire l'annullamento.
Limite: un job il cui ID è arrivato da `/run` ma non era ancora su disco quando il processo è morto
non si può annullare (finestra brevissima; resta la regola T1).

## Codici di errore

`parse_error`, `invalid_request`, `method_not_found`, `invalid_params`, `internal_error`,
`brief_invalid`, `plugin_error`, `approval_required`, `approval_exceeded`, `over_budget`,
`billing_unavailable`, `run_active` (una run alla volta per workdir; anche `run.archive` di una run in
corso), `run_not_found`, `not_archivable` (1.2.0), `not_configured`, `brief_not_approved` (1.3.0).
Un errore non chiude mai il server.

## Esempio

```
→ {"id":1,"method":"hello"}
← {"event":"server.ready","data":{"protocol":"1.3.0","engine":"0.1.0","pid":4242}}
← {"id":1,"result":{"protocol":"1.3.0","engine":"0.1.0","capabilities":["brief.validate.positions","run.progress","run.cancel","approval.paid","approval.run_cap","estimate.breakdown","runs.list","run.archive","run.stage.started","run.log","run.job.latest_frame","run.cancel.remote","run.audio","ledger.owner","runpod.status","run.blocked.early"],"methods":["hello","..."],"events":["server.ready","run.stage","run.job","run.finished"],"pid":4242}}
→ {"id":6,"method":"runpod.status","params":{}}
← {"id":6,"result":{"key":false,"render":{"configured":false,"endpoint":null,"health":{"status":"not_configured","workers":null,"jobs":null,"error":"missing RUNPOD_API_KEY, IAS_RUNPOD_ENDPOINT"},"image":null,"fresh":null,"fresh_detail":"not configured: freshness not computed"},"audio":{"configured":false,"endpoint":null,"health":{"status":"not_configured","workers":null,"jobs":null,"error":"missing RUNPOD_API_KEY, IAS_RUNPOD_AUDIO_ENDPOINT"},"image":null,"fresh":null,"fresh_detail":"not configured: freshness not computed"}}}
→ {"id":7,"method":"run.start","params":{"brief":"productions/enchanted_forest.yaml","quality":"draft","gpu":"runpod","audio":"local"}}
← {"id":7,"error":{"code":"not_configured","message":"RunPod is not configured for render: set IAS_RUNPOD_ENDPOINT, RUNPOD_API_KEY","data":{"components":["render"],"missing":{"render":["RUNPOD_API_KEY","IAS_RUNPOD_ENDPOINT"]}}}}
→ {"id":2,"method":"run.start","params":{"brief":"productions/enchanted_forest.yaml","scale":0.1,"fps":2,"deliveries":["flat_2d"],"gpu":"local","audio":"local","archive":true}}
← {"id":2,"result":{"run_id":"enchanted-forest-1a2b3c4d5e","workdir":"/…/studio-data","run_dir":"/…/runs/enchanted-forest-1a2b3c4d5e","state":"running","paid":false,"estimate":null,"pid":4250,"log":"/…/studio-data/serve/enchanted-forest-1a2b3c4d5e.log"}}
← {"event":"run.stage","data":{"run_id":"enchanted-forest-1a2b3c4d5e","stage":"tts:sc01-arrival-n0","status":"started","started":1765300000.1,"finished":null,"error":null}}
← {"event":"run.stage","data":{"run_id":"enchanted-forest-1a2b3c4d5e","stage":"tts:sc01-arrival-n0","status":"computed","started":1765300000.1,"finished":1765300001.4,"error":null}}
← {"event":"run.job","data":{"run_id":"enchanted-forest-1a2b3c4d5e","job_id":"render-be564e2c0799eadf","kind":"render","backend":"preview_raycast","status":"running","attempts":1,"frames_done":6,"frames_total":14,"error":null,"latest_frame":"/…/frames/flat_2d/sc01/mono/00004.png"}}
← {"event":"run.finished","data":{"run_id":"enchanted-forest-1a2b3c4d5e","outcome":"passed","result":{"run_id":"enchanted-forest-1a2b3c4d5e","passed":true,"exports":{"flat_2d":"/…/enchanted-forest-flat_2d.mp4"},"costs":{"run_total_eur":0.0,"…":"…"},"report":"/…/quality_report.md","archive":"/…/studio-data/exports/enchanted-forest-1a2b3c4d5e/20261210-101112","archive_error":null},"message":null,"issues":[],"exit_code":0,"remote":null}}
→ {"id":4,"method":"runs.list","params":{"production_id":"enchanted-forest","limit":10}}
← {"id":4,"result":{"runs":[{"run_id":"enchanted-forest-1a2b3c4d5e","production_id":"enchanted-forest","state":"passed","started":1765361430.0,"finished":1765361472.7,"quality":"preview","backend":"preview_raycast","deliveries":["flat_2d"],"exports":{"flat_2d":"/…/enchanted-forest-flat_2d.mp4"},"cost_eur":0.0,"archives":[{"path":"/…/exports/enchanted-forest-1a2b3c4d5e/20261210-101112","created":1765361472.0}]}]}}
→ {"id":5,"method":"run.archive","params":{"run_id":"enchanted-forest-1a2b3c4d5e"}}
← {"id":5,"result":{"run_id":"enchanted-forest-1a2b3c4d5e","path":"/…/exports/enchanted-forest-1a2b3c4d5e/20261210-101530"}}
→ {"id":3,"method":"brief.validate","params":{"brief_text":"id: x\ntype: {id: a}\nscenes:\n  - id: s1\n    environment: e1\n"}}
← {"id":3,"result":{"valid":false,"production_id":"x","issues":[{"severity":"error","code":"brief.reference","message":"scene s1: unknown environment e1","path":"/scenes/0/environment","line":5,"column":18,"origin":"brief"}]}}
```
