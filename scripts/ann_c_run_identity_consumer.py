"""Compare independently pinned native joint and lifecycle report identities.

These producers execute separately. Identical manifests and content cohorts are
necessary comparisons, not evidence of one common physical execution. This
consumer never promotes a pair to a common run or changes financial reliance.
"""

import json
import os
import re
import stat
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any, Mapping

from analytics.run_identity import HOLD_UNION, RUN_IDENTITY_FIELDS, run_identity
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
_RECONCILIATIONS_SCHEMA = "dutchbay.ann_c.shared_reconciliations.v1"
_RECONCILIATIONS_FILE = "reconciliations.receipt.json"
_KNOWN_RECONCILIATIONS = (
    "hub_height_binding",
    "import_risk_reconciliation",
    "producer_reconciliation",
    "wbs_lifecycle_verification",
)
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_MAX_RECONCILIATION_BYTES: int = 16 * 1024 * 1024
_READ_CHUNK_BYTES: int = 65536  # arch01: POSIX os.read chunk buffer size


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate JSON key in shared-run receipt")
        out[key] = value
    return out


def _reject_nonfinite(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant in shared-run receipt: {token}")


def _canonical_json(data: Any) -> bytes:
    return (json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def _read_regular_bytes(path: Path) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd: int | None = None
    try:
        fd = os.open(path, flags)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("reconciliations receipt must be a regular file")
        if info.st_size > _MAX_RECONCILIATION_BYTES:
            raise ValueError("reconciliations receipt exceeds byte limit")
        buf = bytearray()
        while len(buf) <= _MAX_RECONCILIATION_BYTES:
            chunk = os.read(
                fd, min(_READ_CHUNK_BYTES, _MAX_RECONCILIATION_BYTES + 1 - len(buf))
            )
            if not chunk:
                break
            buf.extend(chunk)
        if len(buf) > _MAX_RECONCILIATION_BYTES:
            raise ValueError("reconciliations receipt exceeds byte limit")
        return bytes(buf)
    except OSError as exc:
        raise ValueError(
            "cannot read regular non-symlink reconciliations receipt"
        ) from exc
    finally:
        if fd is not None:
            os.close(fd)


def _verify_reconciliations(root: Path, rec: Any) -> dict[str, Any]:
    expected_ref_keys = {
        "file",
        "schema",
        "finance_eligible",
        "hold_union",
        "executed",
        "digests",
        "reconciliations_sha256",
    }
    if not isinstance(rec, dict) or set(rec) != expected_ref_keys:
        raise ValueError("invalid reconciliations metadata in shared-run receipt")
    if (
        rec["file"] != _RECONCILIATIONS_FILE
        or rec["schema"] != _RECONCILIATIONS_SCHEMA
        or rec["finance_eligible"] is not False
        or rec["hold_union"] != list(HOLD_UNION)
    ):
        raise ValueError("reconciliations metadata not held synthetic/non-reliant")
    executed = rec["executed"]
    if (
        not isinstance(executed, list)
        or not executed
        or any(type(k) is not str for k in executed)
        or not set(executed) <= set(_KNOWN_RECONCILIATIONS)
        or [k for k in _KNOWN_RECONCILIATIONS if k in executed] != executed
    ):
        raise ValueError("invalid executed reconciliations list")
    digests = rec["digests"]
    if (
        not isinstance(digests, dict)
        or set(digests) != set(executed)
        or any(
            type(v) is not str or not _SHA256_RE.fullmatch(v) for v in digests.values()
        )
        or type(rec["reconciliations_sha256"]) is not str
        or not _SHA256_RE.fullmatch(rec["reconciliations_sha256"])
    ):
        raise ValueError("invalid reconciliation digest metadata")
    raw = _read_regular_bytes(root / _RECONCILIATIONS_FILE)
    if sha256(raw).hexdigest() != rec["reconciliations_sha256"]:
        raise ValueError("reconciliations receipt digest mismatch")
    try:
        doc = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_pairs,
            parse_constant=_reject_nonfinite,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid reconciliations receipt JSON") from exc
    expected_doc_keys = {
        "schema",
        "synthetic_only",
        "finance_eligible",
        "hold_union",
        "executed",
        "results",
        "digests",
    }
    if (
        not isinstance(doc, dict)
        or set(doc) != expected_doc_keys
        or doc["schema"] != _RECONCILIATIONS_SCHEMA
        or doc["synthetic_only"] is not True
        or doc["finance_eligible"] is not False
        or doc["hold_union"] != list(HOLD_UNION)
        or doc["executed"] != executed
        or doc["digests"] != digests
    ):
        raise ValueError("reconciliations receipt payload mismatch")
    results = doc["results"]
    if not isinstance(results, dict) or set(results) != set(executed):
        raise ValueError("reconciliations results keys mismatch")
    for key in executed:
        item = results[key]
        if not isinstance(item, dict) or item.get("finance_eligible") is not False:
            raise ValueError(f"reconciliation {key} not held non-reliant")
        if (
            key == "producer_reconciliation"
            and item.get("coverage") is not None
            and (
                not isinstance(item["coverage"], dict)
                or item["coverage"].get("finance_eligible") is not False
            )
        ):
            raise ValueError("producer coverage not held non-reliant")
        if key == "wbs_lifecycle_verification":
            ledger_sha = item.get("ledger_sha256")
            if (
                item.get("bankable_cost_certified") is not False
                or item.get("independent_r3_approved") is not False
                or item.get("schema_version") != "ann-c-wbs-lifecycle-v1"
                or not isinstance(ledger_sha, str)
                or _SHA256_RE.fullmatch(ledger_sha) is None
            ):
                raise ValueError(
                    "wbs_lifecycle_verification invariants violated in receipt"
                )
        if sha256(_canonical_json(item)).hexdigest() != digests[key]:
            raise ValueError(f"reconciliation {key} digest mismatch")
    return {
        "file": _RECONCILIATIONS_FILE,
        "schema": _RECONCILIATIONS_SCHEMA,
        "executed": executed,
        "digests": digests,
        "reconciliations_sha256": rec["reconciliations_sha256"],
        "hold_union": list(HOLD_UNION),
        "finance_eligible": False,
    }


def verify_shared_ann_c_run(
    root: Path, *, trusted_receipt_sha256: str
) -> dict[str, Any]:
    """Verify an opt-in shared-run bundle from ``emit_shared_ann_c_run``.

    The invocation receipt digest must be retained independently. Both native
    bundles are verified against the pins it carries, then every identity check,
    including the full run manifest, must match. Only then is common execution
    recorded, and only as ``SHARED_INVOCATION_RECEIPT``. Financial reliance
    and the active holds are unchanged: ``finance_eligible`` stays False.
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
    has_reconciliations = "reconciliations" in r
    expected_entries = {
        _SHARED_RECEIPT,
        joint["directory"],
        life["directory"],
    }
    if has_reconciliations:
        expected_entries.add(_RECONCILIATIONS_FILE)
    if {p.name for p in root.iterdir()} != expected_entries or not all(
        isinstance(d, str) and re.fullmatch(r"[a-z_]+", d)
        for d in (joint["directory"], life["directory"])
    ):
        raise ValueError("shared-run directory census mismatch")
    verified_reconciliations = (
        _verify_reconciliations(root, r["reconciliations"])
        if has_reconciliations
        else None
    )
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
    out = {
        **result,
        "schema": "dutchbay.ann_c.shared_run_verification.v1",
        "shared_run_receipt_sha256": trusted_receipt_sha256,
        "invocation_config_identity": "SHARED_INVOCATION_RECEIPT",
        "common_execution_authority": "SHARED_INVOCATION_RECEIPT",
        "same_financial_run": True,
        "finance_eligible": False,
    }
    if verified_reconciliations is not None:
        out["reconciliations"] = verified_reconciliations
    return out
