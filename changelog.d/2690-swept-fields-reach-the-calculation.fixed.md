- **A swept field now changes the calculation or is refused with the reason (#2690).** The
  interaction grid overrode `project.capacity_factor` alone. In the five scenarios that declare a
  grid, the headline battery step then put back the wind block's value, so the grid showed no
  effect for the capacity factor. The grid now moves the technologies' own capacity factors with
  it, as the tornado, the Monte Carlo and the global sensitivity analysis already did. For the
  Blue Whale wind scenario, 0.44 gives a project IRR of 12.58% against the base 14.36%. An
  override of the project value alone is refused, and so is a scenario with a headline battery
  whose two capacity factors differ. A sweep that moves no figure at all, or that covers one
  value only (a percentage range around zero), is reported as not computed instead of as zero
  effect. The web analysis job for the Morris method now moves the technologies too. Headline
  results do not change.
