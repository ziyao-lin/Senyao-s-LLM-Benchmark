import asyncio
import hashlib
import json
from types import SimpleNamespace

import httpx
import pytest
from backend.tests.support import OwnerTestClient as TestClient

import backend.app.adapters.openai_compatible as adapter_module
import backend.app.services.speed as speed_service
from backend.app.adapters.openai_compatible import StreamCallResult, StreamRequestError, stream_chat_completion
from backend.app.db import SessionLocal
from backend.app.main import app
from backend.app.models import LLMModel, Provider, SpeedSample
from backend.app.schemas import SpeedRunRequest
from backend.app.services.speed import (
    SPEED_PROMPT_HASH,
    SPEED_PROMPT_TARGET,
    SPEED_PROMPT_TEXT,
    SPEED_PROMPT_VERSION,
    _error_code_from_exception,
    _row_status,
    _apply_result,
    _metric,
    create_speed_run,
    _run_sample,
    summarize_run,
)


def test_speed_prompt_is_versioned_and_near_standard_length():
    assert SPEED_PROMPT_VERSION == "standard-v2"
    assert len(SPEED_PROMPT_TARGET) == 1596
    assert len(SPEED_PROMPT_TEXT) == 1709
    assert len(SPEED_PROMPT_HASH) == 64
    assert hashlib.sha256(SPEED_PROMPT_TARGET.encode()).hexdigest() == "2a598a0b300c1483055af223ff1677ecd5a8d3e36f4d4d52750b418f391d8c1f"
    assert SpeedRunRequest(provider_id=1).max_tokens == 4096


def test_metric_aggregation():
    assert _metric([1.0, 2.0, 3.0]) == {
        "mean": 2.0,
        "p50": 2.0,
        "min": 1.0,
        "max": 3.0,
        "stddev": 0.8165,
    }
    assert _metric([None, None]) is None


def test_speed_row_status_does_not_call_single_failures_partially_valid():
    def sample(status, error_code, error=""):
        return SimpleNamespace(status=status, error_code=error_code, error=error)

    assert _row_status([sample("error", "upstream_401")], 0) == "unavailable"
    assert _row_status([sample("error", "upstream_403")], 0) == "forbidden"
    assert _row_status([sample("error", "upstream_422")], 0) == "incompatible"
    assert _row_status([sample("invalid", "content_mismatch")], 0) == "invalid"
    assert _row_status([sample("error", "stream_request_failed", "Client error '401 Unauthorized'")], 0) == "unavailable"
    assert _row_status([sample("valid", ""), sample("error", "upstream_401")], 1) == "mixed"


def test_upstream_http_status_is_structured():
    request = httpx.Request("POST", "http://speed.test/v1/chat/completions")
    response = httpx.Response(401, request=request)
    error = httpx.HTTPStatusError("unauthorized", request=request, response=response)
    assert _error_code_from_exception(error) == "upstream_401"


def test_run_sample_persists_structured_upstream_status(monkeypatch):
    with SessionLocal() as session:
        provider = Provider(name="status-provider", api_base="http://speed.test/v1", encrypted_api_key="key")
        session.add(provider)
        session.flush()
        model = LLMModel(provider_id=provider.id, display_name="Model", model_id="model")
        session.add(model)
        session.commit()
        run = create_speed_run(session, provider.id, repeats=1, max_tokens=800)
        sample = session.query(SpeedSample).filter_by(run_id=run.run_id).one()
        request = httpx.Request("POST", "http://speed.test/v1/chat/completions")
        response = httpx.Response(401, request=request)
        failure = httpx.HTTPStatusError("unauthorized", request=request, response=response)

        async def fail(*args, **kwargs):
            raise failure

        monkeypatch.setattr(speed_service, "stream_chat_completion", fail)
        asyncio.run(_run_sample(session, run, sample, provider, model, "secret"))
        session.refresh(sample)
        assert sample.status == "error"
        assert sample.error_code == "upstream_401"
        assert sample.attempt_count == 2


def test_create_speed_run_filters_disabled_models_and_interleaves_repetitions():
    with SessionLocal() as session:
        provider = Provider(name="speed-provider", api_base="http://speed.test/v1", encrypted_api_key="key")
        session.add(provider)
        session.flush()
        models = [
            LLMModel(provider_id=provider.id, display_name="A", model_id="a", enabled=True),
            LLMModel(provider_id=provider.id, display_name="B", model_id="b", enabled=True),
            LLMModel(provider_id=provider.id, display_name="Disabled", model_id="disabled", enabled=False),
        ]
        session.add_all(models)
        session.commit()
        run = create_speed_run(session, provider.id, repeats=3, max_tokens=800)
        rows = session.query(SpeedSample).filter(SpeedSample.run_id == run.run_id).order_by(SpeedSample.id).all()
        assert len(rows) == 6
        assert [(row.repetition, row.model_id) for row in rows] == [
            (1, models[0].id), (1, models[1].id),
            (2, models[1].id), (2, models[0].id),
            (3, models[0].id), (3, models[1].id),
        ]
        assert all(row.expected_chars == len(SPEED_PROMPT_TARGET) for row in rows)
        assert run.prompt_text == SPEED_PROMPT_TEXT


