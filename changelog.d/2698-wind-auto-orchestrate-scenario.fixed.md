- `wind_auto_orchestrate=true` now gives the wind assessment the scenario file, so it runs for
  any project whose scenario states its site, turbine, losses and tariff (#2698). It used to
  pass the project's postal address, which the assessment cannot run on. A refusal now shows
  the assessment's own reason.
