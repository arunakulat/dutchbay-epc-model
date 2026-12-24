- **The web form serves every scenario** (#2698): it offered three DutchBay cases and opened
  with one project's figures typed into the page, whichever case was picked. It now asks for a
  scenario first, offers all 32 that run, and fills in that scenario's own figures. Submitting
  it unchanged gives the scenario's own result. Requests to the API and the job queue must now
  name their `scenario_variant`: before, one that named none took DutchBay's lender case. Web
  Monte Carlo and Morris runs accept every scenario that declares its ranges.
