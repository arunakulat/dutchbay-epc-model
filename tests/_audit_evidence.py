"""Test-only repository with registered audit evidence records (#2679)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics import audit_evidence_admission as admission


class EvidenceRepository:
    """A temporary repository root that the admission check reads instead of this checkout."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.entries: list[dict[str, Any]] = []
        (root / "config" / "qualification").mkdir(parents=True)
        self.write_register()

    def write_register(self) -> None:
        """Write the current entries to the temporary register."""
        (self.root / admission._REGISTER_RELATIVE_PATH).write_text(
            yaml.safe_dump(
                {
                    "schema_id": "dutchbay.audit_evidence_admissions.v1",
                    "admissions": self.entries,
                }
            ),
            encoding="utf-8",
        )

    def add_record(
        self,
        *,
        gate: str,
        evidence_key: str,
        claims: dict[str, str | int],
        path: str | None = None,
        register: bool = True,
        **overrides: Any,
    ) -> tuple[str, str]:
        """Write one record, register it unless told not to, and return its path and digest."""
        path = path or f"evidence/{gate[1:]}/{evidence_key}.json"
        record = {
            "schema_id": admission.RECORD_SCHEMA_ID,
            "gate": gate,
            "evidence_key": evidence_key,
            "outcome": "ACCEPTED",
            "release_status": "HOLD",
            "limitations": "Test record. It attests nothing.",
            **claims,
            **overrides,
        }
        data = json.dumps(record, sort_keys=True).encode("utf-8")
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        if register:
            self.entries.append(
                {
                    "gate": gate,
                    "evidence_key": evidence_key,
                    "path": path,
                    "sha256": digest,
                    "decision_record": (
                        "https://github.com/arunakulat/dutchbay-epc-model"
                        "/issues/1#issuecomment-1"
                    ),
                }
            )
            self.write_register()
        return path, digest


def use_evidence_repository(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> EvidenceRepository:
    """Point the admission check at a temporary repository for one test."""
    repository = EvidenceRepository(tmp_path.resolve())
    monkeypatch.setattr(admission, "_REPO_ROOT", repository.root)
    return repository
