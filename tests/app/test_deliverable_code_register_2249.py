"""Real Git object pins and closed receipt crosswalk; no execution inference."""

import json
import subprocess
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from analytics.emit_selection import EMIT_FLAGS
from scripts.ann_b_native_ledger import EMITTER_MODULES
from scripts.deliverable_code_register import (
    DeliverableRequirement,
    SourceBinding,
    build_deliverable_code_register,
    build_paired_deliverable_code_register,
)
from scripts.verify_native_artifact_receipt import (
    ArtifactReceiptError,
    capture_closed_native,
)
from tests.app import test_native_artifact_receipt_2170 as receipt_tests

example = receipt_tests.example


@pytest.fixture
def bound_example(tmp_path, example):
    root, expected, summary = example
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(repo), *args], text=True
        ).strip()

    git("init", "-q", "-b", "main")
    git("config", "user.name", "Synthetic Test")
    git("config", "user.email", "fixture@example.invalid")
    git("config", "commit.gpgsign", "false")
    git("config", "core.hooksPath", "/dev/null")
    for module in EMITTER_MODULES.values():
        p = repo / (module.replace(".", "/") + ".py")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("# synthetic producer identity\n")
    (repo / "scripts").mkdir()
    old_path = "scripts/historical.py"
    (repo / old_path).write_text("# original consumer\n")
    git("add", ".")
    git("commit", "-qm", "historical")
    old = git("rev-parse", "HEAD")
    old_binding = SourceBinding(old_path, old, git("rev-parse", f"{old}:{old_path}"))
    (repo / old_path).write_text("# changed consumer\n")
    base_path = "scripts/base_consumer.py"
    (repo / base_path).write_text("# base consumer\n")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    base_binding = SourceBinding(
        base_path, base, git("rev-parse", f"{base}:{base_path}")
    )
    git("switch", "-qc", "candidate")
    candidate_path = "scripts/candidate.py"
    (repo / candidate_path).write_text("# candidate consumer\n")
    (repo / "scripts/symlink.py").symlink_to("candidate.py")
    git("add", ".")
    git("commit", "-qm", "candidate")
    candidate = git("rev-parse", "HEAD")
    candidate_binding = SourceBinding(
        candidate_path, candidate, git("rev-parse", f"{candidate}:{candidate_path}")
    )
    symlink_binding = SourceBinding(
        "scripts/symlink.py",
        candidate,
        git("rev-parse", f"{candidate}:scripts/symlink.py"),
    )
    # Working-copy bytes are not the source authority.
    (repo / base_path).write_text("# dirty local bytes\n")
    identity = expected.run_identity.model_copy(update={"git_sha": base})
    expected = expected.model_copy(update={"run_identity": identity})
    summary["run_manifest"] = identity.model_dump()
    (root / "summary.json").write_text(json.dumps(summary))
    receipt = capture_closed_native(root, expected)
    return (
        repo,
        root,
        expected,
        receipt,
        base,
        base_binding,
        old_binding,
        candidate_binding,
        symlink_binding,
    )


def _build(fixture, requirements, **kwargs):
    repo, root, expected, receipt, base, *_ = fixture
    return build_deliverable_code_register(
        repo,
        root,
        receipt.canonical_bytes(),
        trusted_receipt_sha256=kwargs.get("pin", receipt.digest()),
        expected=expected,
        base_commit=kwargs.get("base", base),
        requirements=requirements,
    )


