# HH05a — full-option review preflight (#2074)

Read-only inventory and validation contract, not a production runner. It uses
the actual strict module role registry loader and canonical emitter planner.
Supply a locally composed/resolved JSON bundle of effective finance, wind,
scenario and all other relevant dependency configs, with top-level sections
`finance`, `wind`, `scenario`. Do not pass unresolved Hydra defaults as an
approved effective config. The inventory enumerates every boolean/null leaf,
known switches, and explicitly identified additional scalar controls. A leaf
is not automatically an opt-in; never enable safety/test/synthetic switches
indiscriminately. Semantic discovery of all applicable producers, alternative
modes, YAML inheritance and external dependencies remains necessary.

Read-only CLI (stdout may contain private values; keep local):
`PYTHONPATH=. python docs/research/hub_height_2074_preflight/preflight_method.py bundle=effective.json 'additional_control=[/scenario/tax/corporate_tax_rate]'`
(Hydra overrides `bundle=`, `registry=` and `additional_control=[...]`, defaults in
`conf/hub_height_2074_preflight.yaml`; writes no run directory or log).

The Python check() API requires independently supplied approved review digest,
exact code/registry/bundle identity, all control and module dispositions and
required producer/emitters. Applicable emitter switches must be explicitly
true, unavailable required emitters fail, and inapplicable switches are
explicitly excluded. Nested lender sections, trend, strict validation,
scoped artifacts and a separately produced frozen wind export with validate_only
are mandatory in this bounded wind+finance review profile. This deliberately
does not rely on finance's wind_auto_orchestrate shortcut. A frozen path is not
proof of file existence, source admission or compatible artifact contents.

No execution authorization is inferred from a matching digest. Actual owner
authority, provenance and execution receipts remain external gates. The
caller-supplied module required set and applicability decisions are not
authenticated by this check. No runtime orchestration, registry mutation,
CLI/Hydra production wiring, report parity or full option execution claimed.
Synthetic tests use actual current repo YAML/registry and no project data.
All HOLDs preserved; independent R3 and explicit merge approval pending.

Tests: `python -m pytest -q -p no:cacheprovider docs/research/hub_height_2074_preflight/test_preflight_method.py`.
