from pathlib import Path
import logging
import os
import time
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from .security.access import owner_access
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from .config import get_settings
from .db import init_db, engine
from .api.providers import router as providers_router
from .api.models import router as models_router
from .api.judges import router as judges_router
from .api.tasks import router as tasks_router
from .api.leaderboard import router as leaderboard_router
from .api.runs import router as runs_router
from .api.settings import router as settings_router
from .api.smoke import router as smoke_router
from .api.speed import router as speed_router
from .task_registry.loader import sync_tasks_from_dir

settings=get_settings()
settings.validate_server_security()
app=FastAPI(title=settings.app_name)


@app.middleware("http")
async def authenticate_owner(request: Request, call_next):
    return await owner_access(request, call_next, settings)


@app.exception_handler(RequestValidationError)
async def safe_validation_error(request: Request, exc: RequestValidationError):
    # Pydantic's default error response can echo submitted credential values.
    return JSONResponse(status_code=422, content={"detail": [
        {"loc": list(error["loc"]), "type": error["type"], "msg": "Invalid field"}
        for error in exc.errors()
    ]})
probe_logger = logging.getLogger("benchmark.probe")


def probe_enabled() -> bool:
    return os.getenv("BENCHMARK_PROBE", "").lower() in {"1", "true", "yes", "on"}


if probe_enabled():
    @app.middleware("http")
    async def probe_api_latency(request: Request, call_next):
        if not request.url.path.startswith("/api"):
            return await call_next(request)
        start = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - start) * 1000
        response.headers["X-Probe-Duration-Ms"] = f"{elapsed_ms:.1f}"
        probe_logger.warning(
            "[probe] api method=%s path=%s status=%s total_ms=%.1f",
            request.method,
            request.url.path,
            response.status_code,
            elapsed_ms,
        )
        return response

