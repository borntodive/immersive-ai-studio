# ADR-0003: Universal Scene Specification sopra OpenUSD/glTF, validata con JSON Schema

Stato: accettato · 2026-12-07

## Contesto
Serve una rappresentazione di scena indipendente dai motori (Blender, Unreal, runtime XR) e dai
formati di consegna, che porti anche informazioni di produzione: identità di continuità,
provenienza delle fonti, cue audio, shot, estensioni di dominio.

## Opzioni
1. **OpenUSD come formato nativo**: standard di settore per layout/animazione, ottimo per
   Blender/Unreal/Omniverse. Contro: dipendenza binaria pesante (`usd-core`), schema custom
   necessario comunque per i concetti di produzione, validazione meno immediata per strumenti web.
2. **glTF 2.0 come formato nativo**: perfetto per runtime e web. Contro: niente concetto di shot,
   audio, provenienza; animazione camera e scene multiple limitate.
3. **JSON proprietario completo**: reinventerebbe geometria e materiali.
4. **USS leggera (JSON + JSON Schema) che descrive l'intenzione di produzione e delega
   geometria/asset a glTF/USD, con exporter verso entrambi** ← scelta.

## Decisione
Opzione 4. USS 0.1.0 è versionata semver, pubblicata come JSON Schema, con geometria limitata a
primitive analitiche (mappate 1:1 su UsdGeom) e `AssetRef` verso glTF/USD/splat. Exporter
`to_usda` e `to_gltf` inclusi. Unità e assi allineati a USD/glTF (Y-up, metersPerUnit).

## Conseguenze
Nessun formato geometrico inventato; i backend possono consumare USS o i file standard esportati.
Se in futuro serve composizione per layer avanzata, OpenUSD diventerà formato di lavoro per gli
asset senza cambiare il contratto USS.
