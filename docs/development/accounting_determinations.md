# Accounting and tax determinations (#2052)

The results of any scenario rest on 12 decisions, `ACC-01` to `ACC-12`, that an accountant or tax
adviser must sign for one legal entity in one jurisdiction. The run lists each one as signed or as
a placeholder. **No answer changes a figure.** A real rate or life changes the run only through the
scenario's YAML, and the income tax rate has one source, `tax.corporate_tax_rate`.

## Ask for the list

```yaml
accounting_determinations:
  enabled: true
  entities:            # optional
    - {entity: Company A, jurisdiction: Sri Lanka}
    - {entity: Company B, jurisdiction: Singapore}
```

The block is optional. Without it, the list appears only when the run's questionnaire record holds
a signed determination. If the scenario names no entity, the list uses those in the signed files,
or a labelled placeholder.

## What the run shows

`result["accounting_determinations"]` holds one row for each decision and each entity:

| Key | Meaning |
|---|---|
| `status`, `source_text` | Signed and not authenticated, or a placeholder and why |
| `treatment_in_use` | What the model does today for this subject |
| `alternative` | Another treatment that a standard allows, where one is listed |
| `standards` | Where the rule is found. The edition in force must be confirmed |
| `model_values` | The scenario values that the results use for this subject. A rate that is switched off is left out, and so is `tax.depreciation_years` where the plant and the civil works have their own lives |

No question asks for the chart of accounts, relief under a tax treaty or the external audit. The
list says so. Agree these with the accountant separately.

The accounting annexure (`emit_project_accounting`) prints the same rows in its PDF and workbook. They
describe the scenario's main results: the annexure's own schedules follow its accounting request. A
scenario that only builds a plant has a margin and no accounts, and its rows say so.

## Supply a signed determination

The questionnaire has one question for each decision, with a blank file to download. Each row of
the file gives the entity, jurisdiction, treatment, who signed it, the date, the reference, and the
signed document with its SHA-256. One file may cover several decisions and several entities. Keep
the file and the document outside this repository.

The run refuses a file or document that is missing, changed, out of date or inside the repository,
a row for an entity or jurisdiction that the scenario does not name, and two rows for the same
decision and entity. A decision made for one entity is never used for another. The signatory's name
stays in the file and is not copied into the results.

A signed determination is matched to its SHA-256 and is not authenticated (#2679). The list never
makes a result usable by a lender. #2052 stays open for the signed determinations.

## Where the text is kept

`config/run_intake/accounting_determinations.yaml` holds the questions, the standards and the
placeholder treatments. It names no project. Change a placeholder there only when the model's own
behaviour changes.
