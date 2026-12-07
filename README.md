# Immersive AI Studio

Piattaforma universale, modulare ed estensibile per la produzione audiovisiva immersiva
assistita da intelligenza artificiale. L'astronomia è solo il primo dominio applicativo e il
primo benchmark; la stessa pipeline produce documentari, fiction, animazione, contenuti
educativi e, in futuro, esperienze interattive.

> Stato: **P0 – fondamenta architetturali**. Tutto gira in locale, gratis, offline.
> Nessun provider a pagamento è integrato; i provider "placeholder" sono segnalati nei report QA.

## Architettura in breve

```
            ┌───────────────────────── Universal Production Core ─────────────────────────┐
 brief ───▶ │ Production model · screenplay · storyboard/shots · USS compiler · continuity │
 (YAML)     │ validation/QA gate · approvals · cost guard · persistent store · workers     │
            └───────┬──────────────────┬──────────────────┬──────────────────┬────────────┘
                    │ plugin contract  │ provider contract│ render contract  │ delivery contract
            ┌───────▼──────┐   ┌───────▼───────┐  ┌───────▼────────┐  ┌──────▼──────────────┐
            │Domain plugins│   │ AI generation │  │ Rendering &    │  │ Delivery            │
            │ generic      │   │ LLM, TTS,     │  │ composition    │  │ 2D, stereo, VR180,  │
            │ astronomy    │   │ music, T2I... │  │ preview RT,    │  │ VR360 (ODS), dome,  │
            │ (history...) │   │ (local / API) │  │ Blender, UE    │  │ spatial, interactive│
            └──────────────┘   └───────────────┘  └────────────────┘  └─────────────────────┘
```

* **Universal Scene Specification (USS)** – formato intermedio versionato (`0.1.0`), JSON Schema
  pubblicato in `schemas/`, esportabile in **OpenUSD** (`.usda`) e **glTF 2.0**.
* Il Core non importa nessun plugin: i plugin si registrano via entry point
  `immersive_studio.plugins` e si abilitano da configurazione. Un test lo verifica (AST + run
  con il pacchetto Astronomy rimosso dall'interprete).

Documentazione: [PRD](docs/PRD.md) · [Architettura](docs/ARCHITECTURE.md) ·
[Modello dati](docs/DATA_MODEL.md) · [USS](docs/USS.md) · [Roadmap](docs/ROADMAP.md) ·
[Criteri di accettazione P0](docs/ACCEPTANCE.md) · [ADR](docs/adr/)

## Avvio rapido

Requisiti: Python ≥ 3.11, `ffmpeg`.

```bash
pip install -e ".[dev]"
ias plugins                                   # plugin installati
pytest -q                                     # suite completa (≈ 1 min)

# Caso 1: documentario scientifico (plugin Astronomy)
ias run productions/saturn.yaml --scale 0.5 --fps 12            # --aa 1 disattiva l'anti-aliasing

# Caso 2: fiction (solo plugin Generic)
ias run productions/enchanted_forest.yaml --scale 0.5 --fps 12

# Disabilitare Astronomy: il Core e le produzioni non scientifiche continuano a funzionare
ias run productions/enchanted_forest.yaml --plugins generic

# Qualità cinematografica (Blender Cycles, locale o GPU RunPod): vedi docs/GPU_RUNPOD.md
ias run productions/saturn.yaml --quality draft --gpu runpod --allow-paid

# Worker separati
ias run productions/saturn.yaml --external-workers   # accoda i render
ias worker --idle-exit 5                             # in un altro processo/macchina
```

Output per run in `studio-data/runs/<run_id>/`: USS (`uss/*.uss.json`, `*.usda`), audio
(`master.wav` stereo + `ambix.wav` FOA), deliverable (`deliveries/<formato>/`),
`quality_report.md`, `manifest.json` (hash di USS, frame, export, costi, provider, seed).

## Struttura

```
src/immersive_studio/
  core/        model, uss, plugins, pipeline, costs, store, continuity, validators, cinematography, brief
  providers/   contratti per capability + hub con cost guard + provider locali gratuiti
  render/      contratto backend, proiezioni (perspective/equirect/fisheye, stereo ODS), ray-caster, Blender
  delivery/    profili, encoding ffmpeg, audio (stereo + ambisonics), interop USD/glTF, runtime interattivo
  workers/     worker di render che consuma la coda persistente
src/ias_plugins/
  generic/     ambienti, personaggi, effetti, moto (procedurali, senza licenze)
  astronomy/   corpi celesti da dati di riferimento NASA, claim con fonti, validatori di fedeltà
productions/   saturn.yaml, enchanted_forest.yaml
```
