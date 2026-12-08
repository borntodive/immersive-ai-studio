# Universal Scene Specification (USS) 0.1.0

Rappresentazione intermedia, versionata e indipendente dal motore, tra il livello di produzione
e i livelli di rendering/delivery. Schema: `schemas/uss-0.1.0.schema.json` (JSON Schema 2020-12,
generato dal modello Pydantic in `core/uss.py`; la CI verifica che sia aggiornato).

## Contenuto di una scena

| Campo | Significato |
|---|---|
| `uss_version` | semver; major diverso = rifiutato |
| `units`, `meters_per_unit`, `up_axis` | m/km/au/cm, Y-up (come glTF e USD con upAxis Y) |
| `duration_s`, `fps` | timeline della scena |
| `sky` | color / gradient / starfield + ambient |
| `nodes[]` | id, kind, `continuity_id`, parent, geometry, material, transform, tags |
| `lights[]` | directional / point |
| `cameras[]`, `active_camera` | posizione, target, fov, `ipd` (in unità di scena) |
| `animations[]` | canali con keyframe (translation, rotation_deg, scale, camera.position/target) |
| `audio[]` | cue di narrazione/dialogo/musica con eventuale posizione spaziale |
| `provenance` | template usati, claim, fonti, seed |
| `extensions{}` | dati namespaced dei plugin (es. `astronomy`, `shots`, `stereo`) |

Geometrie: `sphere` (con schiacciamento polare), `annulus`, `plane`, `cylinder`, `empty`
(gruppo), `asset` (riferimento **glTF/GLB/USD/USDA/USDZ/splat/PLY**, path relativi, traversal vietato).
Materiali PBR semplificati + pattern procedurali generici (`latitude_bands`, `radial_bands`,
`checker`, `noise`).

## Perché non solo OpenUSD o solo glTF

Vedi [ADR-0003](adr/0003-universal-scene-specification.md). In breve: USS descrive l'*intenzione
di produzione* (identità di continuità, provenienza delle fonti, cue audio, estensioni di
dominio, shot) e delega geometria e scambio a standard esistenti. Gli exporter `to_usda` e
`to_gltf` producono file standard; un backend può importare direttamente quelli.

## Evoluzione

* 0.x: modifiche additive compatibili; campi nuovi opzionali.
* 1.0: congelamento dopo P1 (character rig, materiali texture-based, Gaussian splat, lip sync).

## Texture di riferimento (asset esterni con licenza)

`Material.texture` (`TextureMap`) collega un'immagine a un materiale:

* `equirect`: mappa longitudine/latitudine su una sfera (u = longitudine, v = latitudine);
* `radial`: striscia orizzontale mappata dal raggio `r0` (sinistra) a `r1` (destra) su un anello, alpha = opacità.

L'immagine non è mai nel documento: `asset_id` rimanda a un `ExternalAsset` dichiarato dal plugin
(URL https, **licenza e credito obbligatori**, sha256 opzionale). La pipeline scarica e mette in cache
l'asset, scrive nel USS lo `sha256` dell'immagine effettivamente usata, aggiunge `asset:<id>` alla
provenienza, e produce `CREDITS.txt` e la sezione crediti del quality report. Se l'asset non è
disponibile la texture viene tolta (fallback procedurale, warning `asset.unavailable`); una texture che
rimanda a un asset non dichiarato è un errore (`asset.undeclared`). Le stesse convenzioni di mapping sono
usate dal ray-caster di anteprima, da Blender e dal worker RunPod (che riceve le immagini nel job).
