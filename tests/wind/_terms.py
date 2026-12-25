"""Project terms for tests of the wind tools; the figures belong to no project."""

from wind_resource.project_terms import WindProjectTerms

LOSSES = {
    "availability_pct": 97.0,
    "curtailment_pct": 2.0,
    "electrical_loss_pct": 2.0,
    "wake_loss_pct": 5.0,
    "environmental_pct": 1.0,
}
TERMS = WindProjectTerms(
    losses=LOSSES, tariff_lkr_per_kwh=20.0, exchange_rate_lkr_usd=300.0, ppa_years=20
)
