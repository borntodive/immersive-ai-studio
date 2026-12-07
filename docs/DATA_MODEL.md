# Modello dati

Definito in `src/immersive_studio/core/model.py` (Pydantic v2). `Production` sostituisce
`Documentary` come entità centrale; il tipo di produzione è un dato (`ProductionType`), non una
classe.

```
Project 1─* Production ─ ProductionType (requires_factual_sources, default_mode)
              │  mode: generative | procedural | asset_based | hybrid
              │  plugins: DomainPlugin*      style: StyleProfile (palette, look, seed)
              │  continuity: ContinuityProfile (10 dimensioni attivabili + tolleranze)
              │  deliveries: DeliveryFormat*  budget_eur  approval: ApprovalState  version
              ├─* Episode ─* Sequence ─* Scene ─* Shot (duration, CameraPath, approval)
              │                            ├─ environment_id → Environment (continuity_id, template, params)
              │                            ├─ character_ids → Character (continuity_id, appearance, voice_id, template)
              │                            ├─ prop_ids → Prop (continuity_id, template)
              │                            ├─ Lighting · Animation* (generator) · Narration* (claim_ids) · Dialogue*
              │                            └─ uss_ref → SceneSpec (USS)
              ├─* ReferenceSource ◀─* FactualClaim (source_ids, value, unit, verified)
              ├─* Asset (kind, uri, sha256, AssetLicense, provider, version, approval)
              └─* AudioTrack (role, spatial)

Esecuzione: RenderJob · Export · QualityReport(QualityIssue*) · CostRecord
```

| Entità | Note |
|---|---|
| Project, Production, ProductionType, Episode, Sequence, Scene, Shot | gerarchia editoriale universale |
| Character, Environment, Prop | portano `continuity_id`: identità stabile tra scene/shot |
| Camera, CameraPath, Lighting, Animation | intenzione registica; compilate in USS |
| Dialogue, Narration, AudioTrack | voce con identità stabile, claim citati |
| Asset, AssetLicense | SPDX, attribuzione, uso commerciale, fonte |
| ReferenceSource, FactualClaim | tracciabilità; obbligatoria se `requires_factual_sources` |
| DomainPlugin | plugin richiesti dalla produzione (errore esplicito se disabilitati) |
| StyleProfile, ContinuityProfile | stile persistente e regole di continuità |
| RenderJob, Export, QualityReport, CostRecord | record operativi, persistiti nello store |

Lo store SQLite (`core/store.py`) persiste: `runs`, `stages` + `stage_cache` (checkpoint),
`jobs` (coda worker), `artifacts` (hash), `costs` (prenotazioni/commit/negazioni per mese).
