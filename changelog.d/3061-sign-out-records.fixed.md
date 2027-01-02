- **A sign-out is recorded and counts everywhere** (#3061) — signing out, in the browser or
  through the API, is recorded in the workspace database that `DUTCHBAY_WORKSPACE_DB_PATH`
  names, and every request checks it. If the records cannot be read or written, requests
  answer `503` with a plain message. Without a database the records last as long as the
  process, and everyone signs in again after a restart (`docs/deploy/DEPLOY.md`).
