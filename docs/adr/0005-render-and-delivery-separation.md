# ADR-0005: Rendering separato dalla scena; delivery = proiezione × occhi × packing

Stato: accettato · 2026-12-07

## Decisione
* I backend di render consumano USS (contratto `RenderBackend`); P0 usa un ray-caster numpy
  deterministico per le anteprime; Blender e Unreal sono adattatori.
* Ogni formato di consegna è un `DeliveryProfile`: stessa scena, stessa pipeline, cambia solo
  proiezione (perspective, equirect, fisheye), occhi e packing. Questo rende coerenti per
  costruzione i formati e i due occhi; il 360 stereo usa omni-directional stereo.
* Le esperienze interattive hanno una pipeline runtime separata (glTF + USD + manifest con
  profili dispositivo) che condivide USS e asset. Meta Quest è il primo profilo, non un vincolo.