def test_apply_result_marks_valid_and_excludes_invalid_from_aggregate():
    with SessionLocal() as session:
        provider = Provider(name="aggregate-provider", api_base="http://speed.test/v1", encrypted_api_key="key")
        session.add(provider)
        session.flush()
        model = LLMModel(provider_id=provider.id, display_name="Model", model_id="model")
        session.add(model)
        session.commit()
        run = create_speed_run(session, provider.id, repeats=1, max_tokens=800)
        sample = session.query(SpeedSample).filter_by(run_id=run.run_id).one()
        result = StreamCallResult(
            text=SPEED_PROMPT_TARGET,
            ttft=0.2,
            total_time=1.2,
            generation_time=1.0,
            completion_tokens=100,
            prompt_tokens=20,
        )
        _apply_result(sample, result, SPEED_PROMPT_TARGET)
        session.commit()
        summary = summarize_run(session, run)
        assert summary["rows"][0]["valid_count"] == 1
        assert summary["rows"][0]["chars_per_second"]["mean"] == 1596.0
        assert summary["rows"][0]["tokens_per_second"]["mean"] == 100.0
        _apply_result(sample, StreamCallResult("wrong", 0.1, 0.2, 0.1), SPEED_PROMPT_TARGET)
        session.commit()
        assert summarize_run(session, run)["rows"][0]["valid_count"] == 0
        assert summarize_run(session, run)["rows"][0]["chars_per_second"] is None


def test_stream_chat_completion_parses_sse_usage_and_skips_malformed(monkeypatch):
    captured = {}
    body = "\n".join(
        [
            'data: {"choices":[{"delta":{"content":""}}]}',
            "data: not-json",
            'data: {"choices":[{"delta":{"content":"甲"}}]}',
            'data: {"choices":[{"delta":{"content":"乙"},"finish_reason":"stop"}]}',
            'data: {"choices":[],"usage":{"prompt_tokens":7,"completion_tokens":2}}',
            "data: [DONE]",
            "",
        ]
    )

    def handler(request: httpx.Request):
        captured.update(json.loads(request.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode())

    original_client = adapter_module.httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        adapter_module.httpx,
        "AsyncClient",
        lambda **kwargs: original_client(transport=transport, **kwargs),
    )
    result = asyncio.run(stream_chat_completion("https://speed.test/v1", "secret", "model", "prompt"))
    assert result.text == "甲乙"
    assert result.ttft is not None
    assert result.generation_time is not None
    assert result.completion_tokens == 2
    assert result.prompt_tokens == 7
    assert result.tokens_per_second is not None
    assert captured["stream"] is True
    assert captured["temperature"] == 0.0
    assert captured["stream_options"] == {"include_usage": True}


def test_stream_chat_completion_exposes_structured_upstream_error(monkeypatch):
    body = json.dumps({"error": {"type": "auth_error", "code": "invalid_key", "message": "bad key"}})
    transport = httpx.MockTransport(lambda request: httpx.Response(503, headers={"x-request-id": "req-123"}, content=body.encode()))
    original_client = adapter_module.httpx.AsyncClient
    monkeypatch.setattr(adapter_module.httpx, "AsyncClient", lambda **kwargs: original_client(transport=transport, **kwargs))
    with pytest.raises(StreamRequestError) as caught:
        asyncio.run(stream_chat_completion("https://speed.test/v1", "secret", "model", "prompt"))
    assert caught.value.status_code == 503
    assert caught.value.error_type == "auth_error"
    assert caught.value.error_code == "invalid_key"
    assert caught.value.request_id == "req-123"
    assert "bad key" in str(caught.value)


