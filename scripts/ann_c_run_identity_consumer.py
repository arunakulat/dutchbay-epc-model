"""Compare independently pinned native joint and lifecycle report identities.

These producers execute separately. Identical manifests and content cohorts are
necessary comparisons, not evidence of one common physical execution. This
consumer never promotes a pair to a common run or changes financial reliance.
"""

import json
import re
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any, Mapping

from analytics.run_identity import RUN_IDENTITY_FIELDS, run_identity
from analytics.run_manifest import config_sha256
from app.reports.ann_c_joint_emit import verify_joint_ann_report
from app.reports.ann_c_lifecycle_emit import verify_lifecycle_accounting


@dataclass(frozen=True)
class ReportExpectation:
    receipt_sha256: str
    binding_sha256: str
    cohort: str

    def __post_init__(self) -> None:
        for pin in (self.receipt_sha256, self.binding_sha256):
            if not isinstance(pin, str) or not re.fullmatch(r"[0-9a-f]{64}", pin):
                raise ValueError("invalid independently retained report digest")
        if not isinstance(self.cohort, str) or not re.fullmatch(
            r"dutchbay\.mc\.cohort-content\.v1:sha256:[0-9a-f]{64}", self.cohort
        ):
            raise ValueError("invalid independently retained cohort")


def _read_bound_json(
    root: Path, name: str, receipt: Mapping[str, Any]
) -> dict[str, Any]:
    raw = (root / name).read_bytes()
    if sha256(raw).hexdigest() != receipt["files"][name]:
        raise ValueError("report JSON changed after native verification")
    data = json.loads(raw)
    if (
        not isinstance(data, dict)
        or data.get("synthetic_only") is not True
        or data.get("finance_eligible") is not False
    ):
        raise ValueError("report not explicitly held synthetic")
    return data


def _trial_bindings(rows: list[dict[str, Any]]) -> tuple[str, ...]:
    pins = []
    for idx, row in enumerate(rows):
        pin = row["input_binding_sha256"]
        if (
            type(row["trial_index"]) is not int
            or row["trial_index"] != idx
            or not isinstance(pin, str)
            or not re.fullmatch(r"[0-9a-f]{64}", pin)
            or row.get("finance_eligible") is not False
            or config_sha256(row["input_binding"]) != pin
        ):
            raise ValueError("invalid native trial binding")
        pins.append(pin)
    return tuple(pins)


def compare_ann_c_report_identity(
    joint: Path,
    lifecycle: Path,
    *,
    expected_joint: ReportExpectation,
    expected_lifecycle: ReportExpectation,
) -> dict[str, Any]:
    """Verify both native bundles, then compare source and MC identities.

    The expectations must be retained independently from the artifacts. No
    invocation digest or common execution authority is supplied by these native
    schemas. Even an all-equal comparison is content equivalence only.
    """
    jr = verify_joint_ann_report(
        joint,
        trusted_receipt_sha256=expected_joint.receipt_sha256,
        expected_binding_sha256=expected_joint.binding_sha256,
        expected_cohort=expected_joint.cohort,
    )
    lr = verify_lifecycle_accounting(
        lifecycle,
        trusted_receipt_sha256=expected_lifecycle.receipt_sha256,
        expected_binding=expected_lifecycle.binding_sha256,
    )
    if (
        lr["cohort"] != expected_lifecycle.cohort
        or jr.get("synthetic_only") is not True
        or lr.get("synthetic_only") is not True
    ):
        raise ValueError("independent lifecycle cohort or synthetic scope mismatch")
    j = _read_bound_json(joint, "joint_ann.json", jr)
    life = _read_bound_json(lifecycle, "lifecycle_accounting.json", lr)
    jm = jr["run_manifest"]
    lm = lr["source_run_manifest"]
    if (
        not set(RUN_IDENTITY_FIELDS) <= jm.keys()
        or not set(RUN_IDENTITY_FIELDS) <= lm.keys()
    ):
        raise ValueError("missing explicit run identity field")
    ji = run_identity(jm, "joint")
    li = run_identity(lm, "lifecycle")
    differences = [key for key in RUN_IDENTITY_FIELDS if ji[key] != li[key]]
    jp = _trial_bindings(j["mc"]["trial_receipts"])
    lp = _trial_bindings(life["mc"]["population"])
    checks = {
        "run_identity_fields_match": not differences,
        "full_manifest_match": jm == lm,
        "baseline_source_binding_match": jr["input_binding_sha256"]
        == lr["source_binding_sha256"],
        "cohort_content_match": jr["canonical_cohort_content_id"] == lr["cohort"],
        "trial_count_match": jr["n_trials"] == lr["trials"],
        "mc_seed_match": j["mc"]["seed"] == life["mc"]["seed"],
        "ordered_trial_bindings_match": jp == lp,
    }
    return {
        "schema": "dutchbay.ann_c.report_identity_comparison.v1",
        "joint_receipt_sha256": expected_joint.receipt_sha256,
        "lifecycle_receipt_sha256": expected_lifecycle.receipt_sha256,
        "checks": checks,
        "different_run_identity_fields": differences,
        "joint_trials": len(jp),
        "lifecycle_trials": len(lp),
        "matching_baseline_and_ordered_population_bindings": all(
            v
            for k, v in checks.items()
            if k not in ("run_identity_fields_match", "full_manifest_match")
        ),
        "invocation_config_identity": "NOT_ESTABLISHED",
        "common_execution_authority": "NOT_ESTABLISHED",
        "same_financial_run": False,
        "finance_eligible": False,
    }


