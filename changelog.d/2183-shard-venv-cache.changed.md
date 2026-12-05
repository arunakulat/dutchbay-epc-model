Test Suite shards now restore their installed Python environment from `actions/cache`
(keyed on OS, exact interpreter and every install input, no partial
restores), cutting the ~111s per-shard dependency install on cache hits (#2183).
The environment is built and saved on `main` by the new `Test Environment Cache`
workflow, from the shared recipe `scripts/ci/install_test_env.sh`; shards only restore.
