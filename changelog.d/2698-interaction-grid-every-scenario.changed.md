- **Every scenario gets the two-driver sensitivity grid** (#2698): only the five scenarios
  with their own `interaction_grid` block had it. Any other now uses the general ranges in
  `config/interaction_grid_defaults.yaml` around its own figures, with the first two drivers
  that move its result. The report says that the ranges are general. A scenario that states
  fewer than two of the drivers is listed as not run, with the reason. No headline figure
  changes.
