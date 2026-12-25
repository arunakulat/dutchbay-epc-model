- **Monte Carlo no longer assumes a band (ARCH-01, #2697).** A `monte_carlo.parameters` entry
  with no `low` or `high` was sampled between 0 and 1. It is now refused with the name of the
  field to declare. Every committed scenario declares both, so results do not change.