def test_register_complete_inventory_and_availability(bound_example):
    *_, base_binding, old_binding, candidate_binding, _ = bound_example
    requirements = (
        DeliverableRequirement(
            "V7-base", "emit_lender_report", ("lender_report.pdf",), base_binding
        ),
        DeliverableRequirement(
            "V7-historical", "emit_lender_report", ("lender_report.pdf",), old_binding
        ),
        DeliverableRequirement(
            "V7-candidate",
            "emit_lender_report",
            ("lender_report.html",),
            candidate_binding,
        ),
        DeliverableRequirement("V7-missing", "emit_lender_report", ("missing.xlsx",)),
        DeliverableRequirement("V7-off", "emit_grid_screen", ("grid.pdf",)),
    )
    result = _build(bound_example, requirements)
    assert result == _build(bound_example, tuple(reversed(requirements)))
    assert set(result["emitters"]) == set(EMITTER_MODULES)
    assert (
        sum(
            x["producer_evidence"] == "VERIFIED_DIRECT_EMITTER_ARTIFACTS"
            for x in result["emitters"].values()
        )
        == 1
    )
    assert len(result["artifacts"]) == 4
    rows = {x["deliverable_id"]: x for x in result["deliverables"]}
    assert rows["V7-base"]["consumer"]["availability"] == "EXACT_AT_PINNED_BASE"
    assert (
        rows["V7-historical"]["consumer"]["availability"]
        == "ANCESTOR_REVISION_NOT_AT_BASE"
    )
    assert (
        rows["V7-candidate"]["consumer"]["availability"]
        == "NON_ANCESTRAL_REVISION_NOT_AT_BASE"
    )
    assert rows["V7-candidate"]["consumer"]["invocation"] == "NOT_OBSERVED"
    assert rows["V7-missing"]["artifact_evidence"] == "MISSING_REQUIRED_ARTIFACTS"
    assert rows["V7-off"]["artifact_evidence"] == "EMITTER_OFF"
    assert rows["V7-off"]["consumer"]["availability"] == "UNMAPPED"
    assert {x["path"] for x in result["artifacts"] if x["emitter_flag"] is None} == {
        "summary.json",
        "kpis.json",
    }
    assert all(x["semantic_parity"] == "NOT_ESTABLISHED" for x in rows.values())
    assert (
        not result["finance_eligible"]
        and result["effective_run_status"] == "NOT_ESTABLISHED"
    )


@pytest.mark.parametrize(
    "kind",
    [
        "wrong_owner",
        "core_owner",
        "duplicate",
        "wrong_blob",
        "missing_commit",
        "symlink",
        "receipt_pin",
        "changed_file",
        "empty",
    ],
)
def test_register_refusals(bound_example, kind):
    (
        repo,
        root,
        expected,
        receipt,
        base,
        base_binding,
        old_binding,
        candidate_binding,
        symlink_binding,
    ) = bound_example
    req = DeliverableRequirement(
        "V7", "emit_lender_report", ("lender_report.pdf",), base_binding
    )
    reqs = (req,)
    kwargs: dict[str, Any] = {}
    if kind == "wrong_owner":
        reqs = (replace(req, emitter_flag="emit_grid_screen"),)
    elif kind == "core_owner":
        reqs = (replace(req, required_artifacts=("summary.json",)),)
    elif kind == "duplicate":
        reqs = (req, replace(req, deliverable_id="v7"))
    elif kind == "wrong_blob":
        reqs = (replace(req, consumer=replace(base_binding, blob="0" * 40)),)
    elif kind == "missing_commit":
        kwargs["base"] = "0" * 40
    elif kind == "symlink":
        reqs = (replace(req, consumer=symlink_binding),)
    elif kind == "receipt_pin":
        kwargs["pin"] = "0" * 64
    elif kind == "changed_file":
        (root / "lender_report.pdf").write_bytes(b"changed")
    else:
        reqs = ()
    with pytest.raises((ValueError, ArtifactReceiptError)):
        _build(bound_example, reqs, **kwargs)


@pytest.mark.parametrize("paths", [("../x.pdf",), ("a.pdf", "A.pdf"), (), ("/a.pdf",)])
def test_invalid_declared_artifact_paths(paths):
    with pytest.raises(ValueError):
        DeliverableRequirement("V7", "emit_lender_report", paths)


def test_invalid_code_pin():
    with pytest.raises(ValueError, match="invalid Git object pin"):
        SourceBinding("scripts/consumer.py", "main", "a" * 40)
    with pytest.raises(ValueError, match="invalid Python source path"):
        SourceBinding("../consumer.py", "b" * 40, "a" * 40)


