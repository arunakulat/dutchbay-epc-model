"""Deterministic, provenance-preserving candidate extraction from a transcript.

T02b of #2208. Reads one normalized ``scripts.transcript_ingest.ImportReceipt``
and lists sentence-level candidates that a reviewer may want to reconcile:
owner decisions, supersessions, completion claims, blockers, leases, HOLDs and
dependencies. Pure function: no filesystem, network, model, memory or tracker
access. Every candidate is private, untrusted data with an exact quote and a
stable locator. Nothing here is authority: a user statement is not an approval
until a separate authorized review accepts it, and an assistant completion
claim is unverified until checked against live repository evidence.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if not TYPE_CHECKING and __package__:
    from . import transcript_ingest as ingest
else:  # mypy names scripts/ modules by basename (no __init__.py)
    import transcript_ingest as ingest

ImportReceipt = ingest.ImportReceipt
VisibleMessage = ingest.VisibleMessage

SUPPORTED_SCHEMA = "transcript.graph-candidate.v1"
MAX_QUOTE = 2000  # arch01: operational transcript excerpt char cap
MAX_CANDIDATES_PER_MESSAGE = 200  # arch01: operational candidate cap per message
MAX_CANDIDATES = 100_000

Kind = Literal[
    "decision",
    "supersession",
    "completion",
    "blocker",
    "lease",
    "hold",
    "dependency",
]
SpeakerClass = Literal["user_statement", "assistant_claim"]

# Ordered rules; a sentence yields at most one candidate per kind.
_I = re.IGNORECASE
_RULES: tuple[tuple[Kind, str, re.Pattern[str]], ...] = (
    (
        "hold",
        "hold.marker",
        re.compile(r"\b(?:HOLD|DO NOT MERGE|F-5)\b|(?i:\bon hold\b)"),
    ),
    (
        "lease",
        "lease.token",
        re.compile(r"\blease\b|\b[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-\d{8}-\d{2}\b", _I),
    ),
    (
        "supersession",
        "supersession.marker",
        re.compile(
            r"\b(?:supersed\w*|replac(?:e|es|ed|ing)\b|instead of|no longer|"
            r"overrid\w*|revok\w*|withdraw\w*)",
            _I,
        ),
    ),
    (
        "blocker",
        "blocker.marker",
        re.compile(r"\b(?:block(?:ed|er|ing|s)?|waiting (?:on|for)|gated on)\b", _I),
    ),
    (
        "dependency",
        "dependency.marker",
        re.compile(
            r"\b(?:depends? on|dependent on|requires?|prerequisite|after #\d+|"
            r"once #\d+)",
            _I,
        ),
    ),
    (
        "completion",
        "completion.marker",
        re.compile(
            r"\b(?:merged|landed|completed?|delivered|done|finished|shipped|"
            r"closed|passed)\b",
            _I,
        ),
    ),
    (
        "decision",
        "decision.marker",
        re.compile(
            r"\b(?:approve[ds]?|approval|decid\w*|decision|authori[sz]\w*|"
            r"go ahead|proceed|yes please|agreed?|chose|choose|ruling|"
            r"directive)\b",
            _I,
        ),
    ),
)
_NEGATION = re.compile(
    r"\b(?:not|never|no|don't|do not|doesn't|does not|isn't|is not|won't|"
    r"cannot|can't|without|un(?:approved|merged|blocked))\b",
    _I,
)
_UNCERTAIN = re.compile(
    r"\b(?:maybe|might|may|perhaps|probably|should|could|unclear|unsure|"
    r"I think|if)\b|\?",
    _I,
)
# ASCII only, no zero or leading zero: the exact token contract that
# scripts/transcript_reconcile.py accepts, so every reference it emits resolves.
_ISSUE = re.compile(r"(?<![\w/])#([1-9][0-9]{0,6})(?![0-9])", re.ASCII)
_SHA = re.compile(r"\b[0-9a-f]{7,40}\b", re.ASCII)
_SENTENCE = re.compile(r"[^\n.!?]*(?:[.!?]+|\n|$)")


@dataclass(frozen=True)
class Candidate:
    conversation_id: str
    message_id: str
    start: int
    end: int
    quote: str
    quote_sha256: str
    message_text_sha256: str
    kind: Kind
    rule_id: str
    speaker: SpeakerClass
    active_branch: bool
    negated: bool
    uncertain: bool
    verification: str
    references: tuple[str, ...]


@dataclass(frozen=True)
class ExtractionReceipt:
    source_sha256: str
    candidates: tuple[Candidate, ...]
    messages_scanned: int
    truncated_messages: tuple[tuple[str, str], ...]
    schema: str = "transcript.extract-candidate.v1"
    coverage: str = "partial_rule_based_visible_text_only"
    authority: str = "untrusted_unreviewed_private_candidate"
    disposition: str = "review_required_no_automatic_apply"


def _check(receipt: object) -> ImportReceipt:
    if not isinstance(receipt, ImportReceipt):
        raise ValueError("input is not a normalized ImportReceipt")
    if receipt.schema != SUPPORTED_SCHEMA:
        raise ValueError(f"schema {receipt.schema!r} is not supported")
    seen: set[tuple[str, str]] = set()
    for conv in receipt.conversations:
        for m in conv.messages:
            if m.conversation_id != conv.conversation_id:
                raise ValueError("message is bound to another conversation")
            key = (m.conversation_id, m.message_id)
            if key in seen:
                raise ValueError("repeated message identity")
            seen.add(key)
            digest = hashlib.sha256(m.text.encode("utf-8")).hexdigest()
            if digest != m.text_sha256:
                raise ValueError("message text does not match its digest")
    return receipt


def _sentences(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for match in _SENTENCE.finditer(text):
        start, end = match.span()
        while start < end and text[start].isspace():
            start += 1
        while end > start and text[end - 1].isspace():
            end -= 1
        # Split an overlong sentence into bounded pieces rather than drop text.
        for piece in range(start, end, MAX_QUOTE):
            spans.append((piece, min(end, piece + MAX_QUOTE)))
    return spans


def _references(quote: str) -> tuple[str, ...]:
    refs = {"#" + n for n in _ISSUE.findall(quote)}
    # A commit-like token needs both a digit and a hex letter, so plain
    # numbers and all-letter words such as "added" are not read as SHAs.
    refs.update(
        s
        for s in _SHA.findall(quote)
        if any(c.isdigit() for c in s) and any(c.isalpha() for c in s)
    )
    return tuple(sorted(refs))


def _verification(kind: Kind, speaker: SpeakerClass) -> str:
    if speaker == "assistant_claim":
        if kind == "completion":
            return "unverified_assistant_completion_claim"
        return "unverified_assistant_claim"
    if kind == "decision":
        return "candidate_user_statement_not_approval"
    return "candidate_user_statement"


def _message(m: VisibleMessage) -> tuple[list[Candidate], bool]:
    speaker: SpeakerClass = "user_statement" if m.role == "user" else "assistant_claim"
    out: list[Candidate] = []
    for start, end in _sentences(m.text):
        quote = m.text[start:end]
        negated = _NEGATION.search(quote) is not None
        uncertain = _UNCERTAIN.search(quote) is not None
        refs = _references(quote)
        for kind, rule_id, pattern in _RULES:
            if pattern.search(quote) is None:
                continue
            if len(out) >= MAX_CANDIDATES_PER_MESSAGE:
                return out, True
            out.append(
                Candidate(
                    m.conversation_id,
                    m.message_id,
                    start,
                    end,
                    quote,
                    hashlib.sha256(quote.encode("utf-8")).hexdigest(),
                    m.text_sha256,
                    kind,
                    rule_id,
                    speaker,
                    m.active_branch,
                    negated,
                    uncertain,
                    _verification(kind, speaker),
                    refs,
                )
            )
    return out, False


def extract(receipt: ImportReceipt) -> ExtractionReceipt:
    """List rule-based candidates in ``receipt``; no I/O and no implicit apply."""
    checked = _check(receipt)
    candidates: list[Candidate] = []
    truncated: list[tuple[str, str]] = []
    scanned = 0
    for conv in checked.conversations:
        for m in conv.messages:
            scanned += 1
            found, cut = _message(m)
            if cut:
                truncated.append((m.conversation_id, m.message_id))
            candidates.extend(found)
            if len(candidates) > MAX_CANDIDATES:
                raise ValueError("candidate limit exceeded")
    candidates.sort(
        key=lambda c: (c.conversation_id, c.message_id, c.start, c.end, c.kind)
    )
    return ExtractionReceipt(
        checked.source_sha256,
        tuple(candidates),
        scanned,
        tuple(sorted(truncated)),
    )
