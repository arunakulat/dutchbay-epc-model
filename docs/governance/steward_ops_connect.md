# Connected STEWARD synchronization and inbox pilot
Engineering delivery priority, not an additional intake gate. Use the existing
journal, historical-work store and landed FTS5 builder. The refresh command takes
independent SQLite online backups, copies retained public CREATED/EDITED and
current comment records into a disposable history snapshot, preserves existing
dispositions and never infers new ones. New candidate relationships are absent
until the existing CAMP reconciliation classifies them. Source journals and
historical-work are not changed. Journal freshness is checked at snapshot time.
Historical journal gaps are not repaired; the two input snapshots are not atomic
with respect to each other. Each complete generation has separate private lane
indexes and a receipt; no global active pointer or tracker cutover is installed.
Use the returned generation path, never a partial dot-prefixed generation.
Existing derived snapshots are retained. Restricted data never goes to a general
agent. Same-UID filesystem separation is not authentication.
The inbox API imports explicit router work packages and integration observations
idempotently, stores durable recipient-bound ACKs, and never automatically
acknowledges or dispatches. It is an isolated coordinator pilot, not production
message delivery. A consumer must be the actual authorized recipient; this API
does not authenticate a cloud agent. Old observations are retained; revalidate
live subjects before acting, no inferred ownership or merge eligibility. Backup
the inbox using SQLite online backup and verify restore before operational use.
Existing role channels, GitHub engineering receipts, HOLDs and protected
integration remain. Once reviewed and adopted, reuse an existing automation
invocation to refresh; no additional scheduler required. Automatic generation
retention, current generation selection, durable authenticated ACK transport,
production backup incorporation and tracker cutover are follow-up work.

## Review remediation
Complete journal anchors and a single fresh health record are mandatory. Public
records absent from the current journal census are retained as historical-only;
absence is not proof of deletion. Exact source versions and adjudicated metadata
are preserved. Receipts include source snapshot hashes, code identities, first/tip
sequences and gap-event count; historical epoch gaps remain unresolved. Output
directories are fsynced at publication; abrupt termination can retain private
mixed-source staging files; never serve dot-prefixed directories. Existing inbox
files must match the canonical schema before any DDL. General queue messages
retain bounded typed identities and action tokens rather than arbitrary candidate
criteria/free text; detailed source retrieval stays within the authorized source
lane. No production transport, current-generation authority or automated ACK.
