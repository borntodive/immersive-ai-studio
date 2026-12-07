# Roadmap per capability

Fasi: **P0** fondamenta (questo repo) · **P1** primo prodotto end-to-end di qualità preview-plus
· **P2** qualità di distribuzione e interattività · **P3** scala e nuovi domini.
Ogni voce a pagamento richiede autorizzazione esplicita e rientra nel cap di 100 EUR/mese.

## Core
| Capability | P0 | P1 | P2 | P3 |
|---|---|---|---|---|
| Modello dati / Production | ✅ | migrazioni versionate, Postgres | multi-utente, ruoli | multi-tenant |
| Pipeline persistente | ✅ SQLite, checkpoint | retry policy per fase, ripresa parziale per shot | scheduler distribuito | |
| Approvazioni | stato + gate `final` | workflow review per shot/asset | commenti, diff visivi | |
| Continuità | identità, luci, tempo, voci, stereo, frame | identità visiva su output generativo (embedding) | continuità spaziale tra scene | |
| QA | report + gate | metriche percettive (SSIM/LPIPS) | QA comfort VR (disparità max, motion sickness) | |
| UI | CLI | web UI review | editor storyboard | |

## Domain plugins
| Plugin | P0 | P1 | P2 | P3 |
|---|---|---|---|---|
| generic | ✅ | rig umanoidi, librerie CC0 | | |
| astronomy | ✅ Saturno | effemeridi (JPL Horizons/SPICE), altri pianeti, texture NASA | cielo stellato da cataloghi (Gaia/HYG) | |
| history, nature, fiction, animation, aviation, education, architecture | – | uno pilota (scelta da prodotto) | | gli altri |

## AI Generation Layer
| Capability | P0 | P1 | P2 |
|---|---|---|---|
| LLM | contratto + TemplateLLM, Ollama opzionale | provider API (Claude) per screenplay/storyboard | agent di revisione |
| TTS | contratto + placeholder/system | TTS neurale (locale o API) con voci stabili | voice design |
| Musica / SFX | procedurale | provider generativo | stems adattivi |
| Text/image-to-image, texture | contratto + texture procedurali | generazione texture coerente con StyleProfile | |
| Image/text-to-video | contratto, stub a pagamento disattivato | integrazione per inserti con vincoli di continuità | |
| Text/image-to-3D, character | contratto | asset 3D generati → glTF | rig automatico |
| Panorama, Gaussian splatting | contratto | sky/env panoramici | splat come `AssetRef` |
| Animation, motion, lip sync | contratto + generatori procedurali | motion generation | lip sync sui dialoghi |

## Rendering & Composition
| Capability | P0 | P1 | P2 |
|---|---|---|---|
| Preview ray-caster | ✅ tutte le proiezioni | ✅ AA (supersampling), ombre morbide | |
| Blender | generazione script bpy | ✅ backend Cycles reale (materiali procedurali, cielo, pano/stereo/ODS, motion blur, AgX) + ✅ GPU RunPod serverless | baking per runtime |
| Unreal | contratto | | Movie Render Queue via USD |
| Stereo | ✅ stereo + ODS | controllo convergenza | |
| Compositing, AI enhancement, upscaling, interpolazione | – | upscaling/interpolazione locali | enhancement AI |
| Audio spaziale | ✅ FOA AmbiX | HOA, binaurale | object-based |
| Encoding | ✅ H.264 | ✅ metadati sferici; H.265/10-bit | MV-HEVC |

## Delivery
| Formato | P0 | P1 | P2 |
|---|---|---|---|
| Video 2D | ✅ | 4K | |
| Cinema stereoscopico | ✅ SBS | DCP-ready master | |
| VR180 / VR360 | ✅ SBS / TB ODS | ✅ metadati Spherical Video V2 (st3d/sv3d) | 8K |
| Fulldome | ✅ domemaster | 4K dome, tilt configurabile | |
| Spatial Video | master SBS + metadati | | MV-HEVC |
| Interattivo | ✅ glTF + USD + manifest | runtime WebXR viewer | build Meta Quest (OpenXR), altri visori |

## Infrastruttura
| Capability | P0 | P1 | P2 |
|---|---|---|---|
| Local-capable | ✅ | | |
| Cloud | contratti (store, worker, compute) | ✅ RunPod serverless (scale-to-zero) con stima/commit costi; storage S3 per 4K+ | autoscaling |
| Costi | ✅ cap mensile, budget, paid off | dashboard costi, alert al 80 % | previsione |
| Sicurezza | credenziali da env, path safe, plugin allowlist | secret manager, firma plugin | sandbox plugin |
| CI | ✅ pytest + schema | test visivi golden | |