_SHARED_SCHEMA = "dutchbay.ann_c.shared_run.v1"
_SHARED_RECEIPT = "shared_run.receipt.json"


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate JSON key in shared-run receipt")
        out[key] = value
    return out


def verify_shared_ann_c_run(
    root: Path, *, trusted_receipt_sha256: str
) -> dict[str, Any]:
    """Verify an opt-in shared-run bundle from ``emit_shared_ann_c_run``.

    The invocation receipt digest must be retained independently. Both native
    bundles are verified against the pins it carries, then every identity check,
    including the full run manifest, must match. Only then is common execution
    recorded, and only as ``SHARED_INVOCATION_RECEIPT``. Financial reliance,
    F-5 and #1110 are unchanged: ``finance_eligible`` stays False.
    """
    if not isinstance(trusted_receipt_sha256, str) or not re.fullmatch(
        r"[0-9a-f]{64}", trusted_receipt_sha256
    ):
        raise ValueError("invalid independently retained shared-run digest")
    if not root.is_dir() or root.is_symlink():
        raise ValueError("invalid shared-run root")
    raw = (root / _SHARED_RECEIPT).read_bytes()
    if sha256(raw).hexdigest() != trusted_receipt_sha256:
        raise ValueError("shared-run receipt digest mismatch")
    r = json.loads(raw, object_pairs_hook=_unique_pairs)
    if (
        not isinstance(r, dict)
        or r.get("schema") != _SHARED_SCHEMA
        or r.get("synthetic_only") is not True
        or r.get("finance_eligible") is not False
    ):
        raise ValueError("shared-run receipt not held synthetic")
    joint, life = r["joint"], r["lifecycle"]
    if {p.name for p in root.iterdir()} != {
        _SHARED_RECEIPT,
        joint["directory"],
        life["directory"],
    } or not all(
        isinstance(d, str) and re.fullmatch(r"[a-z_]+", d)
        for d in (joint["directory"], life["directory"])
    ):
        raise ValueError("shared-run directory census mismatch")
    result = compare_ann_c_report_identity(
        root / joint["directory"],
        root / life["directory"],
        expected_joint=ReportExpectation(
            joint["receipt_sha256"], joint["input_binding_sha256"], joint["cohort"]
        ),
        expected_lifecycle=ReportExpectation(
            life["receipt_sha256"], life["source_binding_sha256"], life["cohort"]
        ),
    )
    failed = sorted(k for k, v in result["checks"].items() if v is not True)
    if failed:
        raise ValueError(f"shared run identity mismatch: {', '.join(failed)}")
    if result["joint_trials"] != r["n_trials"]:
        raise ValueError("shared run trial count mismatch")
    j = _read_bound_json(
        root / joint["directory"],
        "joint_ann.json",
        verify_joint_ann_report(
            root / joint["directory"],
            trusted_receipt_sha256=joint["receipt_sha256"],
            expected_binding_sha256=joint["input_binding_sha256"],
            expected_cohort=joint["cohort"],
        ),
    )
    if j["mc"]["seed"] != r["seed"] or (
        j["baseline"]["plant_run_manifest"]["generated_at"] != r["generated_at"]
    ):
        raise ValueError("shared run seed or manifest stamp mismatch")
    return {
        **result,
        "schema": "dutchbay.ann_c.shared_run_verification.v1",
        "shared_run_receipt_sha256": trusted_receipt_sha256,
        "invocation_config_identity": "SHARED_INVOCATION_RECEIPT",
        "common_execution_authority": "SHARED_INVOCATION_RECEIPT",
        "same_financial_run": True,
        "finance_eligible": False,
    }
