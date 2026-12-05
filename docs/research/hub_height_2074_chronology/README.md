# HH02b: chronological MCP and height/density diagnostics (#2074)

Research-only adapter. Fit the existing MCP kernel against exact UTC concurrent
hours rather than aligning on array length. Validate continuous hourly records,
common reference height, nonnegative finite speeds and exact correction
chronology. Predict at each explicit height using supplied hourly shear
exponents; density normalization is separate and for power-curve lookup only,
not a substitute for physical wake-flow velocity. Apply the existing
uncertainty kernel only to independently supplied annual net energy, with all
category sigmas and horizon/policy explicitly supplied. No automatic defaults.

Synthetic tests plant a known transfer and analytical shear/density response.
The adapter does not derive directional shear, density or mast QC from raw
measurements. It does not calculate chronological wake, AEP or dispatch,
authenticate source evidence, or establish bankability. Output is noncanonical;
the existing wind measurement admission guard refuses it. No actual project
inputs, canonical scenario changes or production wiring. Source admission,
chronological wake and integration remain outstanding. No HOLD changes.

Explicit test invocation:
`python -m pytest -q -p no:cacheprovider docs/research/hub_height_2074_chronology/test_chronology_method.py`.
