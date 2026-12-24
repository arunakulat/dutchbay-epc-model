- **Random seeds moved to YAML (#2697, ARCH-01).** The Monte Carlo runs, the scenario
  evaluation, the command line and the Pareto search now take their seed from the scenario's
  `monte_carlo.seed`, or from `config/mc/seeds.yaml` when it declares none. The global
  sensitivity, wind energy and CAPEX runs always take the shared value unless their caller
  gives another. Before, the code filled in 123, 42 or 12345, and the solar
  report's Monte Carlo ignored the scenario's seed. A seed that is not a whole number is
  refused instead of being replaced without a word.
