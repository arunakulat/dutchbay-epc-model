"""A country without a scenario of its own begins a new one, from its own pack (#3061)."""

from __future__ import annotations

import html
import io
import re
from pathlib import Path
from typing import Any, Callable, Dict, Iterator

import pytest

pytest.importorskip("httpx")

import yaml
from fastapi.testclient import TestClient
from openpyxl import load_workbook

import app.api.main as api_main
import app.models.new_scenario as new_scenario
from analytics.jurisdiction_packs.scenario_binding import (
    load_scenario_binding_registry,
)
from analytics.jurisdiction_packs.schema import load_registered_pack
from api.request_limits import check_request_limits
from app.api.auth import hash_password
from app.api.main import app
from app.api.workspaces_router import get_workspace_store, reset_workspace_store
from app.models.inputs import (
    NoOwnScenarioError,
    ProjectInputs,
    default_variant_for,
    scenario_form_values,
    scenario_jurisdiction,
    south_asia_countries,
    technology_catalog,
    variant_scenario_paths,
)
from app.models.new_scenario import (
    NEW_SCENARIO_CONFIG,
    NewScenarioError,
    build_scenario,
    check_draft,
    clean_answers,
    new_scenario_form,
)
from app.reports.report_orchestration import (
    ORDINARY_REPORT_SENSITIVITY_PROFILE,
    ReportSensitivityBundle,
    compute_report_sensitivity,
)
from app.services import run_finance_case
from app.services.saved_scenarios import (
    find_saved_scenario,
    list_saved_scenarios,
    save_scenario,
)
from app.workspace.store import WorkspaceConflictError

REPO = Path(__file__).resolve().parents[2]
_SECRET = "new-country-scenario-signing-secret-0123456789"
_PASSWORDS = {"owner": "owner-password-3061", "other": "other-password-3061"}
_HASHES = {name: hash_password(word) for name, word in _PASSWORDS.items()}

#: Test figures for a made-up plant; they are nobody's project.
SITE = dict(
    site_name="Test plant <1>", cod_year="2028", construction_years="2",
    project_life_years="25",
)  # fmt: skip
WIND = dict(wind_capacity_mw="10", wind_capacity_factor="28", wind_degradation="0.4")
SOLAR = dict(
    solar_capacity_mw="12", solar_capacity_factor="17", solar_degradation="0.5"
)
HYDRO = dict(
    hydro_sizing="capacity", mini_hydro_capacity_mw="8",
    mini_hydro_capacity_factor="48", mini_hydro_degradation="0.2",
)  # fmt: skip
BATTERY = dict(
    bess_power_mw="5", bess_energy_mwh="20", bess_fade="2", bess_availability="97",
    bess_revenue="energy_tariff", bess_price="9", bess_cycles="330",
    bess_efficiency="86", bess_contract_years="15", bess_capex_usd="4000000",
)  # fmt: skip
ENERGY = dict(ppa_price="6", ppa_term_years="25")
MONEY = dict(
    capex_total_usd="40000000", opex_annual_usd="900000", opex_escalation="2",
    revenue_levy="0", fx_start="85", fx_yearly_fall="5.89", cash_haircut="0",
)  # fmt: skip
LOAN = dict(
    debt_ratio="65", target_dscr="1.3", min_dscr="1.2", downside_energy="75",
    tenor_years="14", grace_years="2", local_loan_share="60", local_loan_rate="9",
    usd_loan_rate="6.5", upfront_fee="1", reserve_months="6", max_balloon="10",
    discount_rate="9",
)  # fmt: skip
TAX = dict(plant_share="75", tax_holiday_years="0")
COMMON = {**SITE, **MONEY, **LOAN, **TAX}
PLANTS: Dict[str, Dict[str, str]] = {
    "wind": {**WIND, **ENERGY},
    "solar": {**SOLAR, **ENERGY},
    "mini_hydro": {**HYDRO, **ENERGY},
    "bess": BATTERY,
    "hybrid": {
        **WIND, **SOLAR, **HYDRO, **BATTERY, **ENERGY,
        "part_wind": "on", "part_solar": "on", "part_mini_hydro": "on",
        "part_bess": "on",
    },
}  # fmt: skip
ALL_PAIRS = [
    (country, technology)
    for country in south_asia_countries()
    for technology in technology_catalog()
]


