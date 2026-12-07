# Criteri di accettazione P0

Ogni criterio è verificato da test automatici (`pytest -q`, eseguiti anche in CI).

| # | Criterio | Verifica |
|---|---|---|
| 1 | Nessuna dipendenza obbligatoria del Core dal plugin Astronomy | `test_plugin_independence.py::test_core_never_imports_plugins`, `::test_core_code_has_no_domain_literals` |
| 2 | Esecuzione della pipeline con plugin Generic | `test_productions.py::test_both_productions_pass` (Enchanted Forest) |
| 3 | Esecuzione della pipeline con plugin Astronomy | `test_productions.py::test_both_productions_pass` (Saturn) |
| 4 | Stesso modello dati per entrambe le produzioni | `test_productions.py::test_same_data_model_and_uss_version` |
| 5 | Stessa infrastruttura di rendering | `test_productions.py::test_same_pipeline_render_and_cost_infrastructure` (backend `preview_raycast` per entrambe) |
| 6 | Stesso sistema di controllo costi | idem: stesso `CostGuard`, cap 100 EUR, paid off |
| 7 | Nessuna duplicazione della pipeline | la fixture `shared_runs` esegue entrambe le produzioni con **la stessa istanza** di `Pipeline` |
| 8 | Test di indipendenza dei plugin | `test_plugin_independence.py` (AST, Core senza plugin, registry vuoto) |
| 9 | Disabilitare Astronomy senza compromettere il Core | `::test_disable_astronomy_generic_production_still_runs`, `::test_astronomy_package_absent_from_interpreter` (pacchetto bloccato a livello di import) |
| 10 | Contenuti non scientifici senza modificare il Core | Enchanted Forest usa solo template/generatori/validatori del plugin Generic |
| 11 | Controllo costi: niente provider a pagamento non autorizzati | `test_costs.py::test_paid_provider_denied_by_default`, `::test_cloud_gpu_render_requires_authorisation` |
| 12 | Cap mensile 100 EUR e budget per produzione | `test_costs.py::test_monthly_cap_enforced_even_when_paid_allowed`, `::test_production_budget_enforced` |
| 13 | Tracciabilità delle fonti | `test_domain_validation.py::test_unsourced_figure_blocks_documentary`, `::test_unknown_claim_is_rejected`, `test_productions.py::test_sources_are_traceable_in_documentary` |
| 14 | Fedeltà scientifica (dominio) | `test_domain_validation.py::test_astronomy_reference_fidelity_detects_wrong_radius`, `::test_undisclosed_scale_blocks_pipeline` |
| 15 | Continuità dei personaggi tra scene | `test_continuity_render.py::test_character_identity_violation_detected` |
| 16 | Coerenza delle voci | `test_continuity_render.py::test_voice_consistency_check` |
| 17 | Coerenza occhio destro/sinistro | `test_continuity_render.py::test_stereo_eyes_coherent_and_distinct` + QA automatico su ogni delivery stereo |
| 18 | Coerenza tra fotogrammi | QA `continuity.frame_pop` su ogni delivery mono (tagli di shot esclusi) |
| 19 | USS versionata e validabile | `test_uss.py` (schema pubblicato aggiornato, documenti invalidi rifiutati, path traversal bloccato) |
| 20 | Interoperabilità OpenUSD/glTF | `test_uss.py::test_interop_exports` |
| 21 | Pipeline persistente e riproducibile | `test_persistence_workers.py::test_rerun_resumes_from_checkpoints_and_is_reproducible` (tutte le fasi da cache, digest dei frame identici) |
| 22 | Worker separati | `test_persistence_workers.py::test_external_workers_consume_queue` |
| 23 | Delivery multipli dallo stesso USS | `test_productions.py::test_exports_exist_with_expected_duration` (2D, stereo, pacchetto interattivo) |
| 24 | Pipeline interattiva distinta dal video | `delivery/interactive.py`, manifest con profili dispositivo (Quest primo target, OpenXR, WebXR) |

## P1 (incrementi)

| # | Criterio | Verifica |
|---|---|---|
| P1-1 | I video VR180/VR360 sono riconosciuti come VR (Spherical Video V2: `st3d` + `sv3d`) da ffprobe e dai player compatibili (Meta Quest, YouTube, VLC) | `test_vr_delivery.py::test_inject_*`, `::test_pipeline_vr_exports_are_tagged` (moov all'inizio e alla fine, iniezione idempotente, file ancora decodificabile) |
| P1-2 | Anteprime con anti-aliasing deterministico | `test_vr_delivery.py::test_supersampling_antialiases_edges` |
| P1-3 | Profili `preview` / `draft` / `cinematic`; `cinematic` solo su produzione approvata | `test_gpu_backends.py::test_cinematic_requires_approval` |
| P1-4 | Render reale Blender Cycles dalla stessa USS (perspective, VR360 stereo ODS, fulldome) per entrambe le produzioni | `test_gpu_backends.py::test_real_blender_render` (job CI `blender`, frame caricati come artifact) |
| P1-5 | GPU on-demand RunPod: nessuna chiamata senza autorizzazione, stima prenotata, costo reale registrato, ripresa senza ripagare | `test_gpu_backends.py::test_paid_gpu_denied_without_authorisation_and_nothing_is_called`, `::test_gpu_pipeline_end_to_end_with_budget`, `::test_gpu_spend_respects_production_budget` |
| P1-6 | Robustezza RunPod: chunking, errori, timeout con cancel | `test_gpu_backends.py::test_runpod_*` |
