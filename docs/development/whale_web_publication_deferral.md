# Web publication deferral — #2041

Owner direction, 2026-12-02: prioritise offline DBPL delivery; defer web publication qualification until the web application is implemented. This is a test classification, not removal of the web implementation or its tests.

The `web_publication` marker applies only to the explicit nine-module inventory enforced by `test_web_publication_is_explicitly_reactivated_without_weakening_full_gate`. It covers the HTMX web frontend and wizard, Streamlit dashboard, external deployment verifier, readiness HTTP diagnostics, Redis store, job configuration, SSE and optional worker. Dedicated authentication and HTTP security-header suites, path safety, shared API contracts and computational job runners remain in the core. Web-only cookie/XSS/transport checks are preserved in the deferred lane. Do not deploy web endpoints on the basis of a non-web preview.

Offline DBPL PDF, print HTML, Excel, finance, analytics, grid and report orchestration remain within scope. Never infer web-only status from a filename containing HTML, report, API or application.

`make test-web-publication` runs the deferred tests in the full test mode; the WHALE preview manual dispatch can also opt in with `include_web_publication=true`. Ordinary core and non-web extended previews are disjoint from this lane. The required full test suite is unchanged pending W3: no production coverage denominator is removed. Before changing that gate, measure coverage against the unchanged denominator and obtain owner/independent acceptance. Before web activation, run the complete deferred selection on the exact release candidate, remediate failures, and restore it to the active gate. No web deployment or release authority is implied.
