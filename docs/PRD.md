# PRD – Immersive AI Studio

Versione 0.2 (architectural override di "Planetarium AI Studio"). Data: 2026-12-07.

## 1. Visione

Una piattaforma universale, modulare ed estensibile per la produzione audiovisiva immersiva
mediante intelligenza artificiale. Non è un planetario digitale né uno strumento solo per
documentari scientifici: l'astronomia è il **primo dominio** e il **primo benchmark**.

Generi supportati progressivamente: documentari, film, cortometraggi, animazione, contenuti
educativi, ricostruzioni storiche, turismo virtuale, simulazioni, esperienze narrative, mondi
virtuali interattivi.

## 2. Principi

1. **Core agnostico al dominio.** Nessuna logica di astronomia (o altro dominio) nel Core.
2. **Plugin di dominio** forniscono fonti, regole, asset, generatori, template, validatori,
   regole narrative e preset. P0: solo `generic` e `astronomy`.
3. **Provider intercambiabili** per ogni capability AI, dietro contratti stabili.
4. **Scene separate dai motori**: Universal Scene Specification (USS) come rappresentazione
   intermedia, renderer come adattatori.
5. **Delivery indipendenti**: 2D, stereo, VR180, VR360, fulldome, spatial video, interattivo.
   Meta Quest è il primo dispositivo, non un vincolo.
6. **Continuità audiovisiva by design**, non clip AI indipendenti concatenate.
7. **Hybrid** (generativo + procedurale + asset-based) è la modalità strategica.

## 3. Modalità di produzione

| Modalità | Descrizione | P0 |
|---|---|---|
| Generative | prevalentemente modelli AI generativi | contratti provider, nessun provider a pagamento |
| Procedural | geometrie, simulazioni, animazioni procedurali | ✅ (entrambi i casi di collaudo) |
| Asset-based | asset 3D, librerie, risorse esistenti | `AssetRef` glTF/USD nella USS, licenze tracciate |
| Hybrid | combinazione | ✅ valore di default di `Production.mode` |

## 4. Vincoli (invariati dal prompt precedente)

Cloud-first ma local-capable · provider intercambiabili · budget massimo **100 EUR/mese** ·
GPU on-demand · nessun acquisto non autorizzato · repository indipendente
(`immersive-ai-studio`) · modular monolith con worker separati · pipeline persistente ·
controllo costi · tracciabilità delle fonti · sicurezza · test automatici · riproducibilità.

## 5. Casi di collaudo

1. **Saturn – The Lord of the Rings** (documentario scientifico, plugin Astronomy). Primo proof of
   concept; non determina l'architettura del Core.
2. **Enchanted Forest** (cortometraggio fantastico, solo plugin Generic): ambiente, personaggio
   animato (Lumo), lucciole, narrazione e una battuta di dialogo spazializzata. Dimostra che
   contenuti non scientifici passano senza modifiche al Core.

P0 usa scene semplici e asset procedurali/gratuiti; nessun render definitivo ad alta risoluzione.

## 6. Requisiti funzionali P0

* Brief YAML → `Production` → screenplay (provider LLM) → shot → USS per scena.
* Validazione: JSON Schema USS, continuità (identità, illuminazione, tempo), fonti dei claim,
  camera fuori dalla geometria, validatori dei plugin usati.
* Gate QA: con errori il render non parte (niente spesa su scene invalide).
* Asset: voci (identità stabile per voce), musica, mix stereo + ambisonics FOA.
* Render tramite coda persistente consumata da worker (inline o processi separati).
* Delivery: flat 2D, stereo 3D, VR180, VR360 ODS, fulldome, spatial (master SBS), pacchetto
  interattivo (glTF + USD + manifest device-neutral).
* Report QA e manifest di riproducibilità per ogni run.
* Controllo costi con prenotazione, commit, rilascio, cap mensile e budget per produzione.

## 7. Fuori scope P0

Provider commerciali, render finali, Unreal, Gaussian splatting, lip sync, MV-HEVC,
metadati sferici iniettati, UI web, multi-utente, plugin diversi da Generic/Astronomy.
Vedi [ROADMAP](ROADMAP.md).

## 8. Criteri di accettazione

Vedi [ACCEPTANCE.md](ACCEPTANCE.md) (ogni criterio è collegato al test che lo verifica).
