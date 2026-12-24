- **ARCH-01 check: three gaps closed (#2697).** A pull request can no longer raise its own
  allowance: the lint job compares its source with the base branch's and refuses any
  hardcoded value the base does not have. The check now also sees the numeric defaults of
  function arguments and class fields, and covers `scripts`, `api`, `hydro_resource` and the
  modules at the repository root. An `# arch01:` marker needs a reason. The count of existing
  values goes from 305 to 673 because the check sees more; no value was added and no
  calculation changes.
