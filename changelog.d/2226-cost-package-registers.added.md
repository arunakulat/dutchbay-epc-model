- Any scenario can now be repriced with supplied cost package registers (#2226, #2698 item
  13). The questionnaire offers a blank register for each of the 14 questions. With
  `cost_packages.use_registers=true`, each register takes the place of the scenario cost
  lines it names, and `result["cost_packages"]` shows which of the 15 packages are real and
  the main results before and after. Off by default. The run's own results do not change.
