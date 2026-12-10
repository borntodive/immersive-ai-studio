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

## Compilare, provare, avviare

Da `apps/macos`:

```sh
swift build
IAS_ENGINE="$PWD/../../.venv/bin/ias" swift test   # i test di contratto richiedono il motore reale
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
