- The shared pipeline, the override gateways, the web run and the batch comparison now
  recognise a construction-only scenario (#2698). They say the operating model does not
  apply, instead of listing missing inputs, and the batch comparison lists such a scenario
  under `not_applicable`, not as a failure. The margin result and the report's margin section
  carry the scenario's own review status, for example "Illustrative", and say when costs were
  spread evenly for want of a cost schedule. An `epc` block without a `payment_schedule` is
  now refused: payment terms set the cash the contractor must fund, and they used to be
  spread evenly without notice. An unknown `scenario_kind` is refused on any scenario, and so
  is an operating scenario that states `epc_only`, which the web run used to accept. No
  committed scenario's figures change.
