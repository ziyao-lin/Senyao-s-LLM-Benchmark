# Local Run

Purpose: local FastAPI + built React runtime for inspecting and running the migrated SQLite benchmark database.

## Prerequisites

- Python 3.11 with project dependencies installed. In this Codex handoff, the reusable interpreter is:

```bash
/Users/oliver/Documents/Codex/2026-06-11/new-chat-8/work/Senyao-s-LLM-Benchmark/.venv/bin/python
```

- `data/benchmark.db` is the migrated local SQLite database.
- **Historical run notes, not current deployment instructions.** The previous revision of this document included a database encryption setting; treat that value as public and do not reuse it. For M0.1+, follow README.md, generate separate random encryption and owner password values, and use a fresh database. Do not change a historical database's encryption key in place; a separately authorized offline re-encryption or credential replacement is required. Removing the value from the current file does not erase Git history. Historical URLs, commands and status below are not an authorization to access or redeploy those services.

## Start

Run from the project root:

```bash
/Users/oliver/Documents/Codex/2026-06-11/new-chat-8/work/Senyao-s-LLM-Benchmark/.venv/bin/python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

Open:

```text
http://127.0.0.1:8000/
```

The model-selection workspace is available at:

```text
http://127.0.0.1:8000/model-selection
```

If port 8000 is already occupied, use another local port, for example
`--port 8011`, and replace the port in the URLs below.

## Verify

```bash
lsof -nP -iTCP:8000 -sTCP:LISTEN
curl -fsS http://127.0.0.1:8000/api/health
```

Expected health response includes `{"ok":true}`.

Speed-test API smoke checks:

```bash
curl -fsS http://127.0.0.1:8000/api/speed/prompt
curl -fsS http://127.0.0.1:8000/api/speed/providers
```

The UI is available at `http://127.0.0.1:8000/speed` after the frontend has
been built. A speed run sends one streaming request per enabled model for the
selected provider; use `repeats=3` only when the additional model calls are
intended.

The settings UI is available at `http://127.0.0.1:8000/settings`. Its model
workspace keeps the pulled provider catalog inside a bounded scroll area and
saves checkbox selections by updating each model's `enabled` flag. Pulling a
catalog calls the configured provider's `/models` endpoint and requires a
working provider API key.

To verify the local DB key without printing secrets:

```bash
/Users/oliver/Documents/Codex/2026-06-11/new-chat-8/work/Senyao-s-LLM-Benchmark/.venv/bin/python - <<'PY'
from backend.app.db import SessionLocal
from backend.app.models import Provider
from backend.app.security.crypto import decrypt_secret
with SessionLocal() as session:
    provider = session.query(Provider).filter(Provider.encrypted_api_key != "").first()
    assert provider is not None
    decrypt_secret(provider.encrypted_api_key)
print("decrypt-ok")
PY
```

## Notes

- If the app starts without the local `.env`, provider API keys from `data/benchmark.db` cannot be decrypted and background runs will fail immediately.
- The run page displays a model batch as waiting when the batch is accepted by the background scheduler but no task result is actively running yet.
- Last verified locally on 2026-08-28. Frontend production build passes; backend
  tests pass in the OpenClawVM project virtual environment. The Mac system
  Python does not include the backend dependencies.
- Settings workspace verified locally on 2026-08-28 with desktop and 390px
  responsive browser viewports; the external provider model pull was not
  triggered during verification because it transmits the saved API key.
- Remote deployment verified on 2026-08-28 to the existing OpenClawVM user
  service at `0.0.0.0:18087` (`senyao-llm-benchmark.service`). The remote
  service was backed up under the project's `deploy-backups/20260828-184848`
  directory before source synchronization and restart. Remote local health,
  settings page, management API shapes, and the provider model catalog
  endpoint returned successfully; the catalog endpoint returned 25 models.
  `https://benchmark.senyao.org` reached the Cloudflare Access login page from
  the browser, while DNS resolution timed out from the remote host and Mac
  shell probes, so an authenticated public-page check was not possible here.
- Remote deployment reverified on 2026-08-30 after the standard-v2 speed prompt
  rollout. OpenClawVM tests passed (`76 passed, 2 skipped`); the service was
  restarted once and remained active with `NRestarts=0`. The live prompt API
  reports `standard-v2` and `target_chars=1596`. A production run across all
  17 enabled AxonHub models completed with 17/17 samples recorded (10 valid,
  1 content mismatch, 6 upstream request errors); valid outputs were all
  `1596/1596` characters. The original benchmark counts were unchanged and
  SQLite `quick_check` returned `ok`. The public endpoint still requires
  Cloudflare Access authentication.
- Speed result rows now classify terminal outcomes precisely: `mixed` is only
  used when at least one repeated sample is valid and at least one is not;
  homogeneous upstream 401/403/422 failures display as unavailable, forbidden,
  or incompatible, respectively. Historical generic request errors are
  normalized from their stored HTTP status without changing benchmark data.
- 2026-08-31: the Settings model library was changed to a single column and
  gained a guarded `一键清除` action. The action deletes saved models and their
  speed samples while retaining the task bank and benchmark history; the
  backend route is `DELETE /api/models/clear`. Production was backed up under
  `deploy-backups/20260831-model-library`, then verified with `77 passed, 2
  skipped`; the service restarted successfully with PID `1202573` and
  `NRestarts=0`. Production `/api/health`, `/settings`, and `/api/models`
  returned successfully, the live model count remained 17, and SQLite
  `quick_check` remained `ok`. The local browser check confirmed the model
  library has one computed grid column and the clear button is visible; the
  temporary local server was stopped after verification.
- 2026-08-31: model-save latency fix and model deduplication were deployed to
  OpenClawVM. The save path now uses one `PUT /api/models/sync` transaction;
  production has the `uq_llm_models_provider_model` unique index, 17 unique
  enabled models, and no duplicate groups. The user-scoped unit
  `systemctl --user status senyao-llm-benchmark.service` is active on
  `0.0.0.0:18087` (PID `1205498`, `NRestarts=0`); checking the system scope
  instead reports `Unit not found` and is not a valid health check. Remote
  compile/tests passed (`78 passed, 2 skipped`), API health/models/OpenAPI
  checks passed, and the deployed bundle contains `/models/sync` and
  `保存中…`. Final SQLite counts are `providers=1`, `llm_models=17`,
  `benchmark_runs=104`, `task_results=766`, `speed_runs=4`,
  `speed_samples=0`; the zero sample count is explained by the production
  clear test recorded at 13:09, which intentionally removed model-linked
  speed samples before the catalog was re-added. The deployment backup
  remains under `deploy-backups/20260831-model-save-fix/benchmark.db`; the
  older `data/benchmark.db.pre-speed-v2-20260830-133644` copy contains 35
  samples from the earlier standard-v1 runs. `PRAGMA quick_check` returns
  `ok`.
- 2026-09-10: the model-selection workspace was verified locally on port 8011.
  The production frontend build passed; `/api/health`, `/model-selection`,
  `/data/model-selection.json`, and local vendor-logo assets returned HTTP 200.
  Desktop 1440x1000 and mobile 390x844 Chromium screenshots confirmed the
  responsive layout, logo scatter points, logarithmic cost axis, and Pareto
  frontier. The AAII values are explicitly marked as user-provided approximate
  reference data; other external benchmark tabs remain empty until sourced
  results are entered.