@pytest.fixture(autouse=True)
def _own_store(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("DUTCHBAY_WORKSPACE_DB_PATH", raising=False)
    reset_workspace_store()
    yield
    reset_workspace_store()


@pytest.fixture()
def sign_in(monkeypatch: pytest.MonkeyPatch) -> Callable[[str], TestClient]:
    monkeypatch.chdir(REPO)
    monkeypatch.delenv("DUTCHBAY_ENV", raising=False)
    monkeypatch.setenv("DUTCHBAY_JWT_SECRET", _SECRET)
    monkeypatch.setenv(
        "DUTCHBAY_API_USERS", ",".join(f"{n}:{h}" for n, h in _HASHES.items())
    )
    monkeypatch.setenv("DUTCHBAY_SCENARIO_OWNER", "owner")

    def _quick(scenario: Dict[str, Any]) -> ReportSensitivityBundle:
        return compute_report_sensitivity(
            scenario,
            profile=ORDINARY_REPORT_SENSITIVITY_PROFILE,
            tornado_computer=lambda _s: None,
            morris_computer=lambda _s, **_k: None,
            pawn_computer=lambda _s, **_k: None,
        )

    monkeypatch.setattr(api_main, "compute_report_sensitivity", _quick)

    def _client(name: str) -> TestClient:
        client = TestClient(app, follow_redirects=False)
        sent = client.post(
            "/login", data={"username": name, "password": _PASSWORDS[name]}
        )
        assert sent.status_code == 303
        return client

    return _client


def _answers(technology: str, **changed: str) -> Dict[str, str]:
    return {**COMMON, **PLANTS[technology], **changed}


def _build(technology: str = "hybrid", country: str = "BT", **changed: str) -> Any:
    form = new_scenario_form(country, technology)
    return build_scenario(form, clean_answers(form, _answers(technology, **changed)))


def _form(technology: str = "hybrid", country: str = "BT", **more: str) -> Any:
    return {"jurisdiction": country, "technology": technology, **more}


def _saved_id(response: Any) -> str:
    return str(response.headers["HX-Push-Url"].split("saved=")[1])


# --- Which scenario opens ------------------------------------------------------------


@pytest.mark.parametrize(("country", "technology"), ALL_PAIRS)
def test_a_country_opens_its_own_scenario_or_begins_a_new_one(
    country: str, technology: str, sign_in: Callable[[str], TestClient]
) -> None:
    client = sign_in("owner")
    page = client.get(
        "/wizard", params={"jurisdiction": country, "technology": technology}
    )
    try:
        variant = default_variant_for(technology, country)
    except NoOwnScenarioError:
        assert page.status_code == 303
        page = client.get(page.headers["location"])
        assert page.status_code == 200
        assert 'id="new-scenario-form"' in page.text
        assert "has no scenario of its own for this technology yet" in page.text
        # No figure is filled in: every number field is empty.
        numbers = re.findall(r'type="number"[^>]*value="([^"]*)"', page.text)
        assert numbers and not any(numbers)
    else:
        assert scenario_jurisdiction(variant) == country
        assert page.status_code == 200
        assert f'value="{variant}" selected' in page.text
    currency = south_asia_countries()[country]["functional_currency"]
    assert f"{currency}/kWh" in page.text
    assert currency == "LKR" or not re.search(r"\(LKR(/kWh| per )", page.text)


def test_every_offered_scenario_states_its_country_and_currency() -> None:
    countries = south_asia_countries()
    for variant, path in variant_scenario_paths().items():
        country = scenario_jurisdiction(variant)
        assert country in countries, variant
        fx = yaml.safe_load((REPO / path).read_text(encoding="utf-8"))["fx"]
        stated = fx.get("quote_currency", "LKR")
        assert stated == countries[country]["functional_currency"], variant


def test_a_chosen_scenario_decides_the_country(
    sign_in: Callable[[str], TestClient],
) -> None:
    page = sign_in("owner").get(
        "/wizard",
        params={
            "scenario_variant": "bhutan_mini_hydro_screening",
            "jurisdiction": "LK",
            "technology": "wind",
        },
    )
    assert "PPA price (BTN/kWh)" in page.text
    assert 'id="jurisdiction" name="jurisdiction">\n            <option value="BT"' in (
        page.text
    )


def test_a_hydro_edit_reaches_the_plant() -> None:
    variant = "bhutan_mini_hydro_screening"
    own = scenario_form_values(variant)
    sized = ProjectInputs(
        technology="mini_hydro",
        jurisdiction="BT",
        capacity_mw=own["capacity_mw"],
        hydro_gross_head_m=100,
        hydro_design_flow_m3s=10,
    ).to_scenario_config()
    block = sized["generation"]["technologies"]["mini_hydro"]
    assert block["capacity_mw"] == sized["project"]["capacity_mw"]
    assert block["capacity_mw"] != own["capacity_mw"]
    # The scenario's own capacity factor stays; none is made up.
    assert block["capacity_factor"] == own["capacity_factor"]
    assert run_finance_case(sized)["status"] == "success"


# --- What the scenario holds ---------------------------------------------------------


@pytest.mark.parametrize("technology", PLANTS)
def test_a_new_scenario_of_each_technology_runs(technology: str) -> None:
    result = run_finance_case(_build(technology))
    assert result["status"] == "success"
    assert result["kpis"]["project_npv"] is not None


@pytest.mark.parametrize(("country", "technology"), ALL_PAIRS)
def test_every_new_scenario_is_within_the_request_limits(
    country: str, technology: str, sign_in: Callable[[str], TestClient]
) -> None:
    sent = {**_form(technology, country), **_answers(technology)}
    client = sign_in("owner")
    for step in ("save", "run"):
        answer = client.post(f"/wizard/new-scenario/{step}", data=sent)
        assert answer.status_code == 200, answer.text
    # The same scenario may also be sent whole to the service.
    built = _build(technology, country)
    assert check_request_limits(built) is built


@pytest.mark.parametrize("country", south_asia_countries())
def test_jurisdiction_currency_and_tax_come_from_the_countrys_pack(
    country: str,
) -> None:
    entry = load_scenario_binding_registry().entry_for(country)
    assert entry is not None
    pack = load_registered_pack(country, entry.pack_version)
    built = _build(country=country)
    assert built["project"]["jurisdiction"] == country
    currency = south_asia_countries()[country]["functional_currency"]
    assert pack.functional_currency in (currency, None)
    assert built["fx"]["quote_currency"] == currency
    assert built["jurisdiction_pack"]["pack_id"] == pack.pack_id
    assert built["jurisdiction_pack"]["bankable"] is pack.bankable
    held = {p.scenario_key: p.value for p in pack.parameters}
    checked = [k for k in held if k.startswith("tax.") and k[4:] in built["tax"]]
    assert len(checked) >= 6
    for key in checked:
        assert built["tax"][key[4:]] == pytest.approx(float(held[key])), key


def test_a_hybrid_counts_every_part_it_has() -> None:
    built = _build()
    parts = built["generation"]["technologies"]
    assert set(parts) == {"wind", "solar", "mini_hydro", "bess_unit"}
    assert built["project"]["capacity_mw"] == 30.0
    assert built["project"]["capacity_factor"] == pytest.approx(
        (10 * 0.28 + 12 * 0.17 + 8 * 0.48) / 30
    )
    without = _build(part_mini_hydro="")
    assert set(without["generation"]["technologies"]) == {"wind", "solar", "bess_unit"}
    npv = [run_finance_case(c)["kpis"]["project_npv"] for c in (built, without)]
    assert npv[0] > npv[1]


def test_hydro_capacity_from_head_and_flow() -> None:
    built = _build(
        "mini_hydro", hydro_sizing="head_flow", hydro_gross_head_m="100",
        hydro_design_flow_m3s="10", hydro_head_loss="5", hydro_efficiency="80",
    )  # fmt: skip
    # 0.80 x 1000 kg/m3 x 9.80665 m/s2 x 95 m x 10 m3/s
    assert built["project"]["capacity_mw"] == pytest.approx(7.453054)


def test_percentages_are_stored_as_typed() -> None:
    built = _build()
    assert built["fx"]["annual_depr"] == 0.0589
    assert built["Financing_Terms"]["interest_rate_nominal"] == pytest.approx(0.08)
    # Output loss stays in per cent, as the engine reads it.
    assert built["generation"]["technologies"]["wind"]["degradation_pct"] == 0.4


# --- What is refused -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("changed", "problem"),
    [
        ({"debt_ratio": "nan"}, "finite"),
        ({"debt_ratio": "inf"}, "finite"),
        ({"debt_ratio": "sixty"}, "must be a number"),
        ({"debt_ratio": "0"}, "above 0"),
        ({"debt_ratio": "101"}, "at most 100"),
        ({"revenue_levy": "-1"}, "at least 0"),
        ({"tenor_years": "10.5"}, "whole number"),
        ({"bess_revenue": "free"}, "choose one"),
        ({"site_name": "x" * 201}, "at most 200"),
        ({"ppa_price": ""}, "is needed"),
        ({"usd_loan_rate": ""}, "is needed for that part"),
        (
            {"part_wind": "", "part_solar": "", "part_bess": ""},
            "at least 2 parts",
        ),
        ({"cod_year": "2001"}, "tax rules"),
    ],
)
def test_a_wrong_answer_is_named(changed: Dict[str, str], problem: str) -> None:
    with pytest.raises(NewScenarioError, match=problem):
        _build(**changed)


