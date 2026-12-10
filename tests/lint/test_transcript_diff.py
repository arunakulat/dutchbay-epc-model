"""Synthetic-only differential review controls for #2208 T02a."""

from __future__ import annotations

import dataclasses
import json
from typing import Any

import pytest

from scripts import transcript_diff as d
from scripts import transcript_ingest as t


def node(
    name: str, parent: str | None, children: list[str], role: str, text: str
) -> dict[str, Any]:
    return {
        "id": name,
        "parent": parent,
        "children": children,
        "message": {
            "id": "m-" + name,
            "author": {"role": role},
            "recipient": "all",
            "create_time": 1.0,
            "metadata": {},
            "content": {"content_type": "text", "parts": [text]},
        },
    }


def conversation(cid: str, current: str = "a2", **texts: str) -> dict[str, Any]:
    t_ = {"u": "please summarise", "a1": "first answer", "a2": "second answer"}
    t_.update(texts)
    return {
        "id": cid,
        "current_node": current,
        "mapping": {
            "root": node("root", None, ["u"], "system", "excluded"),
            "u": node("u", "root", ["a1", "a2"], "user", t_["u"]),
            "a1": node("a1", "u", [], "assistant", t_["a1"]),
            "a2": node("a2", "u", [], "assistant", t_["a2"]),
        },
    }


def receipt(*convs: dict[str, Any]) -> t.ImportReceipt:
    return t.normalize(json.dumps(list(convs)).encode())


def statuses(diff: d.DiffReceipt) -> dict[tuple[str, str], str]:
    return {(m.conversation_id, m.message_id): m.status for m in diff.messages}


def test_identical_receipts_are_unchanged_and_idempotent() -> None:
    r = receipt(conversation("c1"))
    diff = d.differential(r, r)
    assert set(statuses(diff).values()) == {"unchanged"}
    assert [c.status for c in diff.conversations] == ["present"]
    assert diff.conflict_count == 0
    assert diff == d.differential(r, receipt(conversation("c1")))
    assert diff.authority == "untrusted_unreviewed_private_candidate"
    assert diff.disposition == "review_required_no_automatic_apply"


def test_added_absent_and_conversation_states() -> None:
    prior = receipt(conversation("c1"), conversation("gone"))
    current = receipt(conversation("c1", current="a1"), conversation("new"))
    diff = d.differential(prior, current)
    conv = {c.conversation_id: c.status for c in diff.conversations}
    assert conv == {
        "c1": "current_node_changed",
        "gone": "absent_in_current",
        "new": "added",
    }
    s = statuses(diff)
    assert s[("gone", "m-u")] == "absent_in_current"
    assert s[("new", "m-u")] == "added"
    # Absent records are kept with their prior digest, never dropped.
    gone = [m for m in diff.messages if m.conversation_id == "gone"]
    assert len(gone) == 3 and all(m.prior_text_sha256 for m in gone)
    # Branch flips are flagged as branch state, not as supersession.
    assert s[("c1", "m-a1")] == "branch_changed"
    assert s[("c1", "m-a2")] == "branch_changed"


def test_edited_text_under_same_identity_is_a_conflict() -> None:
    prior = receipt(conversation("c1"))
    current = receipt(conversation("c1", a2="rewritten answer"))
    diff = d.differential(prior, current)
    changed = [m for m in diff.messages if m.status == "changed"]
    assert [(m.message_id, m.changed_fields) for m in changed] == [
        ("m-a2", ("text_sha256",))
    ]
    assert changed[0].prior_text_sha256 != changed[0].current_text_sha256
    assert diff.conflict_count == 1


def test_role_or_parent_change_is_a_conflict() -> None:
    prior = receipt(conversation("c1"))
    data = conversation("c1")
    data["mapping"]["a2"]["message"]["author"]["role"] = "user"
    diff = d.differential(prior, receipt(data))
    m = {x.message_id: x for x in diff.messages}["m-a2"]
    assert m.status == "changed" and m.changed_fields == ("role",)


def test_duplicate_text_across_identities_is_reported() -> None:
    current = receipt(
        conversation("c1", a1="same words"), conversation("c2", a2="same words")
    )
    diff = d.differential(current, current)
    dup = [x for x in diff.duplicate_texts if ("c1", "m-a1") in x.locators]
    assert dup and dup[0].locators == (("c1", "m-a1"), ("c2", "m-a2"))
    # The shared user prompt is also a duplicate; ordering is deterministic.
    assert list(diff.duplicate_texts) == sorted(
        diff.duplicate_texts, key=lambda x: x.text_sha256
    )


def test_output_is_sorted_independent_of_input_order() -> None:
    a = receipt(conversation("b"), conversation("a"))
    b = receipt(conversation("a"), conversation("b"))
    da, db = d.differential(a, a), d.differential(b, b)
    assert da.prior_source_sha256 != db.prior_source_sha256
    assert (da.conversations, da.messages, da.duplicate_texts) == (
        db.conversations,
        db.messages,
        db.duplicate_texts,
    )
    ids = [(m.conversation_id, m.message_id) for m in d.differential(a, a).messages]
    assert ids == sorted(ids)


def test_refuses_foreign_or_malformed_receipts() -> None:
    r = receipt(conversation("c1"))
    with pytest.raises(ValueError, match="not a normalized"):
        d.differential({"conversations": []}, r)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="schema"):
        d.differential(dataclasses.replace(r, schema="other.v9"), r)
    conv = r.conversations[0]
    dup_conv = dataclasses.replace(r, conversations=(conv, conv))
    with pytest.raises(ValueError, match="conversation identity"):
        d.differential(r, dup_conv)
    dup_msg = dataclasses.replace(conv, messages=conv.messages + conv.messages[:1])
    with pytest.raises(ValueError, match="message identity"):
        d.differential(r, dataclasses.replace(r, conversations=(dup_msg,)))
    stray = dataclasses.replace(conv.messages[0], conversation_id="other")
    bad = dataclasses.replace(conv, messages=(stray,) + conv.messages[1:])
    with pytest.raises(ValueError, match="another conversation"):
        d.differential(r, dataclasses.replace(r, conversations=(bad,)))


def test_module_has_no_io_surface() -> None:
    import inspect

    src = inspect.getsource(d)
    for token in ("open(", "print(", "subprocess", "socket", "requests", "os."):
        assert token not in src
