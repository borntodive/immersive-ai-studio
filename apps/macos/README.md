# Immersive AI Studio per macOS

App nativa SwiftUI (macOS 15+, Apple Silicon) che pilota il motore Python solo tramite il processo
figlio `ias serve` (vedi `docs/SERVE.md` e `docs/adr/0008-app-macos.md`). L'app non legge mai lo store
SQLite del motore e, fino a T6, avvia il motore senza `RUNPOD_API_KEY` né variabili `IAS_RUNPOD_*`:
dall'app non è possibile alcuna spesa.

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

* **Render**: qualità anteprima (ray-caster) o bozza (Blender), sempre su questo Mac e gratis.
  Cinematografica e RunPod sono visibili ma disattivati fino a T6: il tipo delle opzioni non può
  esprimere né `gpu: runpod` né `approval`, e se una stima risultasse a pagamento l'avvio è rifiutato.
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
