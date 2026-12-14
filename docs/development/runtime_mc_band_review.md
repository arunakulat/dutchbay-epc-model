# Held runtime Monte Carlo band review

Run `python -m scripts.runtime_mc_band_review --summary /private/summary.json --summary-sha256 "$SUMMARY_PIN" --resolved-config-sha256 "$CONFIG_PIN"` from the repository root with independent retained pins.

This opt-in consumer checks the pinned successful native summary and resolved configuration hash; reuses the canonical MC parameter extractor and dotted resolver, with stricter explicit finite numeric bound requirements. Duplicate names, ambiguous definitions and implicit bounds refuse. Distinguishes base outside authored band, within authored band, unresolved driver, nonnumeric base and calibrated FX transform. The latter uses the engine's unit domain and is not a spot-price interval: no implied FX population binding or recalibration. The configured trial count is an observation, not proof of actual execution.

This is not full engine initialization, correlation, distribution-shape, CAPEX coupling, economic coherence, or actual sample validation. Even a base inside a band does not guarantee median output reconciliation. No execution, range changes, effective admission, owner confirmation, or release. Output is private if input values are private. Historical diagnostic source values are not committed.
