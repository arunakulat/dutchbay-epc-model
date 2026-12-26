"""Ask for the main figures of a new scenario and write them as a YAML draft.

Each figure is the project's own: a question proposes none, and an empty answer is asked
again (#2697). The draft is a start, not a complete scenario; the pipeline's validation
names what it still needs.
"""

import math

import yaml


def _ask(label, convert):
    while True:
        answer = input(f"{label}: ").strip()
        try:
            return convert(answer)
        except ValueError:
            print(f"  {answer!r} is not usable. Enter the project's own figure.")


def prompt_float(label):
    return _ask(label, _number)


def prompt_int(label):
    return _ask(label, int)


def _number(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(text)
    return value


def _numbers(text):
    return [_number(part) for part in text.split(",")]


def _style(text):
    if text not in AMORTIZATION_STYLES:
        raise ValueError(text)
    return text


#: The two repayment schedules of the debt engine (finance.debt.constants).
AMORTIZATION_STYLES = ("annuity", "sculpted")


def main():
    print("Scenario YAML generator")

    scenario = {}
    scenario["project"] = {
        "capacity_mw": prompt_float("Project MW"),
        "capacity_factor": prompt_float("Capacity factor (0-1)"),
        "degradation": prompt_float("Degradation per year (0-1)"),
    }
    scenario["tariff"] = {
        "lkr_per_kwh": prompt_float("Tariff LKR/kWh"),
    }
    scenario["opex"] = {
        "usd_per_year": prompt_float("Annual Opex USD"),
    }
    scenario["capex"] = {
        "usd_total": prompt_float("CAPEX total USD"),
    }
    ft = {}
    ft["debt_ratio"] = prompt_float("Debt ratio")
    ft["tenor_years"] = prompt_int("Debt tenor (years)")
    ft["construction_periods"] = prompt_int("Construction periods")
    ft["construction_schedule"] = _ask(
        "Construction schedule per year, percent, comma-separated", _numbers
    )
    ft["debt_drawdown_pct"] = _ask(
        "Debt drawdown per year (0-1), comma-separated", _numbers
    )
    ft["interest_only_years"] = prompt_int("Interest only years")
    ft["amortization_style"] = _ask("Amortization style (annuity/sculpted)", _style)
    ft["target_dscr"] = prompt_float("Target DSCR")
    ft["mix"] = {
        "lkr_max": prompt_float("LKR mix"),
        "dfi_max": prompt_float("DFI mix"),
        "usd_commercial_min": prompt_float("USD min mix"),
    }
    ft["rates"] = {"usd_nominal": prompt_float("USD nominal rate")}
    scenario["Financing_Terms"] = ft
    fname = input("Output filename (e.g. scenario_my_test.yaml): ").strip()
    if not fname:
        fname = "scenario_autogen.yaml"
    with open(fname, "w") as f:
        yaml.dump(scenario, f, default_flow_style=False)
    print(f"Scenario written to {fname}")


if __name__ == "__main__":
    main()
