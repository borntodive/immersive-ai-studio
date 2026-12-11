# PRD – Immersive AI Studio

Versione 0.5 (app macOS, sezioni 9–13; progetto di T5). Data: 2026-12-10.

> Questo file è l'**unica fonte di verità** del progetto. Se un altro documento, piano o messaggio lo
> contraddice, vale il PRD, oppure il PRD va aggiornato prima di procedere. Lo modifica solo il
> coordinatore; lo stato dei task (sezione 12) si aggiorna dopo ogni task completato.

## 1. Visione

Una piattaforma universale, modulare ed estensibile per la produzione audiovisiva immersiva
mediante intelligenza artificiale. Non è un planetario digitale né uno strumento solo per
documentari scientifici: l'astronomia è il **primo dominio** e il **primo benchmark**.

Generi supportati progressivamente: documentari, film, cortometraggi, animazione, contenuti
educativi, ricostruzioni storiche, turismo virtuale, simulazioni, esperienze narrative, mondi
virtuali interattivi.

## 2. Principi

1. **Core agnostico al dominio.** Nessuna logica di astronomia (o altro dominio) nel Core.
2. **Plugin di dominio** forniscono fonti, regole, asset, generatori, template, validatori,
   regole narrative e preset. P0: solo `generic` e `astronomy`.
3. **Provider intercambiabili** per ogni capability AI, dietro contratti stabili.
4. **Scene separate dai motori**: Universal Scene Specification (USS) come rappresentazione
   intermedia, renderer come adattatori.
5. **Delivery indipendenti**: 2D, stereo, VR180, VR360, fulldome, spatial video, interattivo.
   Meta Quest è il primo dispositivo, non un vincolo.
6. **Continuità audiovisiva by design**, non clip AI indipendenti concatenate.
7. **Hybrid** (generativo + procedurale + asset-based) è la modalità strategica.

## 3. Modalità di produzione

| Modalità | Descrizione | P0 |
|---|---|---|
| Generative | prevalentemente modelli AI generativi | contratti provider, nessun provider a pagamento |
| Procedural | geometrie, simulazioni, animazioni procedurali | ✅ (entrambi i casi di collaudo) |
| Asset-based | asset 3D, librerie, risorse esistenti | `AssetRef` glTF/USD nella USS, licenze tracciate |
| Hybrid | combinazione | ✅ valore di default di `Production.mode` |

## 4. Vincoli (invariati dal prompt precedente)

Cloud-first ma local-capable · provider intercambiabili · budget massimo **100 EUR/mese** ·
GPU on-demand · nessun acquisto non autorizzato · repository indipendente
(`immersive-ai-studio`) · modular monolith con worker separati · pipeline persistente ·
controllo costi · tracciabilità delle fonti · sicurezza · test automatici · riproducibilità.

## 5. Casi di collaudo

1. **Saturn – The Lord of the Rings** (documentario scientifico, plugin Astronomy). Primo proof of
   concept; non determina l'architettura del Core.
2. **Enchanted Forest** (cortometraggio fantastico, solo plugin Generic): ambiente, personaggio
   animato (Lumo), lucciole, narrazione e una battuta di dialogo spazializzata. Dimostra che
   contenuti non scientifici passano senza modifiche al Core.

P0 usa scene semplici e asset procedurali/gratuiti; nessun render definitivo ad alta risoluzione.

## 6. Requisiti funzionali P0

* Brief YAML → `Production` → screenplay (provider LLM) → shot → USS per scena.
* Validazione: JSON Schema USS, continuità (identità, illuminazione, tempo), fonti dei claim,
  camera fuori dalla geometria, validatori dei plugin usati.
* Gate QA: con errori il render non parte (niente spesa su scene invalide).
* Asset: voci (identità stabile per voce), musica, mix stereo + ambisonics FOA.
* Render tramite coda persistente consumata da worker (inline o processi separati).
* Delivery: flat 2D, stereo 3D, VR180, VR360 ODS, fulldome, spatial (master SBS), pacchetto
  interattivo (glTF + USD + manifest device-neutral).
* Report QA e manifest di riproducibilità per ogni run.
* Controllo costi con prenotazione, commit, rilascio, cap mensile e budget per produzione.

## 7. Fuori scope P0

Provider commerciali, render finali, Unreal, Gaussian splatting, lip sync, MV-HEVC,
UI web, multi-utente, plugin diversi da Generic/Astronomy.
Vedi [ROADMAP](docs/ROADMAP.md).

## 8. Criteri di accettazione

Vedi [ACCEPTANCE.md](docs/ACCEPTANCE.md) (ogni criterio è collegato al test che lo verifica).

## 9. App macOS – obiettivo

**Immersive AI Studio per macOS**: app nativa (Apple Silicon, macOS 15+) con cui Andrea crea
documentari e cortometraggi immersivi dal brief al video finale (flat 2D, stereo 3D, VR180, VR360,
fulldome). L'app **non riscrive il motore**: lo pilota tramite un contratto stabile.

