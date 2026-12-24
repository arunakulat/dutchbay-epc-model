- A construction-only scenario can now state its kind with `scenario_kind: epc_only` and
  carry registers and profiles beside its `epc` block (#2698). Before this, any extra block,
  such as `governance_profile`, sent it to the operating pipeline, which refused it for
  missing operating inputs. The result lists the blocks it did not evaluate. A scenario that
  states this kind and also declares an operating block is refused with the reason. No
  committed scenario's figures change.
