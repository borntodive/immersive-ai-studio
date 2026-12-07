# ADR-0007: Continuità audiovisiva come proprietà strutturale

Stato: accettato · 2026-12-07

## Decisione
* Ogni personaggio/ambiente/prop ha un `continuity_id`; i nodi USS lo portano e la firma
  d'aspetto deve essere identica in tutte le scene.
* Le voci hanno identità stabile mappata nel brief; un controllo vieta provider diversi per la
  stessa voce.
* Illuminazione confrontata tra scene dello stesso ambiente con tolleranza.
* Continuità temporale: shot che coprono la scena, narrazione dentro la durata.
* Coerenza stereo e tra fotogrammi misurata sull'output renderizzato (tagli esclusi).
* I contenuti generativi futuri dovranno ricevere `identity` e `style` nella `ProviderRequest`:
  la piattaforma non concatena clip indipendenti.