@app.on_event("startup")
def startup():
    init_db()
    if settings.database_url.startswith("sqlite"):
        with engine.begin() as conn:
            model_cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(llm_models)").fetchall()}
            if "tool_protocol" not in model_cols:
                conn.exec_driver_sql("ALTER TABLE llm_models ADD COLUMN tool_protocol VARCHAR(40) NOT NULL DEFAULT 'openai_function'")
            model_indexes = conn.exec_driver_sql("PRAGMA index_list(llm_models)").fetchall()
            if not any(row[1] == "uq_llm_models_provider_model" for row in model_indexes):
                conn.exec_driver_sql("CREATE UNIQUE INDEX uq_llm_models_provider_model ON llm_models(provider_id, model_id)")
            cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(tasks)").fetchall()}
            if "short_description" not in cols:
                conn.exec_driver_sql("ALTER TABLE tasks ADD COLUMN short_description TEXT DEFAULT ''")
            if "task_type" not in cols:
                conn.exec_driver_sql("ALTER TABLE tasks ADD COLUMN task_type VARCHAR(80) NOT NULL DEFAULT 'llm_judged'")
            if "config_json" not in cols:
                conn.exec_driver_sql("ALTER TABLE tasks ADD COLUMN config_json TEXT NOT NULL DEFAULT '{}'")
            if "semantic_hash" not in cols:
                conn.exec_driver_sql("ALTER TABLE tasks ADD COLUMN semantic_hash VARCHAR(64) NOT NULL DEFAULT ''")
                conn.exec_driver_sql("UPDATE tasks SET semantic_hash = content_hash WHERE semantic_hash = ''")
            if "raw_config_hash" not in cols:
                conn.exec_driver_sql("ALTER TABLE tasks ADD COLUMN raw_config_hash VARCHAR(64) NOT NULL DEFAULT ''")
            if "evaluator_version" not in cols:
                conn.exec_driver_sql("ALTER TABLE tasks ADD COLUMN evaluator_version VARCHAR(40) NOT NULL DEFAULT 'v1'")
            result_cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(task_results)").fetchall()}
            if "started_at" not in result_cols:
                conn.exec_driver_sql("ALTER TABLE task_results ADD COLUMN started_at DATETIME")
            if "finished_at" not in result_cols:
                conn.exec_driver_sql("ALTER TABLE task_results ADD COLUMN finished_at DATETIME")
            if "attempt_count" not in result_cols:
                conn.exec_driver_sql("ALTER TABLE task_results ADD COLUMN attempt_count INTEGER NOT NULL DEFAULT 0")
            if "max_retries" not in result_cols:
                conn.exec_driver_sql("ALTER TABLE task_results ADD COLUMN max_retries INTEGER NOT NULL DEFAULT 3")
            if "trace_json" not in result_cols:
                conn.exec_driver_sql("ALTER TABLE task_results ADD COLUMN trace_json TEXT NOT NULL DEFAULT '{}'")
            if "tool_metrics_json" not in result_cols:
                conn.exec_driver_sql("ALTER TABLE task_results ADD COLUMN tool_metrics_json TEXT NOT NULL DEFAULT '{}'")
            if "semantic_hash" not in result_cols:
                conn.exec_driver_sql("ALTER TABLE task_results ADD COLUMN semantic_hash VARCHAR(64) NOT NULL DEFAULT ''")
                conn.exec_driver_sql("UPDATE task_results SET semantic_hash = task_hash WHERE semantic_hash = ''")
            if "evaluator_version" not in result_cols:
                conn.exec_driver_sql("ALTER TABLE task_results ADD COLUMN evaluator_version VARCHAR(40) NOT NULL DEFAULT 'v1'")
            speed_run_cols = conn.exec_driver_sql("PRAGMA table_info(speed_runs)").fetchall()
            if speed_run_cols:
                provider_notnull = next((row[3] for row in speed_run_cols if row[1] == "provider_id"), 0)
                speed_run_names = {row[1] for row in speed_run_cols}
                if provider_notnull:
                    conn.exec_driver_sql("ALTER TABLE speed_runs RENAME TO speed_runs_old")
                    conn.exec_driver_sql("""
                        CREATE TABLE speed_runs (
                            id INTEGER NOT NULL PRIMARY KEY,
                            run_id VARCHAR(80) NOT NULL,
                            provider_id INTEGER,
                            scope_type VARCHAR(20) NOT NULL DEFAULT 'provider',
                            target_model_key VARCHAR(240),
                            prompt_version VARCHAR(40) NOT NULL DEFAULT 'standard-v2',
                            prompt_hash VARCHAR(64) NOT NULL,
                            prompt_text TEXT NOT NULL,
                            repeats INTEGER NOT NULL DEFAULT 1,
                            max_tokens INTEGER NOT NULL DEFAULT 4096,
                            concurrency INTEGER NOT NULL DEFAULT 1,
                            status VARCHAR(40) NOT NULL DEFAULT 'pending',
                            started_at DATETIME,
                            finished_at DATETIME,
                            created_at DATETIME NOT NULL,
                            updated_at DATETIME NOT NULL,
                            FOREIGN KEY(provider_id) REFERENCES providers (id)
                        )
                    """)
                    conn.exec_driver_sql("""
                        INSERT INTO speed_runs (id, run_id, provider_id, scope_type, target_model_key,
                            prompt_version, prompt_hash, prompt_text, repeats, max_tokens, concurrency,
                            status, started_at, finished_at, created_at, updated_at)
                        SELECT id, run_id, provider_id, 'provider', NULL, prompt_version, prompt_hash,
                            prompt_text, repeats, max_tokens, 1, status, started_at, finished_at,
                            created_at, updated_at FROM speed_runs_old
                    """)
                    conn.exec_driver_sql("DROP TABLE speed_runs_old")
                    conn.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS ix_speed_runs_run_id ON speed_runs(run_id)")
                    conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_speed_runs_provider_id ON speed_runs(provider_id)")
                    conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_speed_runs_scope_type ON speed_runs(scope_type)")
                    conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_speed_runs_target_model_key ON speed_runs(target_model_key)")
                    conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_speed_runs_prompt_hash ON speed_runs(prompt_hash)")
                    conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_speed_runs_status ON speed_runs(status)")
                else:
                    if "scope_type" not in speed_run_names:
                        conn.exec_driver_sql("ALTER TABLE speed_runs ADD COLUMN scope_type VARCHAR(20) NOT NULL DEFAULT 'provider'")
                    if "target_model_key" not in speed_run_names:
                        conn.exec_driver_sql("ALTER TABLE speed_runs ADD COLUMN target_model_key VARCHAR(240)")
                    if "concurrency" not in speed_run_names:
                        conn.exec_driver_sql("ALTER TABLE speed_runs ADD COLUMN concurrency INTEGER NOT NULL DEFAULT 1")
            speed_sample_cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(speed_samples)").fetchall()}
            if speed_sample_cols:
                if "http_status" not in speed_sample_cols:
                    conn.exec_driver_sql("ALTER TABLE speed_samples ADD COLUMN http_status INTEGER")
                if "upstream_error_type" not in speed_sample_cols:
                    conn.exec_driver_sql("ALTER TABLE speed_samples ADD COLUMN upstream_error_type VARCHAR(120) NOT NULL DEFAULT ''")
                if "upstream_error_code" not in speed_sample_cols:
                    conn.exec_driver_sql("ALTER TABLE speed_samples ADD COLUMN upstream_error_code VARCHAR(120) NOT NULL DEFAULT ''")
                if "upstream_request_id" not in speed_sample_cols:
                    conn.exec_driver_sql("ALTER TABLE speed_samples ADD COLUMN upstream_request_id VARCHAR(160) NOT NULL DEFAULT ''")
            indexes = conn.exec_driver_sql("PRAGMA index_list(task_results)").fetchall()
            for idx in indexes:
                idx_name = idx[1]
                if idx_name == "sqlite_autoindex_task_results_1":
                    create_sql = conn.exec_driver_sql("SELECT sql FROM sqlite_master WHERE type='table' AND name='task_results'").scalar() or ""
                    if "uq_model_task_hash" in create_sql or "UNIQUE (model_id, task_id, task_hash)" in create_sql:
                        conn.exec_driver_sql("ALTER TABLE task_results RENAME TO task_results_old")
                        conn.exec_driver_sql("""
                            CREATE TABLE task_results (
                                id INTEGER NOT NULL PRIMARY KEY,
                                run_id VARCHAR(80) NOT NULL,
                                model_id INTEGER NOT NULL,
                                task_id INTEGER NOT NULL,
                                task_hash VARCHAR(64) NOT NULL,
                                semantic_hash VARCHAR(64) NOT NULL DEFAULT '',
                                evaluator_version VARCHAR(40) NOT NULL DEFAULT 'v1',
                                prompt TEXT NOT NULL,
                                response TEXT NOT NULL DEFAULT '',
                                score FLOAT,
                                judge_reason TEXT NOT NULL DEFAULT '',
                                raw_judge_response TEXT NOT NULL DEFAULT '',
                                latency FLOAT,
                                started_at DATETIME,
                                finished_at DATETIME,
                                input_tokens INTEGER,
                                output_tokens INTEGER,
                                cost FLOAT,
                                attempt_count INTEGER NOT NULL DEFAULT 0,
                                max_retries INTEGER NOT NULL DEFAULT 3,
                                status VARCHAR(40) NOT NULL,
                                error TEXT NOT NULL DEFAULT '',
                                trace_json TEXT NOT NULL DEFAULT '{}',
                                tool_metrics_json TEXT NOT NULL DEFAULT '{}',
                                created_at DATETIME NOT NULL,
                                updated_at DATETIME NOT NULL,
                                FOREIGN KEY(model_id) REFERENCES llm_models (id),
                                FOREIGN KEY(task_id) REFERENCES tasks (id)
                            )
                        """)
                        conn.exec_driver_sql("""
                            INSERT INTO task_results (id, run_id, model_id, task_id, task_hash, semantic_hash, evaluator_version, prompt, response, score, judge_reason, raw_judge_response, latency, started_at, finished_at, input_tokens, output_tokens, cost, attempt_count, max_retries, status, error, trace_json, tool_metrics_json, created_at, updated_at)
                            SELECT id, run_id, model_id, task_id, task_hash, task_hash, 'v1', prompt, response, score, judge_reason, raw_judge_response, latency, NULL, NULL, input_tokens, output_tokens, cost, 0, 3, status, error, '{}', '{}', created_at, updated_at FROM task_results_old
                        """)
                        conn.exec_driver_sql("DROP TABLE task_results_old")
                        conn.exec_driver_sql("CREATE INDEX ix_task_results_run_id ON task_results (run_id)")
                        conn.exec_driver_sql("CREATE INDEX ix_task_results_model_id ON task_results (model_id)")
                        conn.exec_driver_sql("CREATE INDEX ix_task_results_task_id ON task_results (task_id)")
                        conn.exec_driver_sql("CREATE INDEX ix_task_results_task_hash ON task_results (task_hash)")
                    break
    from .db import SessionLocal
    from .models import BenchmarkRun, SpeedRun, SpeedSample, TaskResult
    from datetime import datetime, timedelta

    with SessionLocal() as session:
        now = datetime.utcnow()
        stale_cutoff = now - timedelta(seconds=120)
        candidate_runs = session.query(BenchmarkRun).filter(BenchmarkRun.status.in_(["pending", "running"])).all()
        stale_runs = []
        for run in candidate_runs:
            newest_row = (
                session.query(TaskResult)
                .filter(TaskResult.run_id == run.run_id)
                .order_by(TaskResult.updated_at.desc())
                .first()
            )
            last_touch = newest_row.updated_at if newest_row and newest_row.updated_at else (run.started_at or run.updated_at or run.created_at)
            if (
                run.status == "running"
                and newest_row
                and newest_row.status == "pending"
                and newest_row.started_at is None
                and last_touch
                and last_touch <= stale_cutoff
            ):
                stale_runs.append(run)
                run.status = "failed"
                run.finished_at = run.finished_at or now
                for row in session.query(TaskResult).filter(TaskResult.run_id == run.run_id, TaskResult.status.in_(["pending", "running"])).all():
                    row.status = "failed"
                    row.error = row.error or "服务重启前任务尚未开始执行，请重新发起运行"
                    row.finished_at = row.finished_at or now
                continue
            if last_touch and last_touch > stale_cutoff:
                continue
            stale_runs.append(run)
            run.status = "failed"
            run.finished_at = run.finished_at or now
            for row in session.query(TaskResult).filter(TaskResult.run_id == run.run_id, TaskResult.status.in_(["pending", "running"])).all():
                row.status = "failed"
                row.error = row.error or "服务重启导致运行中断，请重新发起运行"
                row.finished_at = row.finished_at or now
        terminal_runs = session.query(BenchmarkRun).filter(BenchmarkRun.status.in_(["failed", "cancelled"])).all()
        for run in terminal_runs:
            target_status = "cancelled" if run.status == "cancelled" else "failed"
            default_error = "运行已终止" if target_status == "cancelled" else "运行异常中断，请重新发起运行"
            for row in session.query(TaskResult).filter(TaskResult.run_id == run.run_id, TaskResult.status.in_(["pending", "running"])).all():
                row.status = target_status
                row.error = row.error or default_error
                row.finished_at = row.finished_at or (run.finished_at or now)
        for run in session.query(SpeedRun).filter(SpeedRun.status.in_(["pending", "running"])).all():
            run.status = "failed"
            run.finished_at = run.finished_at or now
            for sample in session.query(SpeedSample).filter(
                SpeedSample.run_id == run.run_id,
                SpeedSample.status.in_(["pending", "running"]),
            ):
                sample.status = "error"
                sample.error_code = "service_restarted"
                sample.error = "服务重启导致测速中断，请重新发起"
                sample.finished_at = sample.finished_at or now
        session.commit()
        sync_tasks_from_dir(session, Path(settings.tasks_dir))


@app.get("/api/health")
def health():
    return {"ok": True, "app": settings.app_name}

for router in [providers_router, models_router, judges_router, tasks_router, leaderboard_router, runs_router, settings_router, smoke_router, speed_router]:
    app.include_router(router, prefix="/api")

frontend_dist=Path("frontend/dist")

def _frontend_root_file(filename: str):
    def endpoint():
        return FileResponse(frontend_dist / filename)
    return endpoint

for static_name in ["favicon.svg", "benchmark-logo.svg", "site.webmanifest"]:
    app.get(f"/{static_name}")(_frontend_root_file(static_name))

if frontend_dist.exists():
    app.mount("/assets", StaticFiles(directory=frontend_dist/"assets"), name="assets")
    for static_dir in ["data", "vendor-logos"]:
        directory = frontend_dist / static_dir
        if directory.exists():
            app.mount(f"/{static_dir}", StaticFiles(directory=directory), name=f"frontend-{static_dir}")
    @app.get("/{full_path:path}")
    def spa(full_path: str):
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(404, "not found")
        index=frontend_dist/"index.html"
        return FileResponse(index)
