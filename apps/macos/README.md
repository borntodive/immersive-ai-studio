# Immersive AI Studio per macOS

App nativa SwiftUI (macOS 15+, Apple Silicon) che pilota il motore Python solo tramite il processo
figlio `ias serve` (vedi `docs/SERVE.md` e `docs/adr/0008-app-macos.md`). L'app non legge mai lo store
SQLite del motore. La chiave RunPod passa al motore solo se il motore supporta il protocollo 1.3.0
(vedi "RunPod e spesa"); ogni spesa parte solo da "Approva e spendi".

## Struttura

| Target | Contenuto |
|---|---|
| `IASBridge` | client del ponte `ias serve` (processo figlio, JSON-lines, eventi, ricerca del motore) |
| `StudioKit` | logica senza viste: documento brief, validazione live, elenco dei progetti, sessione del motore |
| `ImmersiveAIStudio` | viste SwiftUI e punto di avvio dell'app |

Scelte principali di `StudioKit`:

* **Il testo YAML è la fonte di verità.** Il form legge i campi con Yams; ogni modifica dal form è
  una modifica mirata del testo: cambiano solo le righe della voce modificata (commenti, stile flow,
  righe vuote, ordine, CRLF e newline finale restano identici). Dopo ogni modifica il testo viene
  riletto: se la voce non torna col valore atteso o un'altra voce è cambiata, la modifica è scartata.
  Le voci con forme non gestite (ancore, tag, valori annidati) appaiono come "non modificabili".
* Le stringhe sono scritte con le regole di quotatura di YAML 1.1 (quello di PyYAML, usato dal motore):
  `no`, `on`, `1:30`, date, numeri e simili finiscono tra virgolette.
* Riga e colonna dei problemi arrivano dal motore in punti di codice Unicode e vengono convertite in
  `String.Index`/offset UTF-16 per l'editor (`TextPosition`).
* La validazione live aspetta 300 ms dopo l'ultima modifica e scarta le risposte superate.
* L'elenco dei progetti è in `~/Library/Application Support/ImmersiveAIStudio/projects.json`, le
  impostazioni in `settings.json` nella stessa cartella; il motore lavora in `studio-data/`.
  Rimuovere un progetto dall'elenco non cancella mai il file.
* **`IAS_SUPPORT_DIR`** sostituisce l'intera cartella di supporto (progetti, impostazioni,
  `studio-data/`): prove e verifiche manuali non toccano mai i dati veri. La ricerca dell'ambiente
  gestito del motore resta invariata. Esempio:
  `open -n --env IAS_SUPPORT_DIR=/tmp/ias-prova .build/app/ImmersiveAIStudio.app`.
* Salvataggio atomico; se il file è cambiato sul disco dopo l'apertura l'app non lo sovrascrive:
  propone "Ricarica dal disco" o "Sovrascrivi".

## Motore

L'app cerca l'eseguibile `ias` in quest'ordine: percorso scelto nelle Impostazioni, variabile
`IAS_ENGINE`, ambiente gestito `~/Library/Application Support/ImmersiveAIStudio/engine/.venv/bin/ias`,
`PATH`. Per un ambiente di sviluppo, dalla radice del repository:

```sh
uv venv .venv && uv pip install -e ".[dev]" --python .venv/bin/python
```

poi indicare `.venv/bin/ias` dal pannello "Motore non trovato" (o nelle Impostazioni), oppure
esportare `IAS_ENGINE`.

## Render e output (T5)

Ogni progetto ha tre sezioni: **Brief**, **Render**, **Output**.

* **Render**: qualità anteprima (ray-caster) o bozza (Blender) su questo Mac, gratis; se una stima
  di un avvio gratuito risultasse a pagamento l'avvio è rifiutato. RunPod e cinematografica: vedi
  "RunPod e spesa (T6)".
  Formati: `flat_2d` di predefinito, gli altri formati del brief selezionabili. Velocità "Rapida"
  (anteprima: risoluzione 50 %, 12 fps, senza anti-aliasing: un run di Saturno con cartella di lavoro vuota ha richiesto 45 s, stima esclusa),
  "Completa" (risoluzione piena, fps del brief) o personalizzata. Prima di partire: motore attivo,
  brief salvato e valido, ffmpeg/ffprobe presenti, Blender per la bozza; poi stima (gratis, spesa del
  mese e tetto). Un run alla volta per tutta l'app (una sola cartella di lavoro). Durante il run il Mac
  resta sveglio; uscire chiede conferma e annulla il run.
* Progresso dagli eventi del ponte: un solo lettore (`RunEventHub`) distribuisce gli eventi per
  `run_id` e conserva quelli arrivati prima della risposta di `run.start`.