@pytest.mark.parametrize("seed", [None, 71])
@pytest.mark.parametrize("plot_declared", [False, True])
def test_paired_register(bound_example, tmp_path, monkeypatch, seed, plot_declared):
    from scripts.verify_native_artifact_receipt import capture_closed_pair

    repo, _, _, _, base, base_binding, *_ = bound_example
    # Reuse the canonical fixture, supplying a real exact Git commit before
    # any producer, workbook, or receipt bytes are generated.
    identity_class = receipt_tests.ReceiptRunIdentity
    with monkeypatch.context() as patch:
        patch.setattr(
            receipt_tests,
            "ReceiptRunIdentity",
            lambda **kwargs: identity_class(**{**kwargs, "git_sha": base}),
        )
        pair_fixture = receipt_tests.pair_example.__wrapped__(
            tmp_path, SimpleNamespace(param=seed)
        )
    root, expected = receipt_tests.closed_pair_example.__wrapped__(pair_fixture)
    if plot_declared:
        plans = tuple(
            (
                e.model_copy(
                    update={
                        "artifact_paths": tuple(
                            sorted((*e.artifact_paths, expected.plot_path))
                        )
                    }
                )
                if e.flag == "emit_capital_risk_report"
                else e
            )
            for e in expected.native.emitters
        )
        expected = expected.model_copy(
            update={"native": expected.native.model_copy(update={"emitters": plans})}
        )
        summary_path = root / "summary.json"
        summary = json.loads(summary_path.read_bytes())
        summary["emitter_receipt"]["outcomes"]["emit_capital_risk_report"][
            "artifact_paths"
        ].append(str(root / expected.plot_path))
        summary_path.write_text(json.dumps(summary))
    receipt = capture_closed_pair(root, expected)
    requirements = (
        DeliverableRequirement(
            "risk",
            "emit_capital_risk_report",
            (expected.plot_path, expected.pair.html_path),
            base_binding,
        ),
        DeliverableRequirement(
            "workbook",
            "emit_executive_workbook",
            (
                expected.pair.workbook_path,
                expected.workbook_receipt_path,
                expected.pair_receipt_path,
            ),
        ),
        DeliverableRequirement("missing", "emit_grid_screen", ("grid.pdf",)),
    )
    kwargs = dict(
        trusted_receipt_sha256=receipt.digest(),
        expected=expected,
        base_commit=base,
        requirements=requirements,
    )
    result = build_paired_deliverable_code_register(
        repo, root, receipt.canonical_bytes(), **kwargs
    )
    assert result["receipt_family"] == "closed_pair"
    assert len(result["artifacts"]) == len(expected.native.artifact_paths)
    assert len(result["emitters"]) == len(EMITTER_MODULES) == len(EMIT_FLAGS)
    assert (
        result["emitters"]["emit_capital_risk_report"]["artifact_paths"].count(
            expected.plot_path
        )
        == 1
    )
    plot = next(a for a in result["artifacts"] if a["path"] == expected.plot_path)
    assert (
        plot["emitter_flag"] == "emit_capital_risk_report"
        and plot["mapped_to_deliverable"]
    )
    assert result["cohort_content_id"] == expected.pair.cohort_content_id
    assert (
        not result["finance_eligible"]
        and result["common_execution_authority"] == "NOT_ESTABLISHED"
    )
    assert {
        r["deliverable_id"]: r["artifact_evidence"] for r in result["deliverables"]
    } == {
        "risk": "VERIFIED_ASSIGNED_ARTIFACTS",
        "workbook": "VERIFIED_ASSIGNED_ARTIFACTS",
        "missing": "EMITTER_OFF",
    }
    with pytest.raises(ValueError, match="another producer"):
        build_paired_deliverable_code_register(
            repo,
            root,
            receipt.canonical_bytes(),
            **{
                **kwargs,
                "requirements": (
                    DeliverableRequirement(
                        "wrong", "emit_executive_workbook", (expected.plot_path,)
                    ),
                ),
            },
        )
    with pytest.raises(ArtifactReceiptError):
        build_paired_deliverable_code_register(
            repo,
            root,
            receipt.canonical_bytes(),
            **{**kwargs, "trusted_receipt_sha256": "0" * 64},
        )
    (root / expected.plot_path).write_bytes(b"tampered plot")
    with pytest.raises(ArtifactReceiptError):
        build_paired_deliverable_code_register(
            repo, root, receipt.canonical_bytes(), **kwargs
        )


