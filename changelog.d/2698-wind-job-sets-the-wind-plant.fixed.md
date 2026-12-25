- **A wind job on the web now changes the wind plant's own figures, in every scenario that has
  one (#2698).** The job wrote its capacity and capacity factor to the project only. In the five
  scenarios with wind and a headline battery the calculation used the wind block instead, so the
  job gave the same result whatever the wind. In the three wind and solar hybrids every job
  failed. The job now writes the wind block and restates the project figures as the total of the
  generating plants. A scenario with no wind plant, or with several, is refused with the reason.
  No committed result changes.
