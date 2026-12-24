- The loan's upfront fee can now be paid in cash at financial close (#1629). Set
  `Financing_Terms.fees.upfront_paid_from` to `equity` or `capex_line`, or answer the question
  in the run questionnaire. It is off by default, and no committed result changes. A fee that
  the capital cost already holds is refused, so it is never counted twice.
