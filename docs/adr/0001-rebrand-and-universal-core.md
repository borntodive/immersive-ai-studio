# ADR-0001: Da Planetarium AI Studio a Immersive AI Studio

Stato: accettato · 2026-12-07

## Contesto
Il progetto nasceva come piattaforma per documentari astronomici. L'override architetturale
chiede una piattaforma universale; l'astronomia diventa il primo dominio e benchmark.
Nessun repository o codice precedente esisteva da migrare (verificato sull'account GitHub e sul
dispositivo).

## Decisione
* Nuovo repository indipendente `immersive-ai-studio`.
* `Production` sostituisce `Documentary` come entità centrale; il genere è un dato
  (`ProductionType`).
* Il Core è agnostico al dominio; la logica di dominio vive solo in plugin.
* Il primo caso (Saturn) resta il PoC scientifico; un secondo caso non scientifico
  (Enchanted Forest) verifica la generalizzazione.

## Conseguenze
Test automatici impediscono la regressione (import e letterali di dominio vietati nel Core).
