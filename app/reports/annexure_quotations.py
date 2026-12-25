"""The bank quotations a run's own questionnaire supplied to its annexures (#2060).

An annexure's record names each supplied file and its SHA-256. It never holds the file's
folder or any of its text.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import PurePath
from typing import Any, Mapping

from pydantic import BaseModel, ConfigDict, model_validator

from analytics.evidence_document import (
    SOURCE_TEXT,
    SUPPLIED,
    UNANSWERED,
    document_source,
)
from finance.trade_finance_evidence_guard import REQUIRED_QUOTE_CATEGORIES
from finance.trade_finance_quotations import CATEGORY_NAMES, answers_from_record

SUPPLIED_QUOTE_LABEL = "SUPPLIED BANK QUOTATIONS, NOT AUTHENTICATED"
#: For an annexure that has no way to use a quotation.
NOT_USED_HERE = (
    "the bank quotations supplied for this run are not used in this annexure"
)


class BankQuotationSource(BaseModel):
    """Where one quotation category's terms came from, and which file if one was supplied."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    category: str
    label: str
    file_name: str | None = None
    sha256: str | None = None

    @model_validator(mode="after")
    def _check(self) -> BankQuotationSource:
        if self.category not in REQUIRED_QUOTE_CATEGORIES:
            raise ValueError(f"unknown quotation category {self.category!r}")
        if self.label not in SOURCE_TEXT.values():
            raise ValueError(f"unknown quotation label {self.label!r}")
        supplied = self.label == SOURCE_TEXT[SUPPLIED]
        if supplied != (self.file_name is not None) or supplied != (
            self.sha256 is not None
        ):
            raise ValueError(
                "a file name and SHA-256 go with a supplied quotation only"
            )
        if self.file_name is not None and PurePath(self.file_name).name != (
            self.file_name
        ):
            raise ValueError("file_name must not hold a folder")
        return self


@dataclass(frozen=True)
class RunQuotations:
    """The three answers of one run's questionnaire record, or none when it had no record."""

    checked_on: date
    answers: Mapping[str, Any] = field(default_factory=dict)
    record: Mapping[str, Any] | None = None
    scenario_file: str | None = None

    @classmethod
    def from_record(
        cls, record: Mapping[str, Any], scenario_file: str, *, checked_on: date
    ) -> RunQuotations:
        """Read a run's own record, made for ``scenario_file`` or for a new scenario.

        Raises:
            ValueError: The record is not intact, or names another scenario.
        """
        return cls(
            checked_on=checked_on,
            answers=answers_from_record(record, scenario_file, runs_own=True),
            record=record,
            scenario_file=scenario_file,
        )

    @property
    def sources(self) -> tuple[BankQuotationSource, ...]:
        """One row for each category, in the questionnaire's order."""
        rows = []
        for category in REQUIRED_QUOTE_CATEGORIES:
            answer = self.answers.get(category, UNANSWERED)
            source = document_source(answer)
            file = (
                {"file_name": PurePath(answer["path"]).name, "sha256": answer["sha256"]}
                if source == SUPPLIED
                else {}
            )
            rows.append(
                BankQuotationSource(
                    category=category, label=SOURCE_TEXT[source], **file
                )
            )
        return tuple(rows)

    @property
    def any_supplied(self) -> bool:
        """Whether at least one quotation was supplied."""
        return any(row.sha256 is not None for row in self.sources)

    def label(self, placeholder_label: str, *, used: bool) -> str:
        """Return an annexure's label, naming the source of every quotation.

        Args:
            placeholder_label: The label the annexure has without any quotation.
            used: Whether this annexure can use a supplied quotation.
        """
        if not used:
            return (
                f"{placeholder_label}; {NOT_USED_HERE}"
                if self.any_supplied
                else placeholder_label
            )
        each = "; ".join(
            f"{CATEGORY_NAMES[row.category]}: {row.label}" for row in self.sources
        )
        head = (
            f"{SUPPLIED_QUOTE_LABEL}. Every other term: {placeholder_label}"
            if self.any_supplied
            else placeholder_label
        )
        return f"{head}. {each}"


__all__ = [
    "BankQuotationSource",
    "NOT_USED_HERE",
    "RunQuotations",
    "SUPPLIED_QUOTE_LABEL",
]
