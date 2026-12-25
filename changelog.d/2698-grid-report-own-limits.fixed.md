- **The grid report tests each project against its own ride-through limits** (#2698): the
  screen read Envision's equipment data from a test file for every project, and printed the
  evidence of two battery tenders in every report. The limits now come from the scenario
  (`grid.ride_through`, then `grid.gridcode`), and what it leaves out comes from a labelled
  generic placeholder in `config/grid/ride_through_placeholder.yaml`. Tender evidence is
  printed only for a scenario that names that tender in `grid.tender_reference`. For a
  project that declares no equipment data, the dip limit moves from 0.89 to 0.90 pu and the
  swell gain from 1.9 to 0. Advisory report only; no financial figure changes.
