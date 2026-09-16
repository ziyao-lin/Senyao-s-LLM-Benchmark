# Local Run

Purpose: local FastAPI + built React runtime for inspecting and running a copy of the SQLite benchmark database.

## Production authority

Yggdrasil is the single authoritative production deployment as of 2026-09-16.
The production container is `senyao-llm-benchmark` from
`senyao-llm-benchmark:staged`, with persistent data under
`/mnt/user/appdata/senyao-llm-benchmark`, loopback origin
`127.0.0.1:18087`, and public access through `benchmark.senyao.org`.

The local commands in this file are for development, inspection, and
read-only verification only. OpenClawVM's former systemd service and database
are historical rollback material; they are not a production origin, source of
truth, or release target. Production checks and changes must be performed
against Yggdrasil.

## Prerequisites

- Python 3.11 with project dependencies installed. From the project root, use the checked-in virtual environment:

```bash
./.venv/bin/python
```

- `data/benchmark.db` is the migrated local SQLite database.
- `.env` must exist locally and must not be committed. The migrated DB in this workspace was encrypted with:

```bash
APP_SECRET_KEY=dev-local-secret
DATABASE_URL=sqlite:///./data/benchmark.db
TASKS_DIR=tasks
CORS_ORIGINS=*
```

## Start

Run from the project root:

```bash
./.venv/bin/python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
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
./.venv/bin/python - <<'PY'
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

- The dated entries below preserve historical verification and migration
  evidence. Entries naming OpenClawVM describe the former deployment and do
  not override the Yggdrasil production authority above.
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
- 2026-09-14: model-selection static data updated with 17 models, including separate DeepSeek V4.1 Flash. AAII, Terminal-Bench 4.0, and SciCode scores are populated from Artificial Analysis model detail pages checked on 2026-09-14. Coding Agent / DeepSWE and SWE-Atlas entries retain model variant, harness, and effort context; unconfirmed mappings remain missing. Frontend production build passed on OpenClawVM, the service was restarted and verified active on port 18087, `/api/health`, `/model-selection`, and `/data/model-selection.json` returned successfully, and the deployed JSON reports DeepSeek V4.1 AAII `39.545442472527`.
- 2026-09-14: model-selection now distinguishes missing benchmark scores from missing procurement prices. A benchmark with scores but no usable cost no longer shows the misleading “没有可比较的外部成绩” state; it explains that prices are required before a cost Pareto chart can be drawn. The frontend build passed on OpenClawVM and the updated bundle is deployed and verified on port 18087.
- 2026-09-14: procurement pricing was completed for the current 17 model records. AAII scenario-level legacy cost overrides were removed so all scenarios use each model's input/output/cache price profile. DeepSeek uses $2/$8/$0.04 × 0.6 as direct CNY pricing; GLM-5.3 and MiMo 2.5 Pro use the user-provided CNY prices. The remote frontend build passed, the service restarted successfully, and health/page/data probes returned 200 on port 18087. All scored scenarios now have comparable priced points (AAII 17, Coding Agent 5, Terminal-Bench 17, SWE-Atlas 3, SciCode 17).
- 2026-09-15: local health was verified from this workspace on port 8011 with a temporary copy of `data/benchmark.db`; `/api/health`, `/`, `/model-selection`, `/data/model-selection.json`, `/api/speed/prompt`, `/api/speed/providers`, `/api/models`, and `/api/providers` returned 200, and SQLite `quick_check` returned `ok`. Backend tests pass (`82 passed, 1 skipped`), `npm run build` passes (TypeScript plus Vite), and `git diff --check` is clean. The public production URL still returns Cloudflare Access `302` before authentication; the authenticated origin remains unavailable because the existing Tunnel route points to the old OpenClawVM service. No production deployment or Tunnel change was performed.
- 2026-09-15: staged migration deployed on Yggdrasil without changing the public Tunnel. A consistent SQLite snapshot was created at the OpenClawVM deployment backup `deploy-backups/yggdrasil-migration-20260915-2205/benchmark.db` (`quick_check=ok`, SHA-256 `fa929390bb856a35bc1db535d13f6b58b195d6984cbb4e376695b8e93d248d6c`), then copied with the existing `.env` to `/mnt/user/appdata/senyao-llm-benchmark`. Image `senyao-llm-benchmark:staged` was built from commit `af011e8` (image ID `fc89daaa2e6d9633276e4bdd9bb42dbbb0102ed264694de6f810d915fb28cb07`) and started as container `senyao-llm-benchmark` with `restart=unless-stopped`, `appuser`, and loopback-only `127.0.0.1:18087->8000`. Container health is `healthy`; in-container `quick_check=ok`, counts remain providers 7 / models 75 / tasks 23 / benchmark runs 104 / task results 766 / speed runs 18 / speed samples 43, and Provider key decryption passed. The Cloudflare Tunnel still points to the old OpenClawVM origin; old service remains active for rollback. Tunnel cutover and old-service shutdown were intentionally not performed.
- 2026-09-16 11:18 CST: Cloudflare Tunnel `58cb3510-51fd-4138-a46d-3cc4fb97660d` configuration version `65` switched only `benchmark.senyao.org` from `http://192.168.1.9:18087` to `http://127.0.0.1:18087` on Yggdrasil. The API PUT returned success; Yggdrasil `senyao-llm-benchmark` remained running/healthy with restart count `0`, local `/api/health` returned HTTP 200, the public hostname returned the expected Cloudflare Access HTTP 302, and no benchmark/origin/error lines appeared in the two-minute `cloudflared` log window. The OpenClawVM service remains active on `0.0.0.0:18087` as rollback material; it was not stopped.
- 2026-09-16 13:31 CST: stop-before-deactivation acceptance was completed from the Mac via `OpenClawVM` and `Yggdrasil` SSH. The old user service was active (PID `1402`, `NRestarts=0`) and the Yggdrasil container was `running/healthy` with restart count `0`; the new listener remained loopback-only at `127.0.0.1:18087`. The eight read-only paths `/api/health`, `/`, `/model-selection`, `/data/model-selection.json`, `/api/speed/prompt`, `/api/speed/providers`, `/api/models`, and `/api/providers` returned HTTP 200 on both origins with byte-identical responses. Both databases returned `PRAGMA quick_check=ok`, identical counts (`providers=7`, `llm_models=75`, `tasks=23`, `benchmark_runs=104`, `task_results=766`, `speed_runs=18`, `speed_samples=43`), and identical normalized non-secret table hashes; Provider key decryption and fingerprint checks passed `7/7` in each runtime. The file SHA-256 values differ (`OpenClawVM` `b51c686a...`, Yggdrasil `fa929390...`) despite identical logical table content, so this is recorded as a SQLite file-layout difference rather than data drift. No benchmark or speed run is active. Backend tests passed (`82 passed, 1 skipped`) and the frontend production build passed. The public root and `/api/health` returned the expected Cloudflare Access HTTP `302`; Yggdrasil `cloudflared` remained running with `*:20241` listening. OpenClawVM was not stopped. Yggdrasil still reports the independent unRAID warning `mdNumDisabled=1`, `mdNumInvalid=1`, `mdResyncAction=check P`; no storage operation was performed.
- 2026-09-16: production authority was declared to be the Yggdrasil single-container deployment. OpenClawVM remains historical rollback material only and must not be treated as a parallel production origin.
