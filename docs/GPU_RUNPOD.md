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

## Setup (una volta, lo fa Andrea)

1. Account RunPod e credito (decisione di spesa: es. 10–20 USD per iniziare).
2. Serverless → New Endpoint → **GitHub repo** `borntodive/immersive-ai-studio`, branch `main`,
   Dockerfile `docker/gpu-worker/Dockerfile` (RunPod builda l'immagine: nessun registry da pagare).
3. GPU: classe 24 GB (es. RTX 4090 / L4 / A5000). Max workers 1, idle timeout 5 s, FlashBoot attivo.
4. Sul computer che lancia la pipeline:
   ```bash
   export RUNPOD_API_KEY=...            # Settings → API Keys (solo variabile d'ambiente, mai nel repo)
   export IAS_RUNPOD_ENDPOINT=...       # ID dell'endpoint
   export IAS_RUNPOD_EUR_PER_S=0.0005   # prezzo flex della GPU scelta, in EUR/s (verifica su runpod.io/pricing)
   ```
5. Prova a basso costo: `ias run productions/enchanted_forest.yaml --quality draft --gpu runpod --allow-paid --deliveries flat_2d --fps 12`.

## Limiti attuali

* I frame tornano in base64 nella risposta del job (chunk da 6 frame); per 4K/8K serve l'upload
  su storage S3-compatibile (roadmap).
* La calibrazione dei secondi per frame (`s_per_mpix_100spp`) va aggiornata dopo i primi run reali.
