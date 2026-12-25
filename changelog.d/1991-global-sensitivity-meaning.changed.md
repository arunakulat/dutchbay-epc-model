- A global sensitivity result (Morris, Sobol or PAWN) now states each metric's unit, how to
  read its indices, and which usual drivers of the scenario it held at base, with the reason
  (#1991, R09). A metric name that the model does not return is refused after one run instead
  of running the whole sample. The report names the screened metric and prints Morris effects
  in its own unit, so an NPV screening no longer shows percentages. No index changes.
