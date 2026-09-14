from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.app.db import get_session
from backend.app.models import LLMModel, Provider, SpeedRun, SpeedSample
from backend.app.schemas import SpeedRunRequest
from backend.app.services.speed import (
    SPEED_PROMPT_HASH,
    SPEED_PROMPT_TARGET,
    SPEED_PROMPT_TEXT,
    SPEED_PROMPT_VERSION,
    create_speed_run,
    list_model_groups,
    model_snapshot,
    run_speed_run,
    summarize_run,
)

router = APIRouter(prefix="/speed", tags=["speed"])


@router.get("/prompt")
def get_prompt():
    return {
        "version": SPEED_PROMPT_VERSION,
        "hash": SPEED_PROMPT_HASH,
        "text": SPEED_PROMPT_TEXT,
        "target_chars": len(SPEED_PROMPT_TARGET),
    }


@router.get("/providers")
def list_speed_providers(session: Session = Depends(get_session)):
    providers = session.query(Provider).order_by(Provider.name).all()
    counts = dict(
        session.query(LLMModel.provider_id, func.count(LLMModel.id))
        .filter(LLMModel.enabled.is_(True))
        .group_by(LLMModel.provider_id)
        .all()
    )
    return [
        {
            "id": provider.id,
            "name": provider.name,
            "enabled": provider.enabled,
            "model_count": counts.get(provider.id, 0),
        }
        for provider in providers
    ]


@router.get("/models")
def list_speed_models(session: Session = Depends(get_session)):
    return list_model_groups(session)


@router.post("/runs")
def start_speed_run(
    payload: SpeedRunRequest,
    background: BackgroundTasks,
    session: Session = Depends(get_session),
):
    try:
        run = create_speed_run(
            session,
            payload.provider_id,
            payload.repeats,
            payload.max_tokens,
            concurrency=payload.concurrency,
            scope_type=payload.scope_type,
            target_model_key=payload.target_model_key,
            provider_ids=payload.provider_ids,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    background.add_task(run_speed_run, run.run_id)
    return summarize_run(session, run)


@router.get("/models/{model_key}/snapshot")
def get_model_snapshot(
    model_key: str,
    concurrency: int = 1,
    provider_ids: str | None = None,
    session: Session = Depends(get_session),
):
    if concurrency < 1 or concurrency > 16:
        raise HTTPException(400, "并发度必须在 1 到 16 之间")
    selected = None
    if provider_ids:
        try:
            selected = [int(value) for value in provider_ids.split(",") if value.strip()]
        except ValueError as exc:
            raise HTTPException(400, "provider_ids 参数格式不正确") from exc
    try:
        return model_snapshot(session, model_key, concurrency, selected)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/runs")
def list_speed_runs(session: Session = Depends(get_session)):
    runs = session.query(SpeedRun).order_by(SpeedRun.id.desc()).limit(30).all()
    return [summarize_run(session, run) for run in runs]


@router.get("/runs/{run_id}")
def get_speed_run(run_id: str, session: Session = Depends(get_session)):
    run = session.query(SpeedRun).filter(SpeedRun.run_id == run_id).first()
    if not run:
        raise HTTPException(404, "测速运行不存在")
    return summarize_run(session, run)


@router.post("/runs/{run_id}/cancel")
def cancel_speed_run(run_id: str, session: Session = Depends(get_session)):
    run = session.query(SpeedRun).filter(SpeedRun.run_id == run_id).first()
    if not run:
        raise HTTPException(404, "测速运行不存在")
    if run.status in {"completed", "failed", "cancelled"}:
        return summarize_run(session, run)
    now = datetime.utcnow()
    run.status = "cancelled"
    run.finished_at = now
    for sample in (
        session.query(SpeedSample)
        .filter(
            SpeedSample.run_id == run_id,
            SpeedSample.status.in_(["pending", "running"]),
        )
        .all()
    ):
        sample.status = "cancelled"
        sample.error_code = "cancelled"
        sample.error = "用户停止测速"
        sample.finished_at = now
    session.commit()
    session.refresh(run)
    return summarize_run(session, run)
