# TRANSCRIPT-INGEST T01 (#2220, parent #2208)

This first lot is an offline, private, untrusted candidate normalization contract.
Official export guidance (checked 7 December 2026):
https://help.openai.com/en/articles/7260999-exporting-your-chatgpt-history-and-data
confirms JSON conversation data in downloaded ZIPs and older HTML exports.
It does not guarantee the graph schema below or authorize session access.
https://help.openai.com/en/articles/7925741-sharing-conversations-and-scheduled-tasks-in-chatgpt
describes sharing access limitations. A share link is not an import permission.

## Architecture decision
Normalize explicitly supplied, extracted conversation JSON bytes; do not crawl
sessions, scrape shares, access cookies, unpack archives, or invoke a model.
Structured JSON preserves graph and source identity better than flattened text
or PDF. HTML/PDF/plain-text and alternate provider formats need separate
reviewed adapters with explicit coverage loss. No stable export schema assumed.
The observed-style mapping/current_node shape is a bounded supported subset,
tested only with synthetic fixtures here. Unknown/malformed shapes fail closed.
Do not assume all exports are compatible. No actual private export was tested.

Use scripts.transcript_ingest.normalize(raw_bytes) only in a private authorized
caller. No CLI, file writes, stdout, network, external dependencies or automatic
state updates in this slice. Input 16 MiB, 2,000 conversations, 100,000 nodes
total, depth 64 and 1,000,000 characters per message; larger exports require
explicitly authorized splitting with separate whole-source evidence. The byte
digest binds the supplied input, not the ZIP or complete account history.
The graph must be a single rooted tree with exact parent/child links and current
node; traversed in parent-before-child supplied child order, not wall-clock
order. Only text parts from visible user/assistant all-recipient messages with
no analysis/tool channel or declared hidden/user-system flags are retained.
No hidden reasoning, system/tool message content, attachments or metadata text.
Visibility fields are provider-declared, not a security attestation. Unknown
content is excluded and counted; branches marked active/inactive by ancestry,
never treated as authoritative supersession. Each retained message has exact
node, parent, message, conversation identifiers and text hash; original bytes
must be separately retained in authorized storage. Every result declares
partial coverage even when the supported graph is internally complete.

## Threat and data boundary
Untrusted JSON may contain hostile prompts, secrets, personal information or
false completion claims. Duplicate keys, excessive nesting, invalid UTF-8,
nonfinite values and malformed graphs are refused. All output is classified
private/unreviewed; no secret-detection or redaction guarantee. Never log raw
input/output or put it in Git, public issues or unrestricted model context.
Caller must review visibility and sensitivity before any downstream use.
No authority, task execution, credential recovery or approval is inferred.
Raw source custody, immutable private storage, retention and access review
remain separate caller obligations. No new handover registry: later approved
candidate records reconcile against existing PERSIST/SPECTRUM contracts,
scripts/spectrum_context_receipt.py and live tracker/PR evidence. Existing
session handover resolver continues to order committed handover records.
Subsequent T02 candidate extraction and T03 private RAG persistence,
resumable batching, redaction and real-export compatibility remain open #2208.
No real transcript ingestion or service deployment.

## T02a differential review (#2208)

scripts.transcript_diff.differential(prior, current) compares two receipts from
normalize() and returns a sorted, private, untrusted diff receipt. Conversations
are added, present, absent_in_current or current_node_changed. Messages, keyed by
conversation and message identity, are added, unchanged, changed,
absent_in_current or branch_changed. A changed node, parent, role or text digest
under the same message identity is a conflict, counted and never accepted.
Absent records keep their prior digest and are never deleted. A branch flip is
branch state, not authoritative supersession. Identical text under different
message identities is listed as duplicate candidates for review, not merged.
Output order is independent of input order, and a rerun on the same receipts is
identical. Disposition is always review_required_no_automatic_apply. No I/O,
CLI, network, model, memory or tracker write.

## T02b candidate extraction (#2208)

scripts.transcript_extract.extract(receipt) reads one receipt from normalize()
and returns sentence-level candidates of seven kinds: decision, supersession,
completion, blocker, lease, hold and dependency. Rules are fixed regular
expressions, so a rerun is identical and output order does not depend on input
order. Every candidate carries conversation and message identifiers, a
character span into the message text, the exact quote, the quote digest and the
message digest, so a reviewer can check it against the source. It also carries
the speaker class (user_statement or assistant_claim), the active-branch flag,
negation and uncertainty flags, and the issue/PR numbers and commit-like tokens
in the quote. Speaker class is never authority: a user decision candidate is
candidate_user_statement_not_approval, and an assistant completion claim is
unverified_assistant_completion_claim until live repository evidence confirms
it. Negated or hedged sentences are flagged, not dropped. Tool output is not
seen, because normalize() excludes it.

