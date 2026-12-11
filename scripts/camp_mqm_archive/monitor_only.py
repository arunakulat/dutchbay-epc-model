"""Read-only queue monitor entrypoint. No action consumer or launcher."""

import datetime
import hashlib
import json
import pathlib
import sys
import time

EXPECTED_MANIFEST = "ARCHIVED_NOT_DEPLOYABLE"


def main() -> None:
    if EXPECTED_MANIFEST == "ARCHIVED_NOT_DEPLOYABLE":
        raise SystemExit("REFUSED: archived source, not a runtime release")
    p = pathlib.Path(__file__).resolve().parent
    manifest = json.loads((p / "monitor-manifest.json").read_text())
    digest = hashlib.sha256(
        "".join(
            n + "\t" + manifest[n]["blob"] + "\n" for n in sorted(manifest)
        ).encode()
    ).hexdigest()
    if digest != EXPECTED_MANIFEST:
        raise SystemExit("REFUSED manifest")
    for n, row in manifest.items():
        if hashlib.sha256((p / n).read_bytes()).hexdigest() != row["sha256"]:
            raise SystemExit("REFUSED file hash")
    if sys.argv[1:] not in ([], ["--once"]):
        raise SystemExit("REFUSED arguments")
    import camp_mqm as core
    import camp_mqm_ops as ops

    for fn in (core.require_automatic_landing, core.require_mutation_qualification):
        try:
            fn()
        except core.Blocked:
            pass
        else:
            raise SystemExit("REFUSED enabled mutation")
    while True:
        try:
            queues, changed = ops.observe_queues(core.DEFAULT_STATE)
            print(
                json.dumps(
                    {
                        "event": "MONITOR_POLL_OK",
                        "utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                        "manifest": digest,
                        "queues": [
                            {
                                "repo": q["repo"],
                                "open": q["open"],
                                "draft": q["draft"],
                                "ready": len(q["ready"]),
                            }
                            for q in queues
                        ],
                        "changed": changed,
                        "mutation": False,
                    }
                ),
                flush=True,
            )
            if sys.argv[1:]:
                break
        except core.FAIL_CLOSED as exc:
            print("MONITOR_BLOCKED: " + str(exc), file=sys.stderr, flush=True)
            if sys.argv[1:]:
                raise SystemExit(1) from None
        time.sleep(30)


if __name__ == "__main__":
    main()