def test_a_draft_may_be_unfinished_but_not_wrong() -> None:
    form = new_scenario_form("BT", "hybrid")
    check_draft(form, clean_answers(form, {"site_name": "Half"}))
    with pytest.raises(NewScenarioError, match="at most 100"):
        check_draft(form, clean_answers(form, {"debt_ratio": "500"}))
    with pytest.raises(NewScenarioError, match="not a field"):
        clean_answers(form, {"tax.corporate_tax_rate": "0"})


def test_answers_that_do_not_apply_are_left_out() -> None:
    form = new_scenario_form("BT", "hybrid")
    kept = clean_answers(form, _answers("hybrid", part_wind=""))
    assert "wind_capacity_mw" not in kept
    assert "bess_capacity_charge" not in clean_answers(
        form, _answers("hybrid", bess_capacity_charge="5")
    )


def test_an_unknown_country_or_technology_is_refused(
    sign_in: Callable[[str], TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    client = sign_in("owner")
    for query in (
        "jurisdiction=XX&technology=wind",
        "jurisdiction=BT&technology=x",
        "",
    ):
        assert client.get(f"/wizard/new-scenario?{query}").status_code == 422
    unbound = south_asia_countries()
    unbound["BT"]["pack_bound"] = False
    monkeypatch.setattr(new_scenario, "south_asia_countries", lambda _root: unbound)
    with pytest.raises(NewScenarioError, match="no country pack"):
        new_scenario_form("BT", "wind")


@pytest.mark.parametrize(
    "text",
    [
        "schema_id: other\n",
        "schema_id: dutchbay.web_new_scenario.v1\nsteps: [{id: a}]\nparts: {}\n"
        "questions: [{id: q, step: b, type: text, label: Q}]\n",
    ],
)
def test_a_wrong_question_file_is_refused(text: str, tmp_path: Path) -> None:
    target = tmp_path / "new_scenario.yaml"
    with pytest.raises(ValueError, match="regular file"):
        new_scenario._spec(str(target))
    target.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="schema_id|not valid"):
        new_scenario._spec(str(target))


# --- Saving, reopening and running ---------------------------------------------------


def test_save_reopen_run_and_report(sign_in: Callable[[str], TestClient]) -> None:
    client = sign_in("owner")
    draft = client.post(
        "/wizard/new-scenario/save",
        data=_form(site_name="Half", part_wind="on", wind_capacity_mw="10"),
    )
    assert draft.status_code == 200
    assert "Some answers are still missing" in draft.text
    assert "only until it restarts" in draft.text
    scenario_id = _saved_id(draft)

    again = client.get(f"/wizard/new-scenario?saved={scenario_id}")
    assert re.search(r'id="wind_capacity_mw"[^>]*value="10"', again.text)

    unfinished = client.post(
        "/wizard/new-scenario/run",
        data=_form(site_name="Half", scenario_id=scenario_id),
    )
    assert unfinished.status_code == 422
    assert "Energy price" not in unfinished.text  # nothing to sell energy yet
    assert "at least 2 parts" in unfinished.text

    run = client.post(
        "/wizard/new-scenario/run",
        data=_form(scenario_id=scenario_id, **_answers("hybrid")),
    )
    assert run.status_code == 200, run.text
    assert _saved_id(run) == scenario_id
    assert html.escape(SITE["site_name"]) in run.text
    assert SITE["site_name"] not in run.text
    revision = re.search(r'name="revision_id" value="([^"]+)"', run.text)
    assert revision
    sent = {"scenario_id": scenario_id, "revision_id": revision[1]}

    report = client.post("/wizard/new-scenario/report.html", data=sent)
    assert report.status_code == 200
    assert "BTN 6/kWh" in report.text and "BTN 85/USD" in report.text
    assert "LKR" not in report.text and "rupee" not in report.text
    left_out = (
        "Limit on interest deductions: loan interest may be deducted only up to 30%"
    )
    for page in (again.text, run.text, report.text):
        assert left_out in page
    book = client.post("/wizard/new-scenario/report.xlsx", data=sent)
    assert book.status_code == 200
    held = load_workbook(io.BytesIO(book.content))["TaxRulesLeftOut"]
    assert any(str(cell.value).startswith(left_out) for cell in held["A"])
    pdf = client.post("/wizard/new-scenario/report.pdf", data=sent)
    assert pdf.status_code in (200, 503)

    # The first draft is unfinished, so its revision has no report.
    first = find_saved_scenario(get_workspace_store(), "owner", scenario_id)
    assert first is not None and first.revision == 2
    listing = client.get("/wizard").text
    assert listing.count(f"saved={scenario_id}") == 1


def test_another_users_scenario_is_as_if_it_did_not_exist(
    sign_in: Callable[[str], TestClient],
) -> None:
    owner, other = sign_in("owner"), sign_in("other")
    done = owner.post(
        "/wizard/new-scenario/run", data=_form("wind", **_answers("wind"))
    )
    scenario_id = _saved_id(done)
    revision = re.search(r'name="revision_id" value="([^"]+)"', done.text)
    assert revision
    assert scenario_id not in other.get("/wizard").text

    def _ask(client: TestClient, scenario: str, revision_id: str) -> Any:
        report = {"scenario_id": scenario, "revision_id": revision_id}
        form = _form("wind", scenario_id=scenario, **_answers("wind"))
        replies = [
            client.get(f"/wizard/new-scenario?saved={scenario}"),
            client.post("/wizard/new-scenario/save", data=form),
            client.post("/wizard/new-scenario/run", data=form),
            *(
                client.post(f"/wizard/new-scenario/report.{kind}", data=report)
                for kind in ("html", "pdf", "xlsx")
            ),
        ]
        return [(r.status_code, r.text) for r in replies]

    theirs = _ask(other, scenario_id, revision[1])
    assert theirs == _ask(other, "proj-none", "rev-none")
    assert {status for status, _ in theirs} == {404}
    assert list_saved_scenarios(get_workspace_store(), "other") == []


def test_a_saved_scenario_keeps_its_country(
    sign_in: Callable[[str], TestClient],
) -> None:
    client = sign_in("owner")
    saved = client.post("/wizard/new-scenario/save", data=_form(site_name="A"))
    moved = client.post(
        "/wizard/new-scenario/save",
        data=_form(country="NP", scenario_id=_saved_id(saved), site_name="A"),
    )
    assert moved.status_code == 404


def test_an_engine_refusal_still_tells_the_page_what_was_saved(
    sign_in: Callable[[str], TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    client = sign_in("owner")

    def _refuse(_inputs: Any) -> Any:
        raise api_main.HTTPException(status_code=503, detail="no room")

    monkeypatch.setattr(api_main, "build_case_surface", _refuse)
    reply = client.post(
        "/wizard/new-scenario/run", data=_form("wind", **_answers("wind"))
    )
    assert reply.status_code == 503 and "no room" in reply.text
    assert _saved_id(reply) in reply.text


def test_the_pages_need_a_signed_in_user_and_the_same_site(
    sign_in: Callable[[str], TestClient],
) -> None:
    anonymous = TestClient(app, follow_redirects=False)
    assert anonymous.get("/wizard/new-scenario").status_code == 303
    assert anonymous.post("/wizard/new-scenario/run").status_code == 303
    foreign = sign_in("owner").post(
        "/wizard/new-scenario/save",
        data=_form(site_name="A"),
        headers={"Origin": "https://elsewhere.example"},
    )
    assert foreign.status_code == 403


def test_saving_the_same_twice_adds_nothing_and_going_back_is_kept() -> None:
    store = get_workspace_store()
    form = new_scenario_form("BT", "wind")
    first = save_scenario(store, "owner", form, {"site_name": "A"})
    same = save_scenario(store, "owner", form, {"site_name": "A"}, previous=first)
    assert same == first
    second = save_scenario(store, "owner", form, {"site_name": "B"}, previous=first)
    back = save_scenario(store, "owner", form, {"site_name": "A"}, previous=second)
    assert back.revision == 3
    # The same save from a second tab gives the revision that is already there.
    twin = save_scenario(store, "owner", form, {"site_name": "B"}, previous=first)
    assert twin == second
    assert [s.name for s in list_saved_scenarios(store, "owner")] == ["A"]
    assert find_saved_scenario(
        store, "owner", first.scenario_id, first.revision_id
    ) == (first)
    assert find_saved_scenario(store, "owner", "other", first.revision_id) is None


def test_a_conflict_that_is_no_copy_is_not_hidden(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = get_workspace_store()

    def _conflict(_revision: Any) -> Any:
        raise WorkspaceConflictError("taken")

    monkeypatch.setattr(store, "record_case_revision", _conflict)
    with pytest.raises(WorkspaceConflictError):
        save_scenario(store, "owner", new_scenario_form("BT", "wind"), {})


def test_the_only_free_texts_are_a_name_and_a_place() -> None:
    # Nothing opens these two settings, so an answer can't name a file for the engine
    # (see FORMS in tests/api/test_scenario_paths.py).
    questions = yaml.safe_load(
        (Path(new_scenario.__file__).parents[2] / NEW_SCENARIO_CONFIG).read_text(
            encoding="utf-8"
        )
    )["questions"]
    texts = {q["path"] for q in questions if q["type"] == "text"}
    assert texts == {"project.name", "project.location"}
    assert {q["type"] for q in questions} <= {"text", "number", "whole", "choice"}