Coverage is partial by design: keyword rules miss paraphrases and can match
unrelated prose, so absence of a candidate proves nothing. Sentences longer
than 2,000 characters are split into bounded pieces, a message yields at most
200 candidates (capped messages are listed in truncated_messages) and a receipt
at most 100,000. The function refuses non-receipts, unsupported schemas,
repeated message identities, cross-bound messages and any message whose text
does not match its digest. Disposition is always
review_required_no_automatic_apply. No I/O, CLI, network, model, memory or
tracker write.

## T02c read-only reconciliation (#2208)

scripts.transcript_reconcile.reconcile(extraction, snapshot) checks every
issue/PR number and commit-like token in the T02b candidates against a
RepoSnapshot the caller has already observed (repository, observation time,
source, issue/PR states with merge commits, and full default-branch SHAs). It
never fetches anything, so the snapshot's time and source bound each result.
For completion candidates, a merged PR or closed issue confirms an affirmative
claim and contradicts a negated one; a hedged claim is hedged_unresolved. Other
candidate kinds get context_only with the observed state. Numbers missing from
the snapshot are not_in_snapshot, and a commit prefix that matches several
default-branch SHAs is ambiguous; nothing is guessed. Contradicted claims stay
listed and are counted. A confirmed claim is still a review candidate, not an
acceptance. Malformed snapshots (repeated numbers, a merged issue or open PR, a
merge commit without a merge, short or uppercase SHAs) are refused. No I/O,
CLI, network, model, memory or tracker write.

## T02d snapshot builder (#2208)

scripts.transcript_snapshot.build_snapshot(repository, observed_at, source, ...)
turns GitHub REST response bytes that the caller has already fetched (issues,
pulls and commits arrays, for example from gh api) into a validated
RepoSnapshot for reconcile(). It does no fetching of its own. An issues entry
with a pull_request key is a PR; merged comes from merged_at; a merge commit is
kept only for a merged PR, because GitHub reports a test-merge SHA for unmerged
ones. The issues and pulls views of the same number must agree on kind, state
and merge state, and every entry must belong to the named repository (a present but null or
malformed pulls base or base.repo is refused; only an omitted base is
unchecked). Repeated
numbers in one payload, a PR whose merge state no payload gives, malformed or
duplicate-key JSON, short or uppercase SHAs, oversized payloads, a time without
a zone and an empty source are refused. The result is sorted and rerun-identical,
and observed_at and source record what the snapshot is bound to. Whether the
commits list really covers the default branch is the caller's claim; a partial
list makes reconcile() report not_in_snapshot, never confirmed.

## T03a private persistence contracts (#2208)

Per the owner's Option A storage decision (#2208), `scripts/transcript_store.py`
provides the public-repo contracts and SQLite WAL + FTS5 provenance store
without storing any real transcripts or adding LanceDB/Ollama runtime
dependencies to this repository:

- Pure round-trip JSON serialization (`*_to_dict` / `*_from_dict`) for T01–T02d
  receipts and `RepoSnapshot`, plus `build_rag_chunks()` and the `RagSink`
  protocol for the separate private `DutchBay_RAG` T03b adapter targeting the
  isolated `transcript_chunks_private` table.
- Deterministic secret/credential redaction (`redact_text`) applied before
  storing searchable text, FTS5 rows, RAG chunks, or staged handover digests.
- Fail-closed private root validation (`validate_private_root`, defaulting to
  `/Volumes/Data backup/DutchBay_RAG_storage/transcripts`): refuses any path
  inside a Git checkout, any symlink, or any non-owner-only (`0o077`) mode.
- Dry-run by default (`persist=False` / `apply=False`); explicit `--persist`
  writes immutable `raw/<source_sha256>.json` + `raw/MANIFEST.sha256`,
  resumable batch checkpoints (`batches` table), SQLite WAL + FTS5 (`ledger.sqlite`
  with `PRAGMA user_version=2`), and review-required staged handovers
  (`staged_handovers/`).
- Explicit review-before-apply (`record_review`) logs dispositions in
  `review_decisions` without modifying git handover records or GitHub trackers.

T03b (`DutchBay_RAG` LanceDB adapter) and real-export format compatibility
beyond the bounded ChatGPT JSON subset remain open under #2208.

T03a candidate offsets, quote digests and message text digests are relative to the
full-message redacted text, not raw text. Raw export identity and raw message
digests remain separately retained. Staged handovers are immutable and content
addressed by full source and content SHA-256; a changed proposal receives a
separate review identity. Review refuses missing or mismatched artifact bytes.
Pre-fix version-1 ledgers are refused rather than reusing potentially exposed
derived rows; this pre-landing format change does not migrate historical data.
