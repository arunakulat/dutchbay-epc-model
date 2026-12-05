Test Suite shards now restore their installed Python environment from `actions/cache`
(keyed on OS, exact interpreter, `requirements.txt` and `pyproject.toml`, no partial
restores), cutting the ~111s per-shard dependency install on cache hits (#2183).
