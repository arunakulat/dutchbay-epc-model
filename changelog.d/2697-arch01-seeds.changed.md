- **Random seeds moved to YAML (#2697, ARCH-01).** Every sampling run now takes its seed from
  the scenario's `monte_carlo.seed`, or from `config/mc/seeds.yaml` when the scenario declares
  none or the run has no scenario. Before, the code filled in 123, 42 or 12345, and the solar
  report's Monte Carlo ignored the scenario's seed. A seed that is not a whole number is
  refused instead of being replaced without a word.
