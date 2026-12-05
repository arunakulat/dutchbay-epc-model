"""Lightweight run-level visual policy settings; no report or engine imports."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class StrictRecord(BaseModel):
    """Immutable strict visual contract."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class VisualSettings(StrictRecord):
    """Run-level report augmentation opt-in; private files are supplied externally."""

    enabled: bool | None = None
    root: str | None = None
    policy_path: str | None = None
    policy_sha256: Digest | None = None

    @model_validator(mode="after")
    def validate_policy_reference(self) -> VisualSettings:
        """Reject incomplete policy references rather than inventing defaults."""
        supplied = (self.root, self.policy_path, self.policy_sha256)
        if self.enabled is not False and (
            self.enabled is True or any(x is not None for x in supplied)
        ):
            if not all(supplied):
                raise ValueError("visuals requires root, policy_path and policy_sha256")
        return self

    def active(self, emit_all: bool) -> bool:
        """Explicit off wins; null follows emit-all only with a policy."""
        return self.enabled is True or (
            self.enabled is None and emit_all and self.policy_path is not None
        )
