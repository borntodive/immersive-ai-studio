# ADR-0008: App macOS nativa attorno al motore esistente

Stato: accettato · 2026-12-09

## Contesto
Il motore Python (`immersive_studio` + `ias_plugins`, CLI `ias`) è maturo e testato. Serve
un'interfaccia Mac nativa senza riscriverlo. Mac di riferimento: M1 Pro, 16 GB RAM, ~25 GB liberi.

## Decisione
* **Frontend SwiftUI** (macOS 15+, Apple Silicon), pacchetto SwiftPM in `apps/macos/`. Niente Electron.
* **Ponte `ias serve`**: processo figlio dell'app, JSON-lines su stdin/stdout, contratto versionato
  con schema in `schemas/` e test da entrambi i lati. Il modulo vive in `immersive_studio/serve/`,
  fuori da `core/`. Tutti i log su stderr; all'avvio lo stdout reale viene duplicato su un
  descrittore privato e fd 1 dirottato su stderr, così `print()` e sottoprocessi (ffmpeg, `say`,
  ACE-Step, Blender) non possono corrompere il canale dati (lezione del PR #21).
* **Segreti** nel Keychain, passati al figlio solo come variabili d'ambiente; mai su disco, argomenti o log.
* **Ambiente Python** gestito dall'app con `uv` in `~/Library/Application Support/ImmersiveAIStudio`.
* **Blender**: app installata (`IAS_BLENDER`); Cycles Metal è già scelto dal runtime (verificato:
  device GPU, ≈ 6,5 s/frame in draft). `BlenderBackend` passa a un sottoprocesso non bloccante per
  progresso per frame e annullamento.
* **RunPod predefinito** per draft, cinematic, voce e musica; il render draft locale resta come
  opzione gratuita. I modelli audio non si installano sul Mac (disco e RAM insufficienti).
* **Job a pagamento**: ID remoto persistito prima dell'attesa, ri-aggancio alla ripresa, nessun
  ritentativo automatico senza nuova approvazione, costo parziale sempre registrato.
* **`run_id` deterministico** invariato; gli output esportati sono versionati per data/ora.
* **Distribuzione**: build locale non firmata finché Andrea non approva il costo del Developer ID.

## Alternative scartate
* **HTTP locale su 127.0.0.1**: porta da proteggere e ciclo di vita in più; stdin/stdout basta per un
  solo client e muore con l'app.
* **Incorporare Python nell'app (PythonKit)**: lega l'app ai dettagli interni del motore e alle sue
  dipendenze native.
* **Voce e musica in locale (MLX/MPS)**: pesi di più GB e 16 GB di RAM condivisi con Blender;
  rivalutabile su un Mac più capiente.
* **Wheel `bpy` sul Mac**: Blender.app è già installato e aggiornabile separatamente.

## Conseguenze
* Offline l'app produce preview e draft con voce di sistema e musica procedurale.
* Le modifiche a `render/`, al worker e a `pyproject.toml` richiedono il rebuild dell'immagine
  worker (~40 min, gratis) prima di un job a pagamento; l'app mostra lo stato di freschezza.
