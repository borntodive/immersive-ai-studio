# Architettura

Modular monolith in Python con worker separati. Cinque livelli indipendenti, collegati solo da
contratti (Protocol) e dalla Universal Scene Specification.

## A. Universal Production Core (`immersive_studio.core`)

| Responsabilità | Modulo |
|---|---|
| Project/production management, modello dati | `model.py`, `brief.py` |
| Orchestrazione e workflow | `pipeline.py` (fasi checkpointate) |
| Sceneggiatura e storyboard | fase `screenplay` (provider LLM) → `Shot` |
| Scene e shot management, linguaggio di camera | `cinematography.py` (static, dolly, orbit, follow) |
| Continuità narrativa e audiovisiva | `continuity.py`, `validators.py` |
| Asset management e versionamento | `Asset`, `AssetLicense`, tabella `artifacts`, hash SHA-256 |
| Approvazioni | `ApprovalState`; render `final` bloccato se la produzione non è `approved` |
| Controllo costi | `costs.py` (`CostGuard`) |
| Quality assurance | `QualityReport` + gate prima del render |
| Persistenza | `store.py` (SQLite: run, stage, cache, coda job, artifact, costi) |

Il Core **non contiene logica di dominio**: un test AST vieta import di `ias_plugins` e letterali
di dominio nel codice del Core.

### Pipeline

```
load brief ─▶ require plugins ─▶ screenplay (LLM) ─▶ compile USS per scena ─▶ VALIDATE (gate)
   ─▶ assets (TTS, music, mix stereo+FOA) ─▶ render jobs ─▶ worker(s) ─▶ pack/encode ─▶ QA ─▶ manifest
                                                        └▶ interactive runtime package (no frames)
```

Ogni fase è indirizzata per contenuto (hash di input + versione della fase): una nuova esecuzione
riprende dai checkpoint. I job di render hanno ID deterministici; la coda sopravvive ai crash e i
job falliti vengono ritentati fino a 3 volte.

## B. Domain Plugins (`ias_plugins.*`)

Contratto `core.plugins.Plugin`: `sources`, `claims`, `templates`, `generators`, `validators`,
`narrative_rules`, `presets`. Scoperta via entry point `immersive_studio.plugins`, abilitazione
esplicita da configurazione (`enabled_plugins`). Un plugin rotto non rompe il Core (warning).

| Plugin | Stato |
|---|---|
| generic | ✅ P0 – ambienti (foresta, studio), personaggio a primitive, lucciole, walk/hover, validatore "a terra" |
| astronomy | ✅ P0 – sistema planetario da dati NASA, orbite, claim con fonti, validatori di fedeltà |
| history, nature, fiction, animation, aviation, education, architecture | roadmap (nessuna implementazione prematura) |

I template ricevono `TemplateContext` (production, scene, entity, continuity id, seed) e
restituiscono nodi USS con ID `<entity>/<parte>`: nessun tipo di dominio entra nella USS, solo
primitive e pattern generici (`LatitudeBands`, `RadialBands`, …) parametrizzati dal plugin.
I dati specifici del plugin vanno in `SceneSpec.extensions[<plugin id>]`.

## C. AI Generation Layer (`immersive_studio.providers`)

`Capability`: llm, text_to_image, image_to_video, text_to_video, text_to_3d, image_to_3d,
panorama, gaussian_splatting, texture, character, animation, motion, lip_sync, tts, music, sfx.

Ogni chiamata passa da `ProviderHub.call`: selezione per preferenza, **autorizzazione costi
prima dell'esecuzione**, commit/rilascio, log di provenienza (provider, seed, identità).
P0 integra solo provider locali e gratuiti (`TemplateLLM`, `OllamaLLM` opzionale,
`SystemTTS`/`PlaceholderTTS`, `ProceduralMusic`, `ProceduralTexture`) più uno stub a pagamento
(`CloudVideoStub`) che esiste solo per esercitare la policy di spesa.

## D. Rendering & Composition (`immersive_studio.render`)

* `RenderBackend`: `PreviewBackend` (ray-caster numpy deterministico con supersampling k×k in luce lineare), `BlenderBackend`
  (`blender_runtime.py` interpreta la USS dentro Blender: Cycles, materiali procedurali, cielo,
  camere pano/stereo/ODS, motion blur), `RunPodBackend` (stessi job su GPU serverless on-demand,
  vedi [GPU_RUNPOD.md](GPU_RUNPOD.md)), `UnrealBackend` (contratto, P2). La qualità è scelta da
  `render/quality.py` (`preview`, `draft`, `cinematic`).
* Le **proiezioni** sono separate dal motore (`projection.py`): perspective, equirect 360/180,
  fisheye 180 (domemaster). Lo stereo usa l'offset dell'occhio; nel 360 si usa
  **omni-directional stereo** (offset perpendicolare alla direzione orizzontale di vista).
* Composizione audio: mix stereo e **ambisonics FOA AmbiX** con sorgenti posizionate rispetto
  alla camera-ascoltatore.

## E. Delivery (`immersive_studio.delivery`)

`DeliveryProfile` = proiezione × occhi × packing × codec × metadati. Video prerenderizzati:
flat_2d, stereo_3d (SBS), vr180 (SBS), vr360 (TB, ODS), fulldome (domemaster), spatial_video
(master SBS + metadati; MV-HEVC in roadmap). I file VR180/VR360 ricevono i box
Spherical Video V2 (`st3d`, `sv3d`) direttamente nell'MP4 (`delivery/spatial_meta.py`), senza tool esterni. **Interactive** è una pipeline distinta: stessi USS
e asset, esportati in glTF 2.0 + OpenUSD con manifest runtime e profili dispositivo
(Meta Quest primo target, OpenXR generico, WebXR, Apple in roadmap).

## Infrastruttura

* **Local-capable**: tutto gira su un laptop (SQLite, numpy, ffmpeg).
* **Cloud-first**: store sostituibile con Postgres, coda consumata da worker remoti
  (`ias worker`), `compute="cloud_gpu"` con tariffa oraria: la stima viene autorizzata dal
  `CostGuard` prima di accodare i render. Nessuna GPU è noleggiata in P0.
* **Sicurezza**: credenziali solo da ambiente (`.env.example`), path degli asset validati contro
  traversal, plugin solo se abilitati, provider a pagamento disattivati di default.
* **Riproducibilità**: seed nello `StyleProfile`, rendering deterministico, manifest con hash
  di USS, frame, audio ed export.
