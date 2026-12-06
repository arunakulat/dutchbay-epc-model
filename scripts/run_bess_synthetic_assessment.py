"""Hydra JSON-first synthetic BESS settlement, finance, risk and output verification."""

from __future__ import annotations

import json
from pathlib import Path

import hydra
from omegaconf import DictConfig, OmegaConf

from analytics.bess_synthetic_assessment import AssessmentSpec, assess_synthetic_bess
from app.reports.bess_synthetic_annexure import write_synthetic_outputs


@hydra.main(
    version_base=None, config_path="../conf", config_name="bess_synthetic_assessment"
)
def main(config: DictConfig) -> None:
    """Execute the explicit artificial population; no operational settlement authority."""
    spec = AssessmentSpec.model_validate(OmegaConf.to_container(config, resolve=True))
    root = Path(__file__).resolve().parents[1]
    payload, pipeline = assess_synthetic_bess(spec, root)
    paths = write_synthetic_outputs(
        payload, pipeline, root / "outputs/bess_synthetic_2064" / spec.policy_id
    )
    print(
        json.dumps(
            {
                "evidence_kind": "SYNTHETIC_NOT_CONTRACTUAL",
                "trial_count": spec.trials,
                "outputs": paths,
            }
        )
    )


if __name__ == "__main__":
    main()
