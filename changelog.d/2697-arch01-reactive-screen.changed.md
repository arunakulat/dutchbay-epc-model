- **Reactive screen: assumed impedances moved to YAML (#2697, ARCH-01).** The series
  impedances used when a scenario declares none now come from
  `config/grid/reactive_screen_defaults.yaml`, each labelled as an assumption. A scenario's
  own `grid.poc_transformer` and `grid.collector_equivalent` still win, key by key. The
  values are unchanged, and so are all results.
