# Render cinematografici su GPU on-demand (RunPod)

## Profili di qualità

| Profilo | Backend | Risoluzione (flat) | Campioni | Note |
|---|---|---|---|---|
| `preview` | ray-caster CPU | 480×270 | AA 2×2 | gratis, locale, secondi |
| `draft` | Blender Cycles | 960×540 | 32 + denoise | locale (se Blender c'è) o RunPod |
| `cinematic` | Blender Cycles | 1920×1080 (VR360 2560×1280 per occhio, dome 2048²) | 512 adattivi + denoise + motion blur | **richiede `approval: approved` nel brief** |

```bash
ias run productions/saturn.yaml --quality draft                        # Blender locale (IAS_BLENDER o bpy)
ias run productions/saturn.yaml --quality draft --gpu runpod --allow-paid
```

## Garanzie di spesa (in codice)

1. Senza `--allow-paid` il backend RunPod è negato **prima** di qualsiasi chiamata HTTP.
2. La stima (secondi GPU × prezzo × 1,2) viene prenotata sul `CostGuard`: se supera il budget della
   produzione o il cap mensile (100 EUR) il render non parte.
3. Il costo reale (executionTime + delayTime riportati da RunPod, stima prudente) viene registrato;
   i job già completati non vengono rilanciati né ripagati alla ripresa.
4. Il render `cinematic` richiede una produzione approvata.

Consigliato anche lato RunPod: spend limit dell'account basso e `max workers = 1`.

## Setup automatizzato (GitHub Actions + API RunPod)

Andrea fa solo due cose, fuori dalla chat e fuori dal repo:

1. Su RunPod: Settings → API Keys → chiave **Read/Write**; credito iniziale e spend limit basso (es. 20 USD).
2. Su GitHub: Settings → Secrets and variables → Actions → secret `RUNPOD_API_KEY`.
   Se l'immagine GHCR resta privata serve anche `GHCR_PULL_TOKEN` (PAT classic con solo `read:packages`);
   in alternativa si rende pubblico il package `ias-gpu-worker` (non contiene segreti).

Il resto lo fanno i workflow (avviati a mano, `workflow_dispatch`):

| Workflow | Cosa fa | Costo |
|---|---|---|
| `gpu-worker` | builda `docker/gpu-worker`, push su GHCR, crea/aggiorna via API registry auth, template e endpoint serverless (`ias runpod deploy`: min 0 / max 1 worker, idle 5 s, FlashBoot, pool `ADA_24`) | gratis: l'endpoint scala a zero |
| `gpu-render` | stima a secco (`ias run --estimate`), poi render Cycles sull'endpoint con `--allow-paid`; richiede `confirm = SPEND`; pubblica mp4, manifest e report sul branch `renders` e il contact sheet nel log | a pagamento, entro i tetti |

Garanzie aggiuntive in CI: la spesa reale del mese viene letta dalla billing API di RunPod
(`ias runpod spend`, USD contati 1:1 come EUR) e sommata al ledger prima di autorizzare; il prezzo
per secondo usato nella stima è quello della GPU **più cara** del pool (`ias runpod price`).

Comandi utili (con `RUNPOD_API_KEY` nell'ambiente):

```bash
ias runpod price --pool ADA_24      # USD/s serverless
ias runpod spend                    # spesa serverless del mese
ias runpod endpoint                 # ID dell'endpoint ias-gpu-worker
ias run productions/saturn.yaml --quality draft --gpu runpod --deliveries flat_2d --estimate
```

### Setup manuale (alternativa, da un computer locale)

```bash
export RUNPOD_API_KEY=...            # mai nel repo
export IAS_RUNPOD_ENDPOINT=$(ias runpod endpoint)
export IAS_RUNPOD_EUR_PER_S=$(ias runpod price | python -c "import json,sys;print(json.load(sys.stdin)['usd_per_s'])")
ias run productions/enchanted_forest.yaml --quality draft --gpu runpod --allow-paid --deliveries flat_2d --fps 12
```

## Limiti attuali

* I frame tornano in base64 nella risposta del job (chunk da 6 frame); per 4K/8K serve l'upload
  su storage S3-compatibile (roadmap).
* La calibrazione dei secondi per frame (`s_per_mpix_100spp`) va aggiornata dopo i primi run reali.