def test_standalone_actual_reports(tmp_path, monkeypatch):
    from dataclasses import replace
    from datetime import date
    from fractions import Fraction
    from hashlib import sha256
    from pathlib import Path

    from app.reports import (
        ann_c_joint_emit,
        ann_c_lifecycle_emit,
        independent_entity_accounting_emit,
    )
    from finance.ann_c_accounting_risk import SyntheticAccountingStress
    from scripts.deliverable_code_register import (
        StandaloneRequirement,
        build_entity_deliverable_register,
        build_joint_deliverable_register,
        build_lifecycle_deliverable_register,
    )
    from tests.analytics.test_ann_c_joint_mc_2249 import case
    from tests.finance.test_independent_entity_accounting_2249 import (
        case as entity_case,
    )

    repo = Path(__file__).resolve().parents[2]

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(repo), *args], text=True
        ).strip()

    base = git("rev-parse", "HEAD")
    cfg, plan = case()
    j, life, entity = (tmp_path / n for n in ("joint", "life", "entity"))
    jr = ann_c_joint_emit.emit_joint_ann_report(cfg, plan, j, n_trials=2, seed=2249)
    lr = ann_c_lifecycle_emit.emit_lifecycle_accounting(
        cfg,
        replace(plan, accounting_stress=SyntheticAccountingStress()),
        life,
        trials=2,
        seed=2249,
    )
    ep = entity_case()
    draws = (("a", Fraction(0)), ("b", Fraction(1, 100)))
    er = independent_entity_accounting_emit.emit_independent_accounts(
        ep, draws, entity, issue_date=date(2026, 12, 14)
    )
    families = (
        (
            "ann_c_joint",
            ann_c_joint_emit,
            j,
            jr,
            build_joint_deliverable_register,
            {
                "expected_binding": jr["input_binding_sha256"],
                "expected_cohort": jr["canonical_cohort_content_id"],
            },
            jr["run_manifest"]["git_sha"],
        ),
        (
            "ann_c_lifecycle",
            ann_c_lifecycle_emit,
            life,
            lr,
            build_lifecycle_deliverable_register,
            {
                "expected_binding": lr["source_binding_sha256"],
                "expected_cohort": lr["cohort"],
            },
            lr["source_run_manifest"]["git_sha"],
        ),
        (
            "independent_entity",
            independent_entity_accounting_emit,
            entity,
            er,
            build_entity_deliverable_register,
            {"plan": ep, "draws": draws},
            base,
        ),
    )
    for family, module, root, r, build, params, commit in families:
        path = module.__name__.replace(".", "/") + ".py"
        producer = SourceBinding(path, commit, git("rev-parse", f"{commit}:{path}"))
        requirements = (
            StandaloneRequirement("report", tuple(module.FILES), producer),
            StandaloneRequirement("missing", ("missing.pdf",)),
        )
        kwargs = {
            **params,
            "trusted_receipt_sha256": r["receipt_sha256"],
            "producer": producer,
            "base_commit": base,
            "requirements": requirements,
        }
        result = build(repo, root, **kwargs)
        assert (
            result["receipt_family"] == family
            and len(result["artifacts"]) == len(module.FILES) + 1
        )
        assert result["producer"]["source_authority"] == (
            "CALLER_DECLARED_NOT_RECEIPT_BOUND"
            if family == "independent_entity"
            else "RECEIPT_MANIFEST_GIT_MATCH"
        )
        assert (
            result["producer"]["invocation"] == "NOT_OBSERVED"
            and not result["finance_eligible"]
        )
        assert result["common_execution_authority"] == "NOT_ESTABLISHED"
        assert (
            next(x for x in result["deliverables"] if x["deliverable_id"] == "missing")[
                "artifact_evidence"
            ]
            == "MISSING_REQUIRED_ARTIFACTS"
        )
        assert not next(a for a in result["artifacts"] if a["path"] == module.RECEIPT)[
            "mapped_to_deliverable"
        ]
        with pytest.raises(ValueError, match="duplicate deliverable"):
            build(
                repo,
                root,
                **{**kwargs, "requirements": (requirements[0], requirements[0])},
            )
        with pytest.raises(ValueError, match="wrong standalone producer path"):
            build(
                repo,
                root,
                **{
                    **kwargs,
                    "producer": replace(
                        producer, path="scripts/deliverable_code_register.py"
                    ),
                },
            )
        with pytest.raises(ValueError):
            build(repo, root, **{**kwargs, "trusted_receipt_sha256": "0" * 64})
        if family == "ann_c_lifecycle":
            with pytest.raises(ValueError, match="cohort mismatch"):
                build(repo, root, **{**kwargs, "expected_cohort": "wrong"})
        rp = root / module.RECEIPT
        raw_receipt = rp.read_bytes()
        bad = json.loads(raw_receipt)
        bad["synthetic_only"] = False
        rp.write_text(json.dumps(bad))
        with pytest.raises(ValueError, match="not held synthetic"):
            build(
                repo,
                root,
                **{
                    **kwargs,
                    "trusted_receipt_sha256": sha256(rp.read_bytes()).hexdigest(),
                },
            )
        rp.write_bytes(raw_receipt)
        f = root / module.FILES[1]
        raw = f.read_bytes()
        name = {
            "ann_c_joint": "verify_joint_ann_report",
            "ann_c_lifecycle": "verify_lifecycle_accounting",
            "independent_entity": "verify_independent_accounts",
        }[family]
        verifier = getattr(module, name)

        def change_after(*args, _verify=verifier, _file=f, _raw=raw, **kw):
            receipt = _verify(*args, **kw)
            _file.write_bytes(_raw + b" changed")
            return receipt

        with monkeypatch.context() as patch:
            patch.setattr(module, name, change_after)
            with pytest.raises(ValueError, match="changed after verification"):
                build(repo, root, **kwargs)
        f.write_bytes(raw)