* **Output**: player del video 2D, altri formati con "Mostra nel Finder", report QA, crediti,
  manifest, versioni archiviate.
* Funzioni del ponte 1.2.0, usate solo se `hello` annuncia la capacità: `runs.list` (colonne ultimo
  render e spesa nei Progetti, output dell'ultimo run anche dopo un riavvio, versioni), `run.archive`
  (`archive: true` su `run.start`, percorso dell'archivio), `run.stage.started`, `run.log` (coda del
  log), `run.job.latest_frame` (miniatura). Con un motore 1.1.0 queste parti semplicemente mancano:
  il log mostra "non disponibile" e l'output è visibile solo per i run della sessione.

## RunPod e spesa (T6)

* **Chiave**: solo nel Portachiavi (password generica, servizio `studio.immersive.ai.mac`, account
  `RUNPOD_API_KEY`), tramite il protocollo `SecretStore`. Con `IAS_SUPPORT_DIR` impostato l'app usa
  invece il file `runpod-api-key.secret` (permessi 0600) in quella cartella e non tocca mai il
  Portachiavi vero. Le Impostazioni mostrano solo "impostata / non impostata"; il campo non conserva
  il valore. La chiave non finisce mai in `settings.json`, nei log o nei messaggi d'errore (i testi
  mostrati passano da `SecretRedactor`).
* **Impostazioni RunPod** (in `settings.json`): endpoint render e audio, prezzo al secondo render e
  audio, tetto mensile (predefinito 100 EUR, inviato come `monthly_cap` a `estimate`, `run.start` e
  `spend.month`). Ogni modifica, compresa la chiave, riavvia il motore; mai con un run attivo.
* **Consegna della chiave**: il motore parte sempre senza chiave e senza variabili `IAS_RUNPOD_*`
  (anche quelle ereditate dall'ambiente dell'app restano scartate). Se il suo `hello` annuncia
  `run.audio` e la chiave è impostata, l'app lo ferma e lo riavvia con `RUNPOD_API_KEY`,
  `IAS_RUNPOD_ENDPOINT`, `IAS_RUNPOD_AUDIO_ENDPOINT`, `IAS_RUNPOD_EUR_PER_S`,
  `IAS_RUNPOD_AUDIO_EUR_PER_S`. Un motore 1.2.0 non riceve mai la chiave e le scelte a pagamento
  restano spente.
* **Render**: "Dove" (questo Mac / RunPod), "Audio" (voce di sistema e musica procedurale, gratis /
  RunPod), qualità anteprima, bozza o cinematografica (solo RunPod). L'app invia sempre `gpu` e, con
  un motore 1.3.0, `audio` (un motore 1.2.0 rifiuterebbe il parametro). L'avvio gratuito manda
  `gpu: local`, `audio: local` e mai `approval`, anche con la chiave configurata.
