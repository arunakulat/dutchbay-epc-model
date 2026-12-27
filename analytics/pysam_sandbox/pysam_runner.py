"""
Minimal PySAM wrapper for annual generation profile extraction.

Design constraints

- This is a READER, not a calculator.
- Produces List[float] of annual kWh only.
- No financial modeling (IRR, NPV, LCOE, tax, etc.).
- Generation profile: 20-year AEP with simple degradation.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import TYPE_CHECKING, Any, List, Optional

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION

if TYPE_CHECKING:
    import PySAM.Windpower as wp


def _require_pysam_windpower() -> Any:
    """Import PySAM.Windpower lazily or raise actionable ImportError at call time."""
    try:
        import PySAM.Windpower as wp
    except ImportError as exc:
        raise ImportError(
            "PySAM not installed. Install with: pip install NREL-PySAM==5.1.0"
        ) from exc
    return wp


def _require_finite_real(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite real number; got {value!r}")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{name} must be finite; got {value!r}")
    return out


class PySAMRunner:
    """
    Single-purpose PySAM wrapper for generation profile extraction.

    This class encapsulates PySAM's Windpower module to extract
    annual energy production (AEP) profiles for project finance modeling.
    """

    bankable: bool = False
    lender_reliance_granted: bool = False
    screening_only: bool = True
    hold_union: tuple[str, ...] = HOLD_UNION
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE

    def __init__(self, resource_file: str, capacity_mw: float) -> None:
        """
        Initialize PySAM runner.

        Args:
            resource_file: Path to PySAM-compatible SRW wind resource file.
            capacity_mw: Total installed capacity in MW (not kW).

        Raises:
            FileNotFoundError: If resource_file does not exist.
            ValueError: If capacity_mw is non-finite, boolean, or <= 0.
        """
        cap_mw = _require_finite_real(capacity_mw, "capacity_mw")
        if cap_mw <= 0.0:
            raise ValueError(f"capacity_mw must be > 0, got {capacity_mw!r}")

        path = Path(resource_file)
        if not path.is_file():
            raise FileNotFoundError(f"PySAM resource file not found: {resource_file}")

        self.resource_file = str(path)
        self.capacity_mw = cap_mw
        self._model: Optional[wp.Windpower] = None
        self.bankable = False
        self.lender_reliance_granted = False
        self.screening_only = True
        self.hold_union = HOLD_UNION
        self.non_reliance_notice = F5_NON_RELIANCE_NOTICE

    def get_annual_profile(
        self,
        degradation_rate: float,
        project_life_years: int,
    ) -> List[float]:
        """
        Generate annual generation profile with degradation.

        AEP[year] = base_aep * (1 - degradation_rate)^(year - 1)

        Args:
            degradation_rate: Annual degradation as decimal
                (0.006 = 0.6% per year).
            project_life_years: Number of years to generate.

        Returns:
            List of annual generation values (kWh) for each year.

        Raises:
            RuntimeError: If PySAM execution fails.
        """
        if (
            isinstance(project_life_years, bool)
            or not isinstance(project_life_years, int)
            or project_life_years <= 0
        ):
            raise ValueError(
                f"project_life_years must be a positive integer, got {project_life_years!r}"
            )

        deg_rate = _require_finite_real(degradation_rate, "degradation_rate")
        if not 0.0 <= deg_rate < 1.0:
            raise ValueError(
                f"degradation_rate must be in [0, 1), got {degradation_rate!r}"
            )

        if self._model is None:
            self._execute_pysam()

        assert self._model is not None  # for mypy
        base_aep = _require_finite_real(
            self._model.Outputs.annual_energy, "PySAM annual_energy"
        )

        return [
            base_aep * ((1.0 - deg_rate) ** (year - 1))
            for year in range(1, project_life_years + 1)
        ]

    def _execute_pysam(self) -> None:
        """
        Run PySAM Windpower simulation once and cache result.

        Raises:
            ImportError: If PySAM is not installed.
            RuntimeError: If PySAM execution fails.
            FileNotFoundError: If the resource file cannot be used by PySAM.
        """
        wp_mod = _require_pysam_windpower()
        try:
            wind = wp_mod.default("WindPowerNone")

            # Resource file
            wind.Resource.wind_resource_filename = self.resource_file

            # Capacity (convert MW → kW for PySAM)
            wind.Turbine.system_capacity = self.capacity_mw * 1000.0

            # Execute PySAM
            wind.execute()
            self._model = wind
        except FileNotFoundError:
            # Re-raise file errors explicitly
            raise
        except Exception as exc:  # pragma: no cover - defensive
            raise RuntimeError(
                f"PySAM execution failed for {self.resource_file}: {exc}"
            ) from exc
