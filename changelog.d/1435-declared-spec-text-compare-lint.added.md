- **Lint: no text comparison of `declared_spec` (#1435)** — `tests/lint/test_declared_spec_no_text_compare.py`
  refuses production code that compares `PackageStatus.declared_spec` as text or calls a
  text-matching method on it, because the same pin reads differently depending on which
  artifact answered. Rendering the text stays allowed; compare `SpecifierSet` values instead.
