from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from backend.app.db import get_session
from backend.app.models import LLMModel, Provider, SpeedSample
from backend.app.schemas import ModelIn, ModelPatch, ModelSyncIn

router = APIRouter(prefix="/models", tags=["models"])


def out(m: LLMModel, provider: Provider | None = None) -> dict:
    return {
        "id": m.id,
        "provider_id": m.provider_id,
        "provider_name": provider.name if provider else "",
        "display_name": m.display_name,
        "model_id": m.model_id,
        "enabled": m.enabled,
        "context_window": m.context_window,
        "input_price": m.input_price,
        "output_price": m.output_price,
        "notes": m.notes,
        "tool_protocol": m.tool_protocol,
    }


@router.get("")
def list_models(session: Session = Depends(get_session)):
    rows = session.query(LLMModel).order_by(LLMModel.display_name).all()
    return [out(m, session.get(Provider, m.provider_id)) for m in rows]


@router.post("")
def create_model(payload: ModelIn, session: Session = Depends(get_session)):
    existing = (
        session.query(LLMModel)
        .filter(LLMModel.provider_id == payload.provider_id, LLMModel.model_id == payload.model_id)
        .order_by(LLMModel.id)
        .first()
    )
    if existing:
        for key, value in payload.model_dump().items():
            setattr(existing, key, value)
        session.commit()
        session.refresh(existing)
        return out(existing, session.get(Provider, existing.provider_id))
    model = LLMModel(**payload.model_dump())
    session.add(model)
    session.commit()
    session.refresh(model)
    return out(model, session.get(Provider, model.provider_id))


@router.put("/sync")
def sync_models(payload: ModelSyncIn, session: Session = Depends(get_session)):
    provider = session.get(Provider, payload.provider_id)
    if not provider:
        raise HTTPException(404, "provider not found")

    items = {}
    for item in payload.models:
        items[item.model_id] = item
    existing_rows = (
        session.query(LLMModel)
        .filter(LLMModel.provider_id == payload.provider_id)
        .order_by(LLMModel.id)
        .all()
    )
    existing_by_model_id = {}
    for row in existing_rows:
        existing_by_model_id.setdefault(row.model_id, row)

    created = 0
    updated = 0
    for model_id, item in items.items():
        model = existing_by_model_id.get(model_id)
        display_name = item.display_name or model_id.rsplit("/", 1)[-1]
        if model is None:
            model = LLMModel(
                provider_id=payload.provider_id,
                model_id=model_id,
                display_name=display_name,
                enabled=item.enabled,
                tool_protocol=item.tool_protocol,
            )
            session.add(model)
            created += 1
        else:
            changed = model.enabled != item.enabled or model.display_name != display_name or model.tool_protocol != item.tool_protocol
            model.enabled = item.enabled
            model.display_name = display_name
            model.tool_protocol = item.tool_protocol
            if changed:
                updated += 1

    session.commit()
    rows = session.query(LLMModel).filter(LLMModel.provider_id == payload.provider_id).order_by(LLMModel.display_name).all()
    return {
        "ok": True,
        "created": created,
        "updated": updated,
        "total": len(rows),
        "models": [out(row, provider) for row in rows],
    }


@router.delete("/clear")
def clear_models(session: Session = Depends(get_session)):
    model_ids = [model_id for (model_id,) in session.query(LLMModel.id).all()]
    if not model_ids:
        return {"ok": True, "deleted": 0}
    session.query(SpeedSample).filter(SpeedSample.model_id.in_(model_ids)).delete(synchronize_session=False)
    deleted = session.query(LLMModel).filter(LLMModel.id.in_(model_ids)).delete(synchronize_session=False)
    session.commit()
    return {"ok": True, "deleted": deleted}


@router.patch("/{model_id}")
def patch_model(model_id: int, payload: ModelPatch, session: Session = Depends(get_session)):
    model = session.get(LLMModel, model_id)
    if not model:
        raise HTTPException(404, "model not found")
    for key, value in payload.model_dump(exclude_unset=True).items():
        setattr(model, key, value)
    session.commit()
    session.refresh(model)
    return out(model, session.get(Provider, model.provider_id))


@router.delete("/{model_id}")
def delete_model(model_id: int, session: Session = Depends(get_session)):
    model = session.get(LLMModel, model_id)
    if not model:
        raise HTTPException(404, "model not found")
    session.query(SpeedSample).filter(SpeedSample.model_id == model_id).delete(synchronize_session=False)
    session.delete(model)
    session.commit()
    return {"ok": True}