def test_section_census(bound_example):
    from hashlib import sha256

    from analytics.feasibility_report_contract.taxonomy_identity import (
        FEASIBILITY_SECTION_IDS,
    )
    from scripts.deliverable_code_register import (
        DeliverableReference,
        SectionRequirements,
        build_section_requirement_census,
    )

    result = _build(
        bound_example,
        (
            DeliverableRequirement(
                "observed", "emit_lender_report", ("lender_report.pdf",)
            ),
            DeliverableRequirement("gap", "emit_lender_report", ("missing.xlsx",)),
            DeliverableRequirement(
                "unused", "emit_lender_report", ("lender_report.html",)
            ),
        ),
    )

    def encode(value):
        raw = json.dumps(value).encode()
        return {
            "register_bytes": {"native": raw},
            "trusted_register_sha256": {"native": sha256(raw).hexdigest()},
        }

    declarations = (
        SectionRequirements(
            FEASIBILITY_SECTION_IDS[0], (DeliverableReference("native", "observed"),)
        ),
        SectionRequirements(
            FEASIBILITY_SECTION_IDS[1], (DeliverableReference("native", "gap"),)
        ),
        SectionRequirements(
            FEASIBILITY_SECTION_IDS[2], (DeliverableReference("other", "not-present"),)
        ),
        SectionRequirements(FEASIBILITY_SECTION_IDS[3], ()),
    )
    census = build_section_requirement_census(
        declarations=declarations, **encode(result)
    )
    assert [s["section_id"] for s in census["sections"]] == list(
        FEASIBILITY_SECTION_IDS
    )
    assert [s["census_status"] for s in census["sections"][:5]] == [
        "DECLARED_LINKS_OBSERVED",
        "OBSERVED_ARTIFACT_GAPS",
        "MISSING_OBSERVATIONS",
        "DECLARED_EMPTY",
        "NO_DECLARATION",
    ]
    assert census["unmapped_observations"] == [
        {"register_id": "native", "deliverable_id": "unused"}
    ]
    assert not census["finance_eligible"] and all(
        s["qualification"] == "NOT_ESTABLISHED" and s["applicability"] == "NOT_ASSESSED"
        for s in census["sections"]
    )
    assert census == build_section_requirement_census(
        declarations=tuple(reversed(declarations)), **encode(result)
    )
    with pytest.raises(ValueError, match="duplicate section declaration"):
        build_section_requirement_census(
            declarations=declarations + (declarations[0],), **encode(result)
        )
    with pytest.raises(ValueError, match="unknown taxonomy"):
        SectionRequirements("unknown", ())
    with pytest.raises(ValueError, match="duplicate section reference"):
        SectionRequirements(FEASIBILITY_SECTION_IDS[0], declarations[0].references * 2)
    with pytest.raises(ValueError, match="digest mismatch"):
        build_section_requirement_census(
            declarations=declarations,
            register_bytes=encode(result)["register_bytes"],
            trusted_register_sha256={"native": "0" * 64},
        )
    with pytest.raises(ValueError, match="pin inventory"):
        build_section_requirement_census(
            declarations=declarations,
            register_bytes={},
            trusted_register_sha256={"native": "0" * 64},
        )
    for mutation in (
        "promoted",
        "duplicate",
        "bad_status",
        "contradiction",
        "missing_rows",
    ):
        bad = json.loads(json.dumps(result))
        if mutation == "promoted":
            bad["finance_eligible"] = True
        elif mutation == "duplicate":
            bad["deliverables"].append(bad["deliverables"][0])
        elif mutation == "bad_status":
            bad["deliverables"][0]["artifact_evidence"] = "APPROVED"
        elif mutation == "contradiction":
            bad["deliverables"][0]["artifact_evidence"] = "VERIFIED_ASSIGNED_ARTIFACTS"
            bad["deliverables"][0]["missing_required_artifacts"] = ["missing.xlsx"]
        else:
            del bad["deliverables"]
        with pytest.raises(ValueError):
            build_section_requirement_census(declarations=declarations, **encode(bad))
    for raw in (b'{"schema":1,"schema":2}', b'{"schema":NaN}'):
        with pytest.raises(ValueError):
            build_section_requirement_census(
                declarations=(),
                register_bytes={"native": raw},
                trusted_register_sha256={"native": sha256(raw).hexdigest()},
            )
