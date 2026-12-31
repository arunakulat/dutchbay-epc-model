"""Each web user sees only their own scenarios, on every route (#3061)."""

from __future__ import annotations

from typing import Any, Callable, Dict, Iterator, Optional

import pytest
import yaml
from fastapi.testclient import TestClient

from api.path_safety import REPO_ROOT
from app.api.auth import create_access_token, hash_password
from app.api.main import app
from app.api.scenario_access import (
    SCENARIO_OWNER_ENV,
    committed_scenario_owner,
    may_use_committed_scenarios,
)
from app.api.workspaces_router import reset_workspace_store
from app.models.inputs import scenario_form_values, variant_scenario_paths

_SECRET = "own-scenarios-only-test-secret-0123456789"
_HASH = hash_password("x")
_LENDER = "scenarios/dutchbay_lendercase_2025Q4.yaml"
_INPUTS = {"scenario_variant": "lendercase", **scenario_form_values("lendercase")}
_WIND_JOB: Dict[str, Any] = {
    "inputs": _INPUTS,
    "site_lat": 8.0,
    "site_lon": 80.0,
    "turbine_model": "EN182-7.8",
    "num_turbines": 2,
    "hub_height_m": 120.0,
    "resource_mode": "weibull",
    "weibull_a": 8.0,
    "weibull_k": 2.0,
}
_CASE_ROUTES = [
    "/v1/cases",
    "/v1/cases/surface",
    "/v1/cases/report.html",
    "/v1/cases/report.pdf",
    "/v1/cases/report.xlsx",
]
_WIZARD_ROUTES = [
    "/wizard/run",
    "/wizard/report.html",
    "/wizard/report.pdf",
    "/wizard/report.xlsx",
]


