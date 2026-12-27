"""Delivery-first read-only work packages; no assignment, acceptance or merge authority."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import subprocess
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if not TYPE_CHECKING and __package__:
    from . import tracker_lineage as _lineage
else:  # mypy names scripts/ modules by basename (no __init__.py)
    import tracker_lineage as _lineage

REPO = "dutchbay-epc-model"
ROLES = {"ANN": "Role A", "WHALE": "Role B", "GEO": "Role GEO"}
CLAIM = "INVESTIGATE_PARENT_FOR_CONFIRMED_GAP"
FIRST_WAVE = "ORIGINAL_TEN_RECONCILIATION_REQUIRED"


def digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


def sha(
    value: Any,
    length: int = 40,  # arch01: Git SHA-1 hex digest character length
) -> bool:
    return (
        isinstance(value, str)
        and re.fullmatch(r"[0-9a-f]{" + str(length) + "}", value) is not None
    )


def positive(value: Any) -> bool:
    return type(value) is int and value > 0


def scope(register: dict[str, Any], lane: str) -> dict[str, Any]:
    if register.get("schema") != 1 or lane not in ("general", "restricted"):
        raise ValueError("unsupported register or lane")
    entries = register["entries"]
    if not isinstance(entries, dict):
        raise ValueError("invalid entries")
    selected = {}
    for key, entry in entries.items():
        if type(entry["restricted"]) is not bool or key != entry["id"]:
            raise ValueError("invalid identity/boundary")
        if entry["restricted"] != (lane == "restricted"):
            continue
        if entry["programme"] not in ROLES:
            raise ValueError("unknown programme")
        if lane == "general" and entry["programme"] == "GEO":
            raise ValueError("GEO is restricted")
        selected[key] = entry
    return selected


def pr_numbers(entry: dict[str, Any], field: str) -> tuple[set[int], bool]:
    """One normalization rule for observation and routing; malformed links need reconciliation."""
    values = entry.get(field, [])
    if not isinstance(values, list):
        return set(), True
    numbers: set[int] = set()
    malformed = False
    for value in values:
        if (
            not isinstance(value, dict)
            or not positive(value.get("number"))
            or value.get("repo", REPO) != REPO
        ):
            malformed = True
        else:
            numbers.add(value["number"])
    return numbers, malformed


def refs(entries: dict[str, Any]) -> tuple[set[int], set[int]]:
    parents: set[int] = set()
    prs: set[int] = set()
    for entry in entries.values():
        parent = entry.get("parent")
        if parent and parent.get("repo") == REPO and positive(parent.get("number")):
            parents.add(parent["number"])
        for field in ("linked_prs", "candidate_prs"):
            numbers, _ = pr_numbers(entry, field)
            prs.update(numbers)
    return parents, prs


def graphql(query: str) -> dict[str, Any]:
    # Public project metadata only; never send source text or restricted identifiers.
    result = json.loads(
        subprocess.check_output(
            ["gh", "api", "graphql", "-f", "query=" + query],
            timeout=45,
            stderr=subprocess.PIPE,
        )
    )
    if result.get("errors"):
        raise ValueError("GraphQL partial/error")
    repository: Any = result["data"]["repository"]
    if not isinstance(repository, dict):
        raise ValueError("missing repository")
    return repository


def observe(entries: dict[str, Any]) -> dict[str, Any]:
    parents, prs = refs(entries)
    prefix = 'query { repository(owner:"arunakulat",name:"dutchbay-epc-model"){'
    tail = "}}"
    open_query = 'ref(qualifiedName:"refs/heads/main"){target{... on Commit{oid}}} pullRequests(first:100,states:OPEN){totalCount pageInfo{hasNextPage} nodes{number headRefOid baseRefOid state isDraft}}'
    start = graphql(prefix + open_query + tail)

    def anchor(x: dict[str, Any]) -> tuple[str, dict[int, str]]:
        pool = x["pullRequests"]
        if pool["pageInfo"]["hasNextPage"] or pool["totalCount"] != len(pool["nodes"]):
            raise ValueError("open PR census incomplete")
        base = x["ref"]["target"]["oid"]
        heads = {p["number"]: p["headRefOid"] for p in pool["nodes"]}
        if (
            not sha(base)
            or any(not sha(h) for h in heads.values())
            or len(heads) != pool["totalCount"]
        ):
            raise ValueError("invalid live census")
        return base, heads

    initial = anchor(start)
    out: dict[str, Any] = {"parents": {}, "prs": {}}
    requests = [
        (
            f"i{n}",
            f"issueOrPullRequest(number:{n}){{__typename ... on Issue{{number state body updatedAt}}}}",
        )
        for n in sorted(parents)
    ]
    requests += [
        (
            f"p{n}",
            f"pullRequest(number:{n}){{number state headRefOid baseRefOid mergedAt isDraft}}",
        )
        for n in sorted(prs | set(initial[1]))
    ]
    for pos in range(0, len(requests), 25):
        group = requests[pos : pos + 25]
        data = graphql(prefix + " ".join(k + ":" + q for k, q in group) + tail)
        for key, _ in group:
            x = data.get(key)
            n = int(key[1:])
            if x is None or x.get("number") != n:
                continue
            if key.startswith("i") and x.get("__typename") == "Issue":
                out["parents"][str(n)] = {
                    "state": x["state"],
                    "body_sha256": hashlib.sha256(x["body"].encode()).hexdigest(),
                    "updated": x["updatedAt"],
                }
            elif key.startswith("p") and sha(x.get("headRefOid")):
                out["prs"][str(n)] = x
    end = graphql(prefix + open_query + tail)
    if anchor(end) != initial:
        raise ValueError("main/open PR heads changed during observation")
    if any(
        out["prs"].get(str(n), {}).get("headRefOid") != h for n, h in initial[1].items()
    ):
        raise ValueError("open PR subject mismatch")
    out.update(
        base=initial[0],
        open_prs=sorted(initial[1]),
        observed_utc=datetime.now(UTC).isoformat(),
        stable_open_census=True,
    )
    return out


def registry_counts(db: Path) -> tuple[dict[str, Any], dict[str, dict[str, int]]]:
    if db.is_symlink() or not db.is_file():
        raise ValueError("regular registry file required")
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as c:
        c.execute("PRAGMA query_only=ON")
        c.execute("BEGIN")
        m = {k: json.loads(v) for k, v in c.execute("SELECT key,value FROM metadata")}
        checksum = m.pop("metadata_sha256")
        if (
            digest(m) != checksum
            or m["lane"] != "general"
            or m["format"] != "steward-registry-v2"
            or m["authority"] != "DERIVED_SNAPSHOT_NOT_ACCEPTANCE"
        ):
            raise ValueError("general registry identity mismatch")
        public = tuple(str(n) for n in _lineage.load_registry().all_trackers())
        if c.execute(
            "SELECT count(*) FROM evidence WHERE tracker IS NULL OR tracker NOT IN "
            f"({','.join('?' * len(public))})",
            public,
        ).fetchone()[0]:
            raise ValueError("cross-lane registry")
        rows: dict[str, dict[str, int]] = {}
        for k, rel, count in c.execute(
            "SELECT obligation_id,relation,count(*) FROM scope_links GROUP BY obligation_id,relation"
        ):
            rows.setdefault(k, {})[rel] = count
        return {
            "built_utc": m["built_utc"],
            "logical_sha256": m["logical_sha256"],
            "authority": m["authority"],
        }, rows


def route(
    entries: dict[str, Any], live: dict[str, Any], counts: dict[str, dict[str, int]]
) -> list[dict[str, Any]]:
    if live.get("stable_open_census") is not True or not sha(live.get("base")):
        raise ValueError("unstable live observation")
    open_prs = set(live["open_prs"])
    if any(not positive(n) for n in open_prs):
        raise ValueError("invalid open PR number")
    packages = []
    for key, e in sorted(entries.items()):
        programme = e["programme"]
        if e["restricted"] or programme not in ("ANN", "WHALE"):
            raise ValueError("general package cannot contain restricted work")
        parent = e.get("parent") or {}
        n = (
            parent.get("number")
            if parent.get("repo") == REPO and positive(parent.get("number"))
            else None
        )
        prior = (e.get("observations") or {}).get("parent_sha")
        seen = live["parents"].get(str(n), {})
        parent_match = sha(prior, 64) and seen.get("body_sha256") == prior
        linked_numbers, invalid_linked = pr_numbers(e, "linked_prs")
        candidate_numbers, invalid_candidates = pr_numbers(e, "candidate_prs")
        linked = sorted(linked_numbers)
        candidates = sorted(candidate_numbers)
        observed = {
            str(p): live["prs"][str(p)]
            for p in linked + candidates
            if str(p) in live["prs"]
        }
        existing = [p for p in linked if p in open_prs]
        candidate_open = [p for p in candidates if p in open_prs and p not in existing]
        # The current authoritative programme register cannot certify original-ten completion.
        # Do not open a new subsequent-wave implementation on this derived view.
        later = programme == "WHALE" and e.get("wave") != 1
        if invalid_linked or invalid_candidates:
            action = "RECONCILE_MALFORMED_PR_LINK"
        elif existing:
            action = "ADVANCE_EXISTING_PR_WITHIN_SCOPE"
        elif candidate_open:
            action = "RECONCILE_POSSIBLE_EXISTING_PR"
        elif later:
            action = FIRST_WAVE
        elif not parent_match:
            action = "RECONCILE_PARENT_SOURCE"
        elif any(str(p) not in observed for p in linked + candidates):
            action = "RECONCILE_MISSING_PR_SUBJECT"
        elif any(observed[str(p)].get("state") == "MERGED" for p in linked):
            action = "RECONCILE_LANDED_COMPONENT_AND_RESIDUAL"
        elif any(observed[str(p)].get("state") == "MERGED" for p in candidates):
            action = "RECONCILE_POSSIBLE_EXISTING_PR"
        elif seen.get("state") == "OPEN":
            action = CLAIM
        else:
            action = "RECONCILE_CLOSED_OR_UNMAPPED_PARENT"
        # Scope clauses are candidate text, not certified gaps or publication permission.
        criteria = []
        for clause in e.get("candidate_criteria", []):
            if isinstance(clause.get("id"), str) and isinstance(
                clause.get("text"), str
            ):
                criteria.append(
                    {
                        "id": clause["id"],
                        "text": clause["text"],
                        "status": "SOURCE_CLAUSE_NOT_VERIFIED_GAP",
                    }
                )
        body = {
            "obligation": key,
            "name": e.get("name", key),
            "programme": programme,
            "wave": e.get("wave"),
            "owner": ROLES[programme],
            "parent_issue": n,
            "parent_source_match": bool(parent_match),
            "recorded_parent_sha256": prior if sha(prior, 64) else None,
            "observed_parent_sha256": (
                seen.get("body_sha256") if sha(seen.get("body_sha256"), 64) else None
            ),
            "observed_parent_state": seen.get("state"),
            "recorded_status": e["status"],
            "registered_prs": linked,
            "candidate_prs": candidates,
            "observed_prs": observed,
            "action": action,
            "candidate_criteria": criteria,
            "indexed_relationship_counts": counts.get(key, {}),
            "base": live["base"],
            "open_pr_sweep": sorted(open_prs),
            "next_step": "Use existing role authority; reconcile actual code, active scope and overlap; implement only a confirmed residual in a fresh isolated worktree; test and draft, then Role C.",
            "authority": "WORK_PACKAGE_NOT_WRITER_LEASE_OR_ACCEPTANCE",
        }
        body["work_package_id"] = digest(body)
        packages.append(body)
    return packages


def integration_queue(
    packages: list[dict[str, Any]], live: dict[str, Any]
) -> list[dict[str, Any]]:
    """Exact observed subjects for Role C, never derived merge eligibility."""
    result = []
    for n in sorted(live["open_prs"]):
        x = live["prs"].get(str(n))
        if (
            not x
            or not sha(x.get("headRefOid"))
            or not sha(x.get("baseRefOid"))
            or x.get("state") != "OPEN"
        ):
            raise ValueError("incomplete open PR subject")
        refs = sorted(p["obligation"] for p in packages if n in p["registered_prs"])
        candidates = sorted(
            p["obligation"]
            for p in packages
            if n in p["candidate_prs"] and n not in p["registered_prs"]
        )
        result.append(
            {
                "pr": n,
                "head": x["headRefOid"],
                "base": x["baseRefOid"],
                "draft": x["isDraft"],
                "registered_obligations": refs,
                "candidate_obligations": candidates,
                "owner": "Role C",
                "action": "RECONCILE_EXISTING_PROTECTED_QUEUE",
                "eligibility": "NOT_ESTABLISHED_BY_ROUTER",
            }
        )
    return result


def restricted_routes(entries: dict[str, Any]) -> list[dict[str, Any]]:
    # Only the authorized restricted coordinator receives this metadata.
    # No source text, paths, hashes or general tracker publication.
    result = []
    for key, e in sorted(entries.items()):
        if e["restricted"] is not True or e["programme"] not in ("GEO", "WHALE"):
            raise ValueError("invalid restricted route")
        action = (
            "CONTINUE_EXISTING_SERIAL_STAGE_AND_RECONCILE"
            if e["programme"] == "GEO"
            else (
                "ORIGINAL_TEN_EXISTING_SCOPE_RECONCILE"
                if e.get("wave") == 1
                else FIRST_WAVE
            )
        )
        result.append(
            {
                "obligation": key,
                "programme": e["programme"],
                "owner": ROLES[e["programme"]],
                "action": action,
                "authority": "RESTRICTED_ROUTING_ONLY_NO_STAGE_RELEASE",
            }
        )
    return result


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--acceptance", type=Path, required=True)
    p.add_argument("--lane", choices=["general", "restricted"], required=True)
    p.add_argument("--registry", type=Path)
    a = p.parse_args()
    try:
        if a.acceptance.is_symlink() or not a.acceptance.is_file():
            raise ValueError("regular acceptance file required")
        raw = a.acceptance.read_bytes()
        register = json.loads(raw)
        entries = scope(register, a.lane)
        if a.lane == "restricted":
            output = {"lane": a.lane, "packages": restricted_routes(entries)}
        else:
            if a.registry is None:
                raise ValueError("general registry required")
            snapshot, counts = registry_counts(a.registry)
            live = observe(entries)
            packages = route(entries, live, counts)
            output = {
                "lane": a.lane,
                "registry_snapshot": snapshot,
                "acceptance_refresh": register["refresh"].get("at"),
                "observed_utc": live["observed_utc"],
                "base": live["base"],
                "open_prs": live["open_prs"],
                "packages": packages,
                "role_c_queue": integration_queue(packages, live),
                "counts": dict(Counter(x["action"] for x in packages)),
            }
        if (
            a.acceptance.is_symlink()
            or not a.acceptance.is_file()
            or a.acceptance.read_bytes() != raw
        ):
            raise ValueError("acceptance changed during routing")
        print(json.dumps(output, sort_keys=True, ensure_ascii=False))
        return 0
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ):
        print('{"status":"REFUSED","reason":"incomplete or changed routing inputs"}')
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
