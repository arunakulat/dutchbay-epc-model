# Open battery contract terms (#2062)

A battery contract can leave terms open: a clause that reads two ways, or a record that does
not exist yet. The run reports each one for any scenario that names its battery's contract. It
settles nothing, and the run's own results do not use it.

## Name the contract in the scenario

```yaml
generation:
  technologies:
    <battery>:
      revenue:
        model: capacity_charge
        contract_profile: ceb_2025_addendum2   # or nso_2026_250mw
```

The name is a file in `config/bess_contract_profiles/`. The key is optional. The run refuses a
name it does not know, a battery that is not paid a capacity charge, and a scenario with more
than one battery. It checks this before it computes anything. A battery inside a larger plant is supported, and is paid on its own size.

## What the run shows

`result["bess_contract_terms"]` holds:

| Key | Meaning |
|---|---|
| `terms` | Each open term: the clause, its readings, which reading is in use, and whether an answer or a placeholder stands behind it |
| `policy_used`, `alternative_policies` | The placeholder policy in use, and the other readings |
| `operating_cases` | The contract payment over the whole term under every reading, for three made-up operating patterns |
| `settlement_status` | The profile's own status, still blocked |

Where two readings are possible, both are paid. The difference is what the open question is
worth. The operating patterns are not a forecast.

## Answer a term

The questionnaire asks these questions only when the scenario names the contract. An answer is a
document: issuer, dates, file and SHA-256. Where the contract reads two ways, the answer also
gives the number of the reading it confirms. Keep the file outside this repository.

The run checks the file against its SHA-256 and refuses one that is missing, changed, out of date
or not asked for. The report then shows the answer as supplied and not authenticated. **The
placeholder reading stays in use.** Settling a term needs verified evidence and the owner's
approval (#2679), and then a change to the contract profile.

## Add a contract

Add the profile and its policies under `config/bess_contract_profiles/` and
`config/bess_synthetic_policies/`, then its readings in
`config/run_intake/bess_contract_terms.yaml`. A new term also needs its question in
`config/run_intake/catalog.yaml`. The loader refuses a file in which a policy has no reading, or
more than one, for any term. No Python change is needed for a contract that the settlement
engine already supports.
