# ADR-0002: Plugin di dominio via entry point e contratto Protocol

Stato: accettato · 2026-12-07

## Decisione
* Contratto `core.plugins.Plugin` (sources, claims, templates, generators, validators,
  narrative_rules, presets) con `BasePlugin` a default vuoti.
* Scoperta tramite entry point `immersive_studio.plugins`; abilitazione esplicita
  (`enabled_plugins`); un plugin che fallisce il caricamento genera un warning, non un crash.
* Riferimenti qualificati `plugin.template` nei brief; una produzione dichiara i plugin richiesti
  e riceve un `PluginError` esplicito se mancano.
* I plugin producono solo primitive e pattern generici USS; dati specifici in
  `SceneSpec.extensions[<plugin>]`.
* Solo `generic` e `astronomy` sono implementati; gli altri domini restano in roadmap.

## Alternative scartate
Plugin come sottoclassi del Core (accoppiamento), tipi di nodo specifici per dominio nella USS
(renderer dovrebbero conoscere i domini).