* **Approva e spendi**: il foglio mostra secondi GPU ed EUR di voce, musica e render, totale, già speso
  per questo run, avviso "stima non calibrata", spesa del mese (registro + fatturazione RunPod) e
  residuo da `spend.month`. Il pulsante è attivo solo se: motore 1.3.0 (`run.audio` e `ledger.owner`) con `render.runpod` /
  `audio.runpod` per le scelte fatte, `within_caps`, `runpod_status == ok`, totale entro il residuo,
  brief salvato e validato, per la cinematografica `approval: approved` nel brief (che l'app non
  scrive mai: si imposta nell'editor). Altrimenti mostra ogni motivo. La stima è legata ai byte del
  brief salvato, alle opzioni e all'avvio del motore: ogni modifica la annulla. Un clic = un solo
  `run.start` con `approval.approved_total_eur` uguale al totale mostrato; la stima viene consumata
  dal clic, quindi dopo un run fallito, bloccato o annullato servono una nuova stima e un nuovo clic.
* **Annullamento** di un run a pagamento (anche uscendo dall'app): la conferma dice che il job remoto
  viene fermato e il tempo già usato addebitato; l'esito di `run.finished.remote` appare sotto il run.
* **Stato RunPod** (Impostazioni): `runpod.status`, letto all'apertura del pannello o con "Verifica",
  mai in automatico. Un'immagine con freschezza `null` appare "non verificabile", mai in verde.

### Motore finto (prove a schermo senza spesa)

`Tests/Support/stub_engine.py` parla il protocollo 1.3.0 (o 1.2.0) su stdin/stdout, non usa la rete
e non spende. Come il motore vero annuncia `render.runpod` / `audio.runpod` solo con chiave ed
endpoint nell'ambiente. Registra ogni richiesta in `<workdir>/stub-requests.jsonl` (mai il valore
della chiave). Scenari con `IAS_STUB_SCENARIO` (o una riga `# stub-scenario: <nome>` nel brief):
`paid_ok` (stima, approvazione, avanzamento, completato), `not_configured`, `over_budget`,
`billing_unavailable`, `approval_exceeded`, `over_caps`, `billing_error` (spesa RunPod non leggibile),
`cancel` (run lento; l'annullamento riporta `run.finished.remote`). `IAS_STUB_PROTOCOL=1.2.0` simula
un motore senza `run.audio`; `IAS_STUB_STEP_S` regola la velocità; `IAS_STUB_SETTLE_S` fa durare il
saldo remoto di un run a pagamento annullato (come il motore vero, alla chiusura aspetta ogni
`run.finished` prima di uscire). `StubSchemaTests` controlla ogni risposta ed evento del motore finto,
scenario per scenario, contro `schemas/serve-1.3.0.schema.json` del motore (con
`Tests/Support/validate_stub.py` e l'interprete accanto a `IAS_ENGINE`): finché il ramo del motore
(T6a) non è su main lo legge da `origin/mac-app/t6a-engine` con git; se non lo trova il test fallisce.

**Uscita con un run a pagamento.** L'app annulla il run e mostra «Chiusura in corso: sto fermando il
job remoto…» finché arriva il suo `run.finished` (annullamento e saldo remoti fatti dal motore), al
massimo 2 minuti; poi chiude il motore. Se il tempo scade si chiude comunque: il job può restare attivo
su RunPod e il run successivo lo riaggancia. Un run gratuito si annulla come prima, senza attesa.

```sh
Scripts/make-app.sh
PROVA=$(mktemp -d)
IAS_SUPPORT_DIR="$PROVA" IAS_ENGINE="$PWD/Tests/Support/stub_engine.py" IAS_STUB_SCENARIO=cancel \
  .build/app/ImmersiveAIStudio.app/Contents/MacOS/ImmersiveAIStudio
```

Poi in Impostazioni › RunPod: una chiave palesemente finta (per esempio `sk-FAKE-prova`), endpoint
qualsiasi, Applica. Lo usano anche i test automatici (`StubContractTests`, `StubEngineSessionTests`)
attraverso il vero `BridgeClient`.

**Strumenti esterni.** Lanciata dal Finder l'app non ha il `PATH` della shell: al motore passa il
`PATH` con `/opt/homebrew/bin` e `/usr/local/bin` aggiunti e `IAS_BLENDER` (Blender scelto nelle
Impostazioni, altrimenti `/Applications/Blender.app` o `~/Applications/Blender.app`). Le Impostazioni
mostrano Blender e ffmpeg rilevati.

## Compilare, provare, avviare

Da `apps/macos`:

```sh
swift build
IAS_ENGINE="$PWD/../../.venv/bin/ias" swift test   # i test di contratto richiedono il motore reale,
                                                    # ffmpeg e una voce di sistema (`say`)
swift run ImmersiveAIStudio                         # apre la finestra con barra dei menu
```

Verifica rapida della localizzazione (stampa testi italiani ed esce):

```sh
.build/debug/ImmersiveAIStudio --self-check-localization
```

Se l'interfaccia mostra chiavi come `engine.notFound.title` invece dei testi, il bundle delle risorse
in `.build` è vecchio (per esempio contiene ancora una cartella `Resources/` dello scheletro):
cancellare `.build/*/debug/ImmersiveAIStudio_ImmersiveAIStudio.bundle` e ricompilare.

## Pacchetto .app (non firmato)

```sh
Scripts/make-app.sh
open .build/app/ImmersiveAIStudio.app
```

Lo script compila in release e crea `.build/app/ImmersiveAIStudio.app` (bundle id
`studio.immersive.ai.mac`, macOS minimo 15.0, regione di sviluppo `it`). Il bundle delle risorse
SwiftPM va accanto a `Contents/` perché è lì che lo cerca `Bundle.module`. L'app non è firmata: firma e
notarizzazione arrivano con T9, dopo l'ok sui costi.

## Localizzazione

Tutti i testi dell'interfaccia passano da `L(...)` (`String(localized:bundle: .module)`) con chiavi
simboliche; i testi italiani sono in `Sources/ImmersiveAIStudio/Resources/it.lproj/`
(`Localizable.strings` e, per i plurali, `Localizable.stringsdict`). Per aggiungere una lingua basta
una nuova cartella `xx.lproj` con le stesse chiavi. Non si usano string catalog (`.xcstrings`): una
semplice `swift build` non li compila.
