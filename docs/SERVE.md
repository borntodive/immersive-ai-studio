# Ponte `ias serve` (contratto 1.1.0)

`ias serve` è il processo figlio con cui l'app macOS parla al motore (ADR-0008). Il modulo vive in
`src/immersive_studio/serve/`, fuori da `core/`, e usa la pipeline solo dall'esterno.

```
ias serve --workdir ~/Library/Application\ Support/ImmersiveAIStudio/studio-data
ias serve --write-schema schemas/serve-1.1.0.schema.json   # rigenera lo schema pubblicato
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

`hello` restituisce `{"protocol": "1.1.0", "engine": <versione del pacchetto>, "capabilities": [...]}`.
Lo schema completo è `schemas/serve-1.1.0.schema.json`: `$defs/request` per le righe del client,
`$defs/message` per quelle del server, `$defs/results/<metodo>` per i risultati, `$defs/events/<evento>`
per i dati degli eventi. È generato dal codice (`serve/schema.py`); test e CI falliscono se la copia
nel repo non è aggiornata. Un cambio incompatibile alza la versione maggiore e il nome del file.

**1.1.0** (aggiunta compatibile con 1.0.0): la stima è divisa in voce, musica e render
(`breakdown`), con `audio_uncalibrated` e `run_spent_eur`; il controllo di approvazione scatta per
qualunque componente a pagamento (non solo il render); l'importo approvato diventa un tetto di spesa
del run applicato dal motore. `schemas/serve-1.0.0.schema.json` resta come riferimento del contratto
precedente e non viene più rigenerato.

## Metodi

| Metodo | Parametri principali | Risultato |
|---|---|---|
| `hello` | – | protocollo, versione motore, capacità (`render.blender.local`, `render.runpod`, `audio.runpod`, `spend.runpod_billing`, `estimate.breakdown`, `approval.run_cap`, ...) |
| `plugins.list` | – | id, versione, descrizione, template, generatori, numero di validatori |
| `brief.validate` | `brief` (percorso) o `brief_text` | `valid`, `issues[]` con `severity`, `code`, `message`, `path` (JSON pointer), `line`, `column` |
| `estimate` | opzioni di run | stima di `Pipeline.estimate`: `breakdown` (`voice`, `music`, `render`), `total_eur` (somma delle tre), `paid`, `audio_uncalibrated`, `run_spent_eur`, `deliveries`, spesa del mese, cap |
| `run.start` | opzioni di run + `approval` | `run_id` subito, `paid`, stima usata per l'approvazione |
| `run.status` | `run_id` | stato (`running`, `cancelling`, `passed`, `failed`, `blocked`, `cancelled`, `error`), fasi, job |
| `run.cancel` | `run_id` | `cancelled`, stato |
| `run.outputs` | `run_id` | export, report QA (md/json), manifest, crediti |
| `spend.month` | – | registro locale + billing RunPod (solo con `RUNPOD_API_KEY`, altrimenti `runpod_status: no_key`) |
| `shutdown` | – | `{"ok": true}`, poi uscita |

Opzioni di run: `brief`/`brief_text`, `workdir`, `quality` (`preview`/`draft`/`cinematic`), `gpu`
(`local`/`runpod`), `deliveries`, `fps`, `scale`, `aa`, `plugins`, `monthly_cap`.

**Job a pagamento.** Se la run spende per voce, musica o render (voce e musica sono a pagamento
quando `IAS_RUNPOD_AUDIO_ENDPOINT` e `RUNPOD_API_KEY` sono impostati; il render con `gpu: runpod`),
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

## Eventi

| Evento | Dati |
|---|---|
| `server.ready` | protocollo, versione motore, pid |
| `run.stage` | fase completata: `computed`, `cached` o `failed`, con orari |
| `run.job` | job di render: stato, tentativi, `frames_done` / `frames_total` |
| `run.finished` | esito `passed` / `failed` / `blocked` / `cancelled` / `error`, `result` uguale a quanto stampa `ias run`, messaggio, problemi QA |

Il progresso si ricava osservando dall'esterno lo store SQLite (`stages`, `jobs`) e le cartelle dei
fotogrammi mentre la run gira in un processo figlio. Limiti noti: l'inizio di una fase non è
osservabile (lo store registra le fasi solo alla fine); l'annullamento termina l'intero gruppo di
processi della run ma non annulla un job RunPod già inviato e lascia le prenotazioni di costo in
`reserved` (conservativo). I job non finiti di un backend gratuito vengono rimossi; quelli di un
backend a pagamento vengono marcati `failed` e mai rimessi in coda (nessun doppio pagamento).
Un job audio (voce o musica) in corso al momento dell'annullamento non viene annullato: il suo ID è
nel registro `<workdir>/cache/audio/runpod_jobs.json` e il run successivo si riaggancia invece di
ripagarlo; la prenotazione rimasta aperta viene rilasciata all'avvio del run successivo.

## Codici di errore

`parse_error`, `invalid_request`, `method_not_found`, `invalid_params`, `internal_error`,
`brief_invalid`, `plugin_error`, `approval_required`, `approval_exceeded`, `over_budget`,
`billing_unavailable`, `run_active` (una run alla volta per workdir), `run_not_found`.
Un errore non chiude mai il server.

## Esempio

```
→ {"id":1,"method":"hello"}
← {"event":"server.ready","data":{"protocol":"1.1.0","engine":"0.1.0","pid":4242}}
← {"id":1,"result":{"protocol":"1.1.0","engine":"0.1.0","capabilities":["brief.validate.positions","run.progress","run.cancel","approval.paid","approval.run_cap","estimate.breakdown"],"methods":["hello","..."],"events":["server.ready","run.stage","run.job","run.finished"],"pid":4242}}
→ {"id":2,"method":"run.start","params":{"brief":"productions/enchanted_forest.yaml","scale":0.1,"fps":2,"deliveries":["flat_2d"]}}
← {"id":2,"result":{"run_id":"enchanted-forest-1a2b3c4d5e","workdir":"/…/studio-data","run_dir":"/…/runs/enchanted-forest-1a2b3c4d5e","state":"running","paid":false,"estimate":null,"pid":4250}}
← {"event":"run.stage","data":{"run_id":"enchanted-forest-1a2b3c4d5e","stage":"tts:sc01-arrival-n0","status":"computed","started":1765300000.1,"finished":1765300001.4,"error":null}}
← {"event":"run.job","data":{"run_id":"enchanted-forest-1a2b3c4d5e","job_id":"render-be564e2c0799eadf","kind":"render","backend":"preview_raycast","status":"running","attempts":1,"frames_done":6,"frames_total":14,"error":null}}
← {"event":"run.finished","data":{"run_id":"enchanted-forest-1a2b3c4d5e","outcome":"passed","result":{"run_id":"enchanted-forest-1a2b3c4d5e","passed":true,"exports":{"flat_2d":"/…/enchanted-forest-flat_2d.mp4"},"costs":{"run_total_eur":0.0,"…":"…"},"report":"/…/quality_report.md"},"message":null,"issues":[],"exit_code":0}}
→ {"id":3,"method":"brief.validate","params":{"brief_text":"id: x\ntype: {id: a}\nscenes:\n  - id: s1\n    environment: e1\n"}}
← {"id":3,"result":{"valid":false,"production_id":"x","issues":[{"severity":"error","code":"brief.reference","message":"scene s1: unknown environment e1","path":"/scenes/0/environment","line":5,"column":18,"origin":"brief"}]}}
```