def test_concurrent_speed_run_is_bounded_and_repetitions_do_not_overlap(monkeypatch):
    with SessionLocal() as session:
        provider = Provider(name="concurrency-provider", api_base="http://speed.test/v1", encrypted_api_key="key")
        session.add(provider)
        session.flush()
        session.add_all([LLMModel(provider_id=provider.id, display_name="A", model_id="a"), LLMModel(provider_id=provider.id, display_name="B", model_id="b")])
        session.commit()
        run = create_speed_run(session, provider.id, repeats=2, concurrency=2)
    active = 0
    peak = 0
    active_models: set[int] = set()
    seen_repetitions: list[int] = []

    async def fake_sample(run_id, sample_id, provider_id, model_id, api_key):
        nonlocal active, peak
        with SessionLocal() as local:
            sample = local.get(SpeedSample, sample_id)
            repetition = sample.repetition
            model_id = sample.model_id
            assert model_id not in active_models
            active_models.add(model_id)
            seen_repetitions.append(repetition)
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        with SessionLocal() as local:
            sample = local.get(SpeedSample, sample_id)
            active_models.discard(model_id)
            sample.status = "valid"
            sample.output_chars = len(SPEED_PROMPT_TARGET)
            sample.expected_chars = len(SPEED_PROMPT_TARGET)
            sample.chars_per_second = 100.0
            local.commit()

    monkeypatch.setattr(speed_service, "_run_sample_task", fake_sample)
    monkeypatch.setattr(speed_service, "decrypt_secret", lambda value: value)
    asyncio.run(speed_service.run_speed_run(run.run_id))
    with SessionLocal() as session:
        refreshed = session.get(speed_service.SpeedRun, run.id)
        samples = session.query(SpeedSample).filter_by(run_id=run.run_id).all()
        assert refreshed.status == "completed"
        assert all(sample.status == "valid" for sample in samples)
    assert peak == 2
    assert seen_repetitions[:2] == [1, 1]
    assert seen_repetitions[2:] == [2, 2]


def test_run_speed_run_executes_samples_for_public_run_id(monkeypatch):
    with SessionLocal() as session:
        provider = Provider(name="run-id-provider", api_base="http://speed.test/v1", encrypted_api_key="key")
        session.add(provider)
        session.flush()
        session.add(LLMModel(provider_id=provider.id, display_name="Model", model_id="model"))
        session.commit()
        run = create_speed_run(session, provider.id, repeats=1)
        run_id = run.run_id

    async def fake_completion(*args, **kwargs):
        return StreamCallResult(SPEED_PROMPT_TARGET, 0.1, 0.2, 0.1, completion_tokens=100, prompt_tokens=20)

    monkeypatch.setattr(speed_service, "stream_chat_completion", fake_completion)
    monkeypatch.setattr(speed_service, "decrypt_secret", lambda value: value)
    asyncio.run(speed_service.run_speed_run(run_id))

    with SessionLocal() as session:
        refreshed = session.query(speed_service.SpeedRun).filter_by(run_id=run_id).one()
        sample = session.query(SpeedSample).filter_by(run_id=run_id).one()
        assert refreshed.status == "completed"
        assert sample.status == "valid"
        assert sample.attempt_count == 1


def test_model_snapshot_reuses_latest_compatible_provider_runs():
    with SessionLocal() as session:
        first = Provider(name="snapshot-a", api_base="http://speed.test/a", encrypted_api_key="key")
        second = Provider(name="snapshot-b", api_base="http://speed.test/b", encrypted_api_key="key")
        session.add_all([first, second])
        session.flush()
        model_a = LLMModel(provider_id=first.id, display_name="A", model_id="shared-model")
        model_b = LLMModel(provider_id=second.id, display_name="B", model_id="shared-model")
        session.add_all([model_a, model_b])
        session.commit()
        runs = [create_speed_run(session, provider.id, repeats=1, concurrency=1) for provider in (first, second)]
        for run, model, rate in zip(runs, (model_a, model_b), (11.0, 22.0)):
            sample = session.query(SpeedSample).filter_by(run_id=run.run_id, model_id=model.id).one()
            _apply_result(sample, StreamCallResult(SPEED_PROMPT_TARGET, .1, 1.0, 1.0), SPEED_PROMPT_TARGET)
            sample.chars_per_second = rate
            run.status = "completed"
        session.commit()
        snapshot = speed_service.model_snapshot(session, "shared-model", 1)
        assert snapshot["source"] == "historical"
        assert {row["provider_name"] for row in snapshot["rows"]} == {"snapshot-a", "snapshot-b"}
        assert {row["chars_per_second"]["mean"] for row in snapshot["rows"]} == {11.0, 22.0}


def test_speed_api_prompt_and_provider_model_count():
    with TestClient(app) as client:
        prompt = client.get("/api/speed/prompt")
        assert prompt.status_code == 200
        assert prompt.json()["version"] == SPEED_PROMPT_VERSION
        provider = client.post(
            "/api/providers",
            json={"name": "api-speed-provider", "api_base": "http://speed.test/v1", "api_key": "secret"},
        ).json()
        client.post(
            "/api/models",
            json={"provider_id": provider["id"], "display_name": "Enabled", "model_id": "enabled"},
        )
        client.post(
            "/api/models",
            json={"provider_id": provider["id"], "display_name": "Off", "model_id": "off", "enabled": False},
        )
        listed = client.get("/api/speed/providers").json()
        item = next(row for row in listed if row["id"] == provider["id"])
        assert item["model_count"] == 1
