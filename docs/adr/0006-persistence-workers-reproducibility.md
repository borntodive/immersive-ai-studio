# ADR-0006: Store persistente, worker separati, riproducibilità

Stato: accettato · 2026-12-07

## Decisione
* SQLite (WAL) in P0 per run, checkpoint di fase indirizzati per contenuto, coda di job,
  artifact e costi; interfaccia piccola per migrare a Postgres in cloud.
* Render come job in coda con ID deterministici, consumati da `Worker` inline o da processi
  `ias worker` separati; retry fino a 3 tentativi.
* Riproducibilità: seed nello StyleProfile, provider e renderer deterministici, manifest con
  hash di USS, frame, audio ed export; una seconda esecuzione identica è interamente da cache.