@pytest.fixture(autouse=True)
def _accounts(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.chdir(REPO_ROOT)
    monkeypatch.delenv("DUTCHBAY_ENV", raising=False)
    monkeypatch.delenv("DUTCHBAY_WORKSPACE_DB_PATH", raising=False)
    monkeypatch.setenv("DUTCHBAY_JWT_SECRET", _SECRET)
    monkeypatch.setenv("DUTCHBAY_API_USERS", f"first:{_HASH},second:{_HASH}")
    monkeypatch.setenv(SCENARIO_OWNER_ENV, "first")
    reset_workspace_store()
    yield
    reset_workspace_store()


@pytest.fixture()
def as_user() -> Callable[[str], TestClient]:
    def _client(name: str) -> TestClient:
        token = create_access_token(name, secret=_SECRET)
        client = TestClient(
            app, follow_redirects=False, headers={"Authorization": f"Bearer {token}"}
        )
        client.cookies.set("dutchbay_session", token)
        return client

    return _client


def _same_but_for_the_name(one: Any, other: Any, name: str, none: str) -> None:
    assert one.status_code == other.status_code
    assert 400 <= one.status_code < 500
    assert one.text.replace(name, none) == other.text


# --- Whose the committed scenarios are -----------------------------------------------


@pytest.mark.parametrize(
    ("named", "users", "owner"),
    [
        ("second", "first,second", "second"),
        ("", "first", "first"),
        ("", "first,second", None),
        ("", "", None),
    ],
)
def test_the_setting_names_the_owner_and_a_single_account_needs_none(
    named: str, users: str, owner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(SCENARIO_OWNER_ENV, named)
    monkeypatch.setenv(
        "DUTCHBAY_API_USERS", ",".join(f"{u}:h" for u in users.split(",") if u)
    )
    assert committed_scenario_owner() == owner


def test_nothing_is_limited_outside_a_web_request() -> None:
    assert may_use_committed_scenarios()
    assert "lendercase" in variant_scenario_paths()


def test_a_route_that_names_no_user_gets_no_scenarios(
    as_user: Callable[[str], TestClient],
) -> None:
    seen = []

    @app.get("/_probe_3061")
    def probe() -> None:
        seen.append(variant_scenario_paths())

    try:
        assert as_user("first").get("/_probe_3061").status_code == 200
    finally:
        app.router.routes.pop()
    assert seen == [{}]
    assert may_use_committed_scenarios()


# --- The pages -----------------------------------------------------------------------


def test_the_wizard_lists_the_committed_scenarios_for_their_owner_only(
    as_user: Callable[[str], TestClient],
) -> None:
    owner = as_user("first").get("/wizard")
    other = as_user("second").get("/wizard")
    assert owner.status_code == other.status_code == 200
    for name in variant_scenario_paths():
        assert f'value="{name}"' in owner.text
        assert name not in other.text
    assert "Begin a new scenario" in other.text


def test_the_wizard_begins_a_new_scenario_for_a_user_without_one(
    as_user: Callable[[str], TestClient],
) -> None:
    asked = {"jurisdiction": "LK", "technology": "wind"}
    assert as_user("first").get("/wizard", params=asked).status_code == 200
    other = as_user("second")
    sent = other.get("/wizard", params=asked)
    assert sent.status_code == 303
    assert other.get(sent.headers["location"]).status_code == 200


def test_opening_someone_elses_scenario_answers_as_for_none(
    as_user: Callable[[str], TestClient],
) -> None:
    client = as_user("second")
    held = client.get("/wizard", params={"scenario_variant": "lendercase"})
    none = client.get("/wizard", params={"scenario_variant": "nosuchcase"})
    assert held.status_code == 404
    _same_but_for_the_name(held, none, "lendercase", "nosuchcase")


@pytest.mark.parametrize("route", _WIZARD_ROUTES)
@pytest.mark.parametrize("multi", [False, True])
def test_the_wizard_runs_and_downloads_answer_as_for_none(
    route: str, multi: bool, as_user: Callable[[str], TestClient]
) -> None:
    client = as_user("second")
    form = {**_INPUTS, **({"technology": "wind"} if multi else {})}
    held = client.post(route, data=form)
    none = client.post(route, data={**form, "scenario_variant": "nosuchcase"})
    assert held.status_code == 422
    _same_but_for_the_name(held, none, "lendercase", "nosuchcase")


# --- /v1 ----------------------------------------------------------------------------


@pytest.mark.parametrize("route", _CASE_ROUTES)
@pytest.mark.parametrize("multi", [False, True])
def test_the_case_routes_answer_as_for_none(
    route: str, multi: bool, as_user: Callable[[str], TestClient]
) -> None:
    client = as_user("second")
    body = {**_INPUTS, **({"technology": "wind"} if multi else {})}
    held = client.post(route, json=body)
    none = client.post(route, json={**body, "scenario_variant": "nosuchcase"})
    assert held.status_code == 422
    _same_but_for_the_name(held, none, "lendercase", "nosuchcase")
    assert not any(name in none.text for name in variant_scenario_paths())


def test_no_scenario_is_chosen_for_a_user_who_does_not_own_it(
    as_user: Callable[[str], TestClient],
) -> None:
    sent = as_user("second").post(
        "/v1/cases", json={"technology": "wind", "jurisdiction": "LK"}
    )
    assert sent.status_code == 422
    assert "no wind scenario of its own" in sent.text


def test_the_owner_runs_a_case(as_user: Callable[[str], TestClient]) -> None:
    sent = as_user("first").post("/v1/cases", json=_INPUTS)
    assert sent.status_code == 200, sent.text


@pytest.mark.parametrize(
    ("route", "body"),
    [
        ("/v1/run-pipeline", {}),
        ("/v1/sensitivity/run-tornado/", {"parameters": []}),
    ],
)
def test_a_path_to_a_committed_scenario_answers_as_for_none(
    route: str, body: Dict[str, Any], as_user: Callable[[str], TestClient]
) -> None:
    client = as_user("second")
    missing = _LENDER.replace("lendercase", "nosuchcase")
    held = client.post(route, json={**body, "config_path": _LENDER})
    none = client.post(route, json={**body, "config_path": missing})
    assert held.status_code == 400
    _same_but_for_the_name(held, none, _LENDER, missing)


def test_the_owner_runs_a_committed_scenario_by_its_path(
    as_user: Callable[[str], TestClient],
) -> None:
    sent = as_user("first").post("/v1/run-pipeline", json={"config_path": _LENDER})
    assert sent.status_code == 200, sent.text


@pytest.mark.parametrize(
    "place", [_LENDER, _LENDER.upper(), f"./config/../{_LENDER}", "inputs/none.json"]
)
def test_an_own_scenario_cannot_name_the_owners_files(
    place: str, as_user: Callable[[str], TestClient]
) -> None:
    config = {"name": "mine", "resource": {"aep_summary_path": place}}
    client = as_user("second")
    by_config = client.post("/v1/run-pipeline", json={"config": config})
    by_override = client.post(
        "/v1/run-pipeline",
        json={"config": {"name": "mine"}, "overrides": {"resource.x": [place]}},
    )
    for sent in (by_config, by_override):
        assert sent.status_code == 400
        assert "does not exist" in sent.text


def test_an_own_scenario_sent_whole_still_runs(
    as_user: Callable[[str], TestClient],
) -> None:
    path = REPO_ROOT / "scenarios" / "bhutan_mini_hydro_screening.yaml"
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    sent = as_user("second").post("/v1/run-pipeline", json={"config": config})
    assert sent.status_code == 200, sent.text


@pytest.mark.parametrize(
    ("route", "wrap"),
    [
        ("/v1/jobs", lambda wind: wind),
        ("/v1/jobs/analysis", lambda wind: {"analysis_type": "tornado", "wind": wind}),
    ],
)
def test_the_jobs_answer_as_for_none(
    route: str, wrap: Any, as_user: Callable[[str], TestClient]
) -> None:
    client = as_user("second")
    unknown = {**_WIND_JOB, "inputs": {**_INPUTS, "scenario_variant": "nosuchcase"}}
    held = client.post(route, json=wrap(_WIND_JOB))
    none = client.post(route, json=wrap(unknown))
    assert held.status_code == 422
    assert "unknown scenario" in held.text
    _same_but_for_the_name(held, none, "lendercase", "nosuchcase")


@pytest.mark.parametrize("as_override", [False, True])
@pytest.mark.parametrize(
    ("place", "owner_refused", "other_status"),
    [
        # Outside the scenario folders: refused for everyone, by the check on places.
        ("../outside.yaml", True, 422),
        ("pyproject.toml", True, 422),
        # In the owner's folders: only the owner may name it.
        (_LENDER, False, 400),
        # Shared settings: open to every account.
        ("config/defaults.yaml", False, None),
    ],
)
def test_the_check_on_places_and_the_check_on_accounts_both_hold(
    place: str,
    owner_refused: bool,
    other_status: Optional[int],
    as_override: bool,
    as_user: Callable[[str], TestClient],
) -> None:
    path = REPO_ROOT / "scenarios" / "bhutan_mini_hydro_screening.yaml"
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    # No reader knows this setting, so only the two checks can refuse it.
    named = {"a_new_block.a_new_file": place}
    body = (
        {"config": config, "overrides": named}
        if as_override
        else {"config": {**config, "a_new_block": {"a_new_file": place}}}
    )
    by_owner = as_user("first").post("/v1/run-pipeline", json=body)
    by_other = as_user("second").post("/v1/run-pipeline", json=body)
    places, accounts = "may only name files", "does not exist"
    assert (places in by_owner.text) is owner_refused, by_owner.text
    assert accounts not in by_owner.text
    assert (places in by_other.text) is (other_status == 422), by_other.text
    assert (accounts in by_other.text) is (other_status == 400), by_other.text
    if owner_refused:
        assert by_owner.status_code == 422
    if other_status is not None:
        assert by_other.status_code == other_status