Criterio di successo: sul Mac di Andrea, aprendo `productions/saturn.yaml`, si ottiene un video
draft flat 2D con voce italiana maschile (Qwen3-TTS), musica (ACE-Step) e mappe reali; con un click
approvato, la stessa produzione in qualità cinematic su RunPod entro il budget.

## 10. App macOS – requisiti

### Vincoli non negoziabili
1. Budget massimo **100 EUR/mese** su tutti i servizi a pagamento. Nessun acquisto senza
   autorizzazione esplicita di Andrea.
2. **Ogni job a pagamento si approva prima** (render, voce, musica): l'app mostra secondi GPU, EUR,
   spesa del mese, residuo, e parte solo dopo "Approva e spendi". `cinematic` richiede anche
   `approval: approved` nel brief.
3. **Un job pagato non si perde mai e non si ripaga mai**: ID del job remoto salvato prima
   dell'attesa, ri-aggancio alla ripresa, output scritto su disco man mano e in modo atomico,
   nessun ritentativo automatico a pagamento senza nuova approvazione, costo dei blocchi riusciti
   sempre registrato, output versionati (cartella con data/ora) senza sovrascrivere i precedenti.
4. **Licenze pulite**: solo modelli e asset con uso commerciale permesso; licenza, credito, URL e
   sha256 per ogni asset; `CREDITS.txt` e titoli di coda generati.
5. **Segreti** mai nel repo né nei log. Sul Mac: Keychain, passati al motore solo via ambiente.
6. **Architettura del motore invariata**: il Core non importa `ias_plugins` e non contiene letterali
   di dominio; l'app parla col motore solo tramite il contratto `ias serve`.
7. Lingua: UI in italiano (localizzabile); codice, commenti e nomi in inglese; documentazione in
   italiano.

### Dove gira cosa (decisione di Andrea, 2026-12-09)
| Lavoro | Predefinito | Alternativa |
|---|---|---|
| Preview (ray-caster) | Mac, gratis | – |
| Render draft | RunPod (~0,50 EUR per Saturno flat 2D, ~20 min) | Mac, Cycles Metal, gratis (~1 h 40 min misurati su M1 Pro) |
| Render cinematic | RunPod | – |
| Voce Qwen3-TTS, musica ACE-Step | RunPod | nessuna in locale (vedi sotto) |

Il Mac di riferimento (M1 Pro, 16 GB RAM, ~25 GB liberi) non ospita i pesi dei modelli audio.
Offline l'app produce comunque video con voce di sistema e musica procedurale (provider gratuiti
già presenti). Voce e musica già pagate si riusano dalla cache finché testo, voce e seed non cambiano.

### Schermate
1. **Progetti**: produzioni (brief YAML), stato, ultimo render, spesa per produzione.
2. **Editor brief**: form + YAML affiancati, validazione live, plugin, delivery, voce, musica, budget.
3. **Storyboard**: scene, battute (testo originale e testo parlato), claim con fonti, inquadrature con
   preview e avvisi QA.
4. **Provini**: ascolto voce e musica prima del render; rigenerazione di una singola battuta.
5. **Render**: qualità e destinazione, stima calibrata, spesa mensile e residuo, "Approva e spendi",
   progresso per scena/frame, log, annullamento.
6. **Output**: player (2D; SBS ed equirect navigabile), report QA, manifest, crediti, export, versioni
   precedenti.
7. **Impostazioni**: Keychain (`RUNPOD_API_KEY`, token GHCR), endpoint, prezzo, cap mensile, salute
   endpoint, freschezza dell'immagine worker.

## 11. App macOS – architettura e stack

Dettagli e alternative scartate in [ADR-0008](docs/adr/0008-app-macos.md).

* **Frontend**: SwiftUI + Swift Concurrency, `@Observable`, pacchetto SwiftPM in `apps/macos/`.
  Stato dell'app in file JSON; la fonte di verità della pipeline resta lo store SQLite del motore.
* **Ponte**: sottocomando `ias serve` (modulo `immersive_studio/serve/`, fuori da `core/`):
  JSON-lines su stdin/stdout, contratto versionato, schema pubblicato in `schemas/`. All'avvio il
  processo riserva lo stdout reale al canale dati e dirotta fd 1 su stderr, così nessun
  sottoprocesso può sporcare il canale.
* **Ambiente Python**: creato dall'app con `uv` in
  `~/Library/Application Support/ImmersiveAIStudio` (solo il motore: nessun peso di modelli).
* **Blender**: app installata (`IAS_BLENDER`, configurabile); Cycles Metal già rilevato dal runtime.
* **RunPod**: due endpoint serverless: `ias-gpu-worker` (render) e `ias-audio-worker` (voce e musica),
  ciascuno con la propria immagine.
