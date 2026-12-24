- **FX drift tolerance moved out of the code (ARCH-01, #2697).** A scenario whose `fx.source`
  sets no `drift_tolerance_pct` now takes it from `config/fx/source_defaults.yaml`, where the 5%
  is labelled as an assumption. A missing or invalid value is refused. Results do not change.
