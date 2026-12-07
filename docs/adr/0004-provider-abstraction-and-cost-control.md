# ADR-0004: Provider intercambiabili dietro un hub con autorizzazione dei costi

Stato: accettato · 2026-12-07

## Decisione
* Una `Capability` per tipo di generazione; ogni provider dichiara `paid`, `local`,
  `estimate_eur`, `available`.
* La pipeline chiama solo `ProviderHub.call`, che prenota il costo stimato su `CostGuard`
  prima dell'esecuzione, poi fa commit del costo reale o rilascia in caso di errore.
* Regole in codice: provider a pagamento negati se `allow_paid` è falso; cap mensile
  (default 100 EUR) e budget per produzione; ogni decisione (anche le negazioni) è un `CostRecord`.
* Anche il compute di render (GPU on-demand) passa dal `CostGuard`.
* P0 integra solo provider locali gratuiti; i provider commerciali sono una decisione P1.