* **Stima costi**: fattore di correzione calcolato dallo storico stimato/reale (tabella `costs` +
  billing API) al posto del margine fisso.
* **Distribuzione**: build locale non firmata; firma e notarizzazione solo dopo l'ok di Andrea
  (Apple Developer Program ~99 USD/anno).

## 12. App macOS – task

Stati: da fare · in corso · completato. Un PR per task, CI verde, nessun test disattivato.
I task che toccano i file in `.github/worker-code-paths.txt` richiedono il rebuild dell'immagine
worker (~40 min, gratis) prima di un job a pagamento.

| # | Task | Stato | Rebuild worker |
|---|---|---|---|
| T0 | PRD unico in radice + ADR-0008 | completato | no |
| T1 | Sicurezza dei job pagati: ID job RunPod persistito per blocco, ri-aggancio, blocchi già su disco saltati, nessun ritentativo automatico a pagamento, costo parziale registrato, output versionati | completato (PR #26) | sì |
| T2 | Ponte `ias serve` + schema e test del contratto | completato (PR #25) | no |
| T3a | Audio a pagamento, lato motore: client job RunPod condiviso con il render, provider remoti voce e musica, saldo per ID del job remoto anche nell'hub, cache audio per contenuto, stima divisa per voce/musica/render, tetto di spesa approvato per run, ponte 1.1.0 | completato (PR #28; test di contratto client↔worker in PR #29) | sì (tocca `render/runpod.py`) |
| T3b | Audio a pagamento, lato worker: handler `voice_design`/`tts`/`music`, immagine `ias-audio-worker` con pesi inclusi a revisione fissata, workflow con sola build sui PR e deploy manuale, endpoint dedicato | completato (PR #27); deploy e provino reale in attesa dell'ok di Andrea | immagine audio nuova |
| T4a | Pacchetto SwiftPM `apps/macos/`, client del ponte `ias serve` (processo figlio, JSON-lines, eventi, versione del protocollo), ricerca del motore, test contro il motore reale, job CI macOS | completato (PR #30) | no |
| T4b | Schermata Progetti ed Editor brief (form + YAML affiancati, validazione live via ponte) | completato (PR #31) | no |
| T5a | Motore, ponte 1.2.0: elenco dei run (`runs.list`), archivio versionato degli export collegato a CLI e ponte, inizio di fase osservabile, log per run, ultimo fotogramma nel progresso, annullamento del job RunPod remoto | completato | no (nessun file di `render/`) |
| T5b | App: schermate Render (preview e draft locale, progresso, log, annullamento) e Output (player, report QA, crediti, versioni), colonne ultimo render e spesa nei Progetti | completato | no |
| T6a | Motore, ponte 1.3.0: destinazione audio per run, proprietà dei job nel registro audio, annullamento remoto solo dei propri job, chiusura che non lascia conti a metà, stato RunPod (salute endpoint, immagine, freschezza) | completato | no (nessun file di `render/` o `workers/`) |
| T6b | App: chiave nel Keychain, impostazioni RunPod, stima con "Approva e spendi", spesa reale del mese, stato endpoint | in corso (manca solo la prova a schermo) | no |
| T6c | Calibrazione della stima sui costi reali: solo dopo il primo run a pagamento approvato (oggi non esistono dati) | da fare | no |
| T7 | Provini voce/musica e rigenerazione della singola battuta | da fare | no |
| T8 | VR e fulldome: anteprima navigabile; titoli di coda con crediti | da fare | da valutare |
| T9 | Packaging (solo dopo l'ok di Andrea sui costi di firma) | da fare | no |

Ordine: T1 e T2 in parallelo (file distinti) → T3 → T4a → T4b → T5a ∥ T5b → T6a ∥ T6b → T6c → T7 → T8 → T9.

### T3 – progetto (2026-12-09)

**Due endpoint RunPod distinti.** Render: `ias-gpu-worker` (invariato). Audio: `ias-audio-worker`, immagine
propria (PyTorch CUDA, Qwen3-TTS, ACE-Step 1.5), variabile `IAS_RUNPOD_AUDIO_ENDPOINT`. Motivi: dipendenze
incompatibili con `bpy`, avvio a freddo del render non appesantito, un job audio non può finire su
un'immagine render vecchia. I pesi dei modelli sono dentro l'immagine a revisione fissata: la cache modelli
di RunPod ammette un solo modello per endpoint, un volume di rete è un servizio a pagamento, lo
scaricamento all'avvio sarebbe tempo GPU pagato a ogni partenza.

**Contratto dei job audio (versione 1).** Ingresso `{"task", "contract": 1, ...}`; errore `{"error": str}`.

| task | ingresso | uscita |
|---|---|---|
| `voice_design` | `description`, `language`, `ref_text`, `seed` | `audio: {format, b64}`, `info` |
| `tts` | `language`, `seed`, `ref: {b64, text}`, `lines: [{id, text}]` | `clips: {id: {format, b64}}`, `info` |
| `music` | `caption`, `duration_s`, `seed`, `steps` | `audio: {format, b64}`, `info` |

Audio di ritorno compresso (voce FLAC, musica OGG); l'uscita codificata di un job resta sotto 8 MB,
altrimenti il worker risponde con errore e il client divide il lavoro. `info` riporta modello, revisione,
secondi di calcolo e versione del contratto.

**Regole di spesa.**
* La voce di riferimento si genera una volta, torna sul Mac e viaggia con ogni job `tts`.
* Le battute mancanti partono in un solo job per run (diviso solo per il limite di 8 MB); la cache resta
  per singola battuta, sotto `workdir/cache/audio/`, indicizzata per contenuto (testo, voce, lingua, seme,
  modello): cambiare una battuta ripaga solo quella.
* Ogni job audio segue le regole di T1: ID remoto su disco prima dell'attesa, ri-aggancio, saldo per ID
  remoto, costo parziale registrato anche in caso di errore, un solo tentativo per approvazione.
* Nessun ripiego silenzioso: se il brief chiede la voce o la musica a pagamento e la spesa non è
  approvata, il run si ferma con errore esplicito invece di usare un motore locale.
* La stima non chiama mai un fornitore a pagamento: usa le clip in cache o una durata stimata dal numero
  di parole, ed è divisa in voce, musica e render. La stima audio è marcata "non calibrata" finché non
  c'è un provino reale.
* Tetto per run: l'importo approvato entra nel motore; nessun nuovo passo a pagamento parte se la sua
  stima porta la spesa del run oltre quel tetto. Il tetto agisce sulle stime: il costo reale di un passo
  già partito può superarla (render storico ≈ 1,3× la stima). Dopo la voce reale il numero di frame è noto: se il render non rientra più nel tetto
  il run si ferma prima del render e la voce pagata resta in cache.
* Il ponte chiede l'approvazione per qualunque componente a pagamento, non solo per il render. Protocollo
  1.1.0 (aggiunta compatibile: stima con le tre voci).

**Fatti verificati sulla documentazione RunPod (2026-12-09).** Carico massimo di `/run` 10 MB. Risultato
di un job `/run` conservato 30 minuti dopo il completamento, durata fissa; `/status` di un job scaduto
risponde 404. Durata massima predefinita di un job via REST 5 minuti (il deploy la imposta a 60).
Il tempo di attesa dopo l'ultimo job (5 s nel nostro deploy) è fatturato; `delayTime` include l'avvio a
freddo. Limite di dimensione dell'uscita via `/status`: non documentato, da qui il tetto prudente di 8 MB.

### T4 – progetto (2026-12-10)

**Pacchetto.** `apps/macos/` con tre target: `IASBridge` (client del ponte, solo Foundation), `StudioKit`
(stato e logica senza viste: libreria dei progetti, documento brief, validazione) e `ImmersiveAIStudio`
(viste SwiftUI). Unica dipendenza esterna: Yams 6.3.0 (MIT), versione fissata, usata solo per leggere lo YAML.

**Il testo YAML è la fonte di verità del brief.** Il form è una vista su pochi campi di primo livello
(nome, lingua, modalità, plugin, delivery, voci, musica, budget, fps). Una modifica dal form è una
modifica mirata del testo: commenti e resto del file restano identici byte per byte (verificato dai test
su `productions/*.yaml`). `approval` non è nel form: fa parte del controllo di spesa (T6).

**Validazione.** Solo tramite `brief.validate` con `brief_text`, con ritardo dopo la digitazione; le
risposte superate da una modifica successiva vengono scartate. Riga e colonna del ponte sono in punti di
codice Unicode, convertite per l'editor.

**Progetti.** Elenco dei brief (file scelti dall'utente, ricordati in un file JSON in Application Support)
con stato di validazione. Ultimo render e spesa per produzione arrivano con T5, tramite un metodo del
ponte: l'app non legge mai lo store SQLite del motore.

**Motore.** L'app cerca l'eseguibile `ias` in quest'ordine: percorso scelto nelle impostazioni, variabile
`IAS_ENGINE`, ambiente gestito in Application Support, `PATH`. Se manca mostra "Motore non trovato" con
le istruzioni. La creazione automatica dell'ambiente con `uv` passa a T9 (packaging). Fino a T6 il
processo figlio parte senza `RUNPOD_API_KEY` e senza variabili `IAS_RUNPOD_*`: da T4 nessuna spesa è possibile.

### T5 – progetto (2026-12-10)

**Prova fatta prima di progettare** (draft locale di Saturno 240×134, 1 fps, Blender 5.3 su M1 Pro, tramite
`ias serve`): i fotogrammi avanzano durante il render (il ponte conta i PNG su disco), dopo `run.cancel`
non restano processi Blender o ffmpeg, il run rilanciato completa, il video è H.264 + AAC. Quindi il
backend Blender **non** viene riscritto e nessun file di `render/` cambia: T5 non richiede rebuild del worker.

**Ponte 1.2.0** (aggiunte compatibili, ognuna annunciata da una capacità in `hello`):

| Capacità | Aggiunta |
|---|---|
| `runs.list` | metodo `runs.list` `{production_id?, workdir?, limit?}` → `{runs: [{run_id, production_id, state, started, finished, quality, backend, deliveries, exports, cost_eur, archives: [{path, created}]}]}`, dal più recente |
| `run.archive` | metodo `run.archive` `{run_id, dest?}` → `{run_id, path}`: copia versionata con `archive_exports`, mai sovrascritta; `run.start` accetta `archive: true` (archivio automatico a run riuscito, percorso in `run.finished.result.archive`). Destinazione predefinita `<workdir>/exports`. Anche `ias run --archive [DIR]` |
| `run.stage.started` | evento `run.stage` con `status: "started"` all'inizio di ogni fase calcolata |
| `run.log` | `run.start` e `run.status` riportano `log`: file di testo con l'uscita del processo del run |
| `run.job.latest_frame` | `run.job` riporta `latest_frame`: percorso dell'ultimo PNG scritto |
| `run.cancel.remote` | `run.cancel` annulla anche il job RunPod in corso (ID già persistito da T1) e ne registra il costo parziale; un job remoto annullato non viene mai rimesso in coda |

Nessun campo nuovo entra nell'impronta del run: i `run_id` esistenti non cambiano (test dedicato).

**App.**
* Render: qualità preview o draft, sempre in locale; RunPod e cinematic visibili ma disattivati fino a T6;
  `approval` non viene mai inviato. Formato predefinito `flat_2d`, `deliveries` sempre esplicito.
* Il motore cerca ffmpeg e Blender nel `PATH`: lanciata dal Finder l'app non eredita quello della shell,
  quindi aggiunge `/opt/homebrew/bin` e `/usr/local/bin` e passa `IAS_BLENDER` (Blender.app rilevato o
  scelto nelle impostazioni). Se ffmpeg o Blender mancano, avviso prima di partire.
* Un run alla volta. Chiudere l'app annulla il run: conferma prima di uscire; il Mac resta sveglio
  durante un run.
* Un solo lettore degli eventi del ponte, che li distribuisce alle schermate.
* Output: player per il flat 2D, report QA, crediti, cartella del run, versioni archiviate.
* Cartella di supporto sostituibile con `IAS_SUPPORT_DIR`: le prove non toccano mai i dati veri in
  Application Support.

#### T5 – esito (2026-12-10)

Differenze rispetto alla tabella di progetto:
- `run.status` risponde `interrupted` (o l'esito dell'ultimo risultato su disco) dove 1.1.0 diceva `unknown`.
- L'esito dell'annullamento remoto arriva in `run.finished.remote`; la risposta di `run.cancel` resta immediata e invariata.
- `run.archive` accetta anche `workdir` e può rispondere `run_active`; nuovo codice d'errore `not_archivable`.
- `run.cancel.remote` è annunciata anche senza chiave RunPod (senza chiave non tocca nulla di remoto).
- `estimate` e `run.start` sono eseguiti uno alla volta per cartella di lavoro; lo store aspetta fino a 30 s un altro scrittore.
- Player dell'app: `AVPlayerView` di AppKit. Il `VideoPlayer` di SwiftUI fa cadere l'app costruita con SwiftPM.

Verificato a schermo (cartella di supporto separata, motore 1.2.0): anteprima di Saturno fino al video nel player, controllo qualità e crediti; bozza Blender con avanzamento, ultimo fotogramma e tempo residuo; annullamento con conferma, nessun processo Blender residuo; ultimo render e stato nell'elenco Progetti; il motore esce alla chiusura dell'app.

Limiti noti:
- Annullamento remoto provato solo con trasporti finti: mai contro RunPod reale (prima prova in T6, con approvazione).
- Alla chiusura il server aspetta 15 s per run; un annullamento remoto lento può finire dopo. I registri su disco tengono i conti giusti per il run successivo.
- Un annullamento durante la copia in archivio segna come annullato un run già riuscito.
- Un job RunPod il cui id non è ancora salvato su disco non può essere annullato.
- **Da chiudere in T6, prima di accendere RunPod nell'app**: l'annullamento remoto agisce su ogni job audio `submitted` del registro condiviso della cartella di lavoro. L'app usa una sola cartella per tutti i progetti: annullare un run potrebbe fermare e addebitare un job pagato di un altro run interrotto, che andava riagganciato. Oggi è inerte (il motore parte senza chiave). Stessa scadenza per l'annullamento durante la copia in archivio.
- Crash della lettura del log corretto spostando l'attesa in una funzione separata; causa di fondo nel runtime Swift non identificata.
- CI di #33 gira con il motore 1.1.0 finché #32 non è unito: l'app contro 1.2.0 è provata solo in locale.
- Non provati a schermo: archivio delle versioni dall'app, pannello Log aperto, conferma di chiusura con render attivo, Impostazioni (Blender/ffmpeg). L'audio del video non è stato ascoltato (la traccia AAC è presente nel file).

### T6 – progetto (2026-12-10)

**Fatto di partenza.** Il motore sceglie voce e musica RunPod da solo ogni volta che chiave ed endpoint audio
sono nell'ambiente. Appena l'app passa la chiave, anche l'anteprima gratuita diventerebbe a pagamento.
Quindi la destinazione dell'audio diventa una scelta esplicita per run.

**Ponte 1.3.0** (aggiunte compatibili, ognuna annunciata da una capacità in `hello`):

| Capacità | Aggiunta |
|---|---|
| `run.audio` | opzione `audio: "local" \| "runpod"` su `estimate` e `run.start`. `local`: i provider a pagamento non vengono mai scelti, nemmeno con chiave ed endpoint presenti. `runpod`: comportamento attuale. Omessa: comportamento attuale (CLI e client 1.2.0 invariati). Non entra nell'impronta: `run_id` invariati |
| `ledger.owner` | ogni job nel registro audio porta `run_id` di chi lo ha inviato o riagganciato. L'annullamento remoto ferma e salda solo i job del proprio run; quelli senza proprietario o di altri run non vengono toccati (restano da riagganciare) |
| `runpod.status` | metodo `runpod.status` `{}` → `{key: bool, render: E, audio: E}` con `E = {configured: bool, endpoint: str\|null, health: {status: "ok"\|"error"\|"not_configured", workers: {idle, running, throttled}\|null, jobs: {in_queue, in_progress}\|null, error: str\|null}, image: str\|null, fresh: true\|false\|null, fresh_detail: str\|null}`. `fresh` è `null` quando non si può calcolare (motore non in un checkout git, immagine senza tag di commit): mai verde per difetto. Solo letture gratuite; timeout brevi; non solleva mai |
| `run.blocked.early` | `run.start` a pagamento rifiuta subito, prima di ogni prenotazione: `not_configured` (chiave o endpoint mancanti per un componente a pagamento) e `brief_not_approved` (qualità `cinematic` senza `approval: approved` nel brief) |

Altre regole del motore:
* Chiusura (`Server.close`, fine di stdin): l'attesa copre l'annullamento remoto più lento; se scade, i job restano `submitted` e si riagganciano al run successivo. Mai un job saldato a metà.
* Un annullamento che arriva dopo la fine del lavoro (durante la copia in archivio) non cambia l'esito `passed` e non sporca lo store: il run rilanciato costa 0 e non invia nulla (test).
* La prenotazione fatta prima di un blocco viene rilasciata (test).
* Nessuna chiamata reale a RunPod nei test: solo trasporti finti. Nessuna base URL sostituibile.

**App.**
* **Chiave**: solo nel Keychain (servizio `studio.immersive.ai.mac`, account `RUNPOD_API_KEY`). Mai in `settings.json`, nei log o nei messaggi d'errore. Le variabili `RUNPOD_*` ereditate dall'ambiente dell'app restano scartate. Con `IAS_SUPPORT_DIR` impostato l'app usa un deposito su file dentro quella cartella, mai il Keychain vero: le prove non leggono né cancellano la chiave di Andrea.
* **Impostazioni RunPod** (non segrete, in `settings.json`): endpoint render, endpoint audio, prezzo al secondo render e audio, tetto mensile (predefinito 100). Passate al motore come `IAS_RUNPOD_ENDPOINT`, `IAS_RUNPOD_AUDIO_ENDPOINT`, `IAS_RUNPOD_EUR_PER_S`, `IAS_RUNPOD_AUDIO_EUR_PER_S` e `monthly_cap`. Cambiarle riavvia il motore (mai con un run attivo). Pannello stato da `runpod.status`.
* **Render**: "Dove" = questo Mac o RunPod; "Audio" = voce di sistema e musica procedurale (gratis) o RunPod. L'app invia sempre `gpu` e `audio` espliciti. Senza capacità `run.audio` le scelte a pagamento restano spente e la chiave non viene passata al motore.
* **Approva e spendi**: foglio con secondi GPU ed EUR per voce, musica e render, totale, già speso per questo run, avviso "stima non calibrata", spesa del mese e residuo presi da `spend.month` (che include la fatturazione RunPod). Il pulsante è attivo solo se: capacità `render.runpod`/`audio.runpod` per i componenti scelti, `within_caps`, `spend.month.runpod_status == ok`, brief salvato e valido, per `cinematic` `approval: approved` nel brief.
* L'approvazione vale per il totale mostrato, legato al contenuto del brief salvato e alle opzioni: ogni modifica la annulla. Un clic = un solo `run.start` con `approval.approved_total_eur`. Dopo fallito, bloccato o annullato: nuova stima, nuovo clic. Nessun ritentativo automatico.
* `cinematic`: il foglio non scrive mai `approval: approved` nel brief. Sono due cancelli, due azioni distinte: l'utente lo imposta nell'editor.
* Annullamento di un run a pagamento: la conferma dice che il job remoto viene fermato e il tempo già usato viene addebitato; l'esito mostra `run.finished.remote`. Uscire con un run a pagamento attivo: stessa conferma.
* Compatibilità: con un motore 1.2.0 l'app si comporta come T5.

**Verifica senza spesa.** Motore: trasporti finti. App: test con servizi finti e, a schermo, un motore finto (script che parla il protocollo, passato con `IAS_ENGINE`) che recita approvazione, blocco e annullamento remoto. La prova reale da capo a fondo resta **non verificata** fino al provino approvato da Andrea.

#### T6 – esito (2026-12-10)

Differenze rispetto al progetto:
- Registro audio: due campi, `run_id` (chi ha inviato il job) e `owner` (chi lo possiede ora, aggiornato al riaggancio).
- `not_configured` vale per ogni `run.start` a pagamento, anche da un client 1.2.0 (prima: `approval_required`, poi blocco nel processo del run). `audio: runpod` esplicito senza chiave o endpoint è rifiutato, mai ripiego silenzioso.
- L'app invia `audio` solo se il motore annuncia `run.audio` (un motore 1.2.0 rifiuta parametri sconosciuti; senza quella capacità la chiave non gli viene passata, quindi l'audio è comunque locale).
- Chiave al motore in due tempi: avvio senza chiave, lettura di `hello`, riavvio con chiave ed endpoint solo se c'è `run.audio`.
- Il pulsante "Approva e spendi" richiede anche `ledger.owner` e che il totale stia nel residuo del mese.
- **Bug trovato in verifica e corretto**: voce gratuita e voce pagata scrivevano negli stessi file (`audio/voice/`); dopo gratis → RunPod → gratis il video gratuito conteneva audio pagato. Ora ogni motore audio ha la sua cartella (`audio/voice-<motore>/`, `audio/music-<motore>/`) e le fasi voce, musica e mix riusano un file solo se la sua impronta sha256 coincide. `run_id` e chiavi di fase invariati; il mix dei run esistenti viene rifatto una volta, gratis.
- Un errore nell'invio di un evento non chiude più un run senza annullamento remoto.
- Causa del crash della lettura del log (T5) trovata: chiusura come argomento predefinito di `delay` in `RenderCenter.init` e `BriefValidator.init` (Swift 6.3.3). Corretta in entrambi.
- L'approvazione è legata allo SHA-256 del brief salvato (ricalcolato al clic), alle opzioni e all'avvio del motore.

Verificato: 152 test Swift contro motore 1.2.0 e 1.3.0; suite del motore; percorso dei soldi di T6a riletto dal coordinatore; avvio dell'app con motore finto e chiave finta (due tempi osservati, chiave presente solo nel file segreto della cartella di prova).

**Non verificato**:
- Nessuna schermata di T6 vista a schermo (foglio di approvazione, Impostazioni RunPod, annullamento a pagamento).
- Keychain: provato solo il giro aggiungi/leggi/sostituisci/cancella con un servizio di test; la voce vera dell'app mai esercitata.
- Nulla contro RunPod reale: annullamento remoto, `runpod.status` (forma di `/health` dedotta), proprietà dei job, fatturazione.

Limiti noti:
- Cambiare audio (gratis ↔ RunPod) cambia la durata delle battute: il render va rifatto. La stima lo prezza per intero, quindi l'approvazione lo copre.
- Il saldo di job audio già fatturati di un run morto può essere attribuito al run successivo (contato una volta sola).
- Uscita con run a pagamento: l'app invia l'annullamento e aspetta `run.finished` fino a 120 s (schermata "Chiusura in corso"), poi ferma il motore. Allo scadere esce comunque: il motore, rimasto solo, completa annullamento e saldo anche con i canali chiusi (provato con processo reale e trasporto finto). Il dialogo dice che il job può essere ancora in corso e verrà riagganciato. La schermata di chiusura non è stata vista a schermo.
- Nessun workflow impone la freschezza dell'immagine audio.

## 13. App macOS – decisioni

| Data | Decisione |
|---|---|
| 2026-12-09 | PRD unico in radice (`PRD.md`); `docs/PRD.md` spostato qui. |
| 2026-12-09 | RunPod predefinito per draft, cinematic, voce e musica; render draft locale (Cycles Metal) resta come opzione gratuita. Nessun modello audio in locale. |
| 2026-12-09 | Il `run_id` resta deterministico (evita di ripagare); il versionamento avviene sugli output esportati. |
| 2026-12-09 | T1: la spesa si salda per ID del job remoto (tabella `billed_jobs`), nella stessa transazione del ledger: ogni job RunPod è contato una volta sola tra errori e riprese. Un job a pagamento ha un solo tentativo per approvazione. Un job remoto fallito che riporta tempo è registrato a quel costo; uno in timeout a 0 EUR. |
| 2026-12-09 | T2: protocollo `ias serve` 1.0.0; ogni run in un processo figlio; run a pagamento rifiutati senza `approval.approved_total_eur` (tolleranza 1 % + 0,01 EUR sulla stima ricalcolata). USD RunPod contati 1:1 come EUR. |
| 2026-12-09 | T3: endpoint audio separato; pesi nell'immagine a revisione fissata (`docker/audio-worker/models.json`); un solo modello in memoria video alla volta; ACE-Step resta caldo tra i job; modello linguistico di ACE-Step escluso (non usato). Durata massima di un job audio 20 minuti. |
| 2026-12-09 | T3: il tetto passato dal ponte al motore è cumulativo per `run_id`: spesa già saldata + importo approvato × 1,01 + 0,01 EUR. Un errore di un job audio remoto chiude il run come errore, con il costo registrato. I provider remoti non entrano nell'impronta del run: i `run_id` esistenti non cambiano. |
| 2026-12-09 | T3: stima audio non calibrata: 0,0005 EUR/s con margine 2×, parametri modificabili via `IAS_*`. |
| 2026-12-10 | T4: YAML come fonte di verità del brief, form come vista con modifiche mirate del testo; Yams 6.3.0 (MIT) solo in lettura; bootstrap `uv` dell'ambiente rinviato a T9; colonne "ultimo render" e "spesa" dei Progetti rinviate a T5. |
| 2026-12-10 | T4: editor YAML basato su `NSTextView` (sostituzioni automatiche di virgolette e trattini disattivate, posizionamento del cursore per riga). Un client del ponte guida un solo processo; per riprovare dopo un errore se ne crea uno nuovo. Senza `IAS_ENGINE` i test di contratto Swift falliscono, non vengono saltati. |
| 2026-12-10 | T6: audio a pagamento scelto per run (`audio`), mai implicito; calibrazione rinviata a T6c perché senza dati reali sarebbe inventata; "Approva e spendi" non modifica mai il brief. |
| 2026-12-10 | T5: backend Blender invariato (progresso e annullamento già garantiti dal ponte, verificato con una prova reale); T5 diviso in T5a (motore) e T5b (app); RunPod dall'app resta spento fino a T6. |
| 2026-12-09 | Misura su M1 Pro: draft 960×540 con mappe reali ≈ 6,5 s/frame su Cycles Metal (Blender 5.3.0). |

Limiti noti da chiudere nei task successivi:
* Il tetto per run non interrompe un render in corso quando il costo reale supera la stima: controllo
  tra un blocco e l'altro e stima calibrata in T6.
* Worker audio mai eseguito su GPU: build completa dell'immagine (~27 GB), caricamento dei modelli
  offline, memoria video su 24 GB, velocità, costo reale e ripetibilità a parità di seme si verificano
  solo con il deploy manuale e un provino approvato.
* Un job `tts` la cui uscita supera 8 MB è pagato e non restituisce nulla: il client divide in modo
  prudente (150 s di parlato stimato per job) ma non ritenta da solo.
* Il ponte non annulla un job RunPod già inviato (T5, ora possibile con l'ID persistito da T1).
* RunPod conserva il risultato di un job 30 minuti dopo il completamento: se il processo locale muore
  e riparte più tardi, quel blocco va ripagato. Mitigazione possibile in seguito: uscita su storage
  esterno (servizio in più, serve l'ok di Andrea).
* App: il bundle delle risorse SwiftPM sta nella radice del `.app` (lì lo cerca `Bundle.module`): impedisce
  la firma del codice, da sistemare in T9.
* App: non ancora provati a schermo "Nuovo brief", "Aggiungi brief…" (pannello di sistema), Impostazioni,
  avviso di conflitto su disco; la logica è coperta dai test.
* `tests/test_worker_paths.py` fallisce se il percorso del repo contiene spazi (difetto del test).

Costi del deploy audio (verificati sulla documentazione il 2026-12-09): archiviazione e traffico delle
immagini su GHCR sono oggi gratuiti (GitHub avvisa un mese prima di cambiare). RunPod elenca il disco
del container a circa 0,10 USD/GB/mese ma non dice se lo fattura con zero worker attivi: caso peggiore
per 40 GB ≈ 4 USD/mese. Da controllare sulla fattura dopo il primo deploy.

Domande aperte: posizione del file di riferimento `voce-italiana/saturno-voce-qwen.mp3` (non è in
`main`); costo reale di voce e musica su RunPod (da misurare al primo provino, T3).
