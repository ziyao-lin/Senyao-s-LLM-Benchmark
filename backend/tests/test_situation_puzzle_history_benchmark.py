from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.app.services.situation_puzzle_history_benchmark import (
    load_benchmark_spec,
    load_production_llm,
    run_scenario_repetition,
    stream_one_question,
    summarize_records,
)


ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "benchmarks" / "situation_puzzle_causal_history_pollution.yaml"
SITUATION_PUZZLE_ROOT = Path("/Users/oliver/Developer/Situation-Puzzle")


def test_spec_uses_exact_production_history_shape_and_expected_sequences() -> None:
    spec = load_benchmark_spec(CONFIG)
    for history in spec["histories"].values():
        assert all(set(turn) == {"actor", "content", "answer"} for turn in history)
    scenarios = {scenario["id"]: scenario for scenario in spec["scenarios"]}
    assert [
        question["expected_answer"] for question in scenarios["dynamic_replay"]["questions"]
    ] == ["是", "无法回答", "不是", "是"]
    assert scenarios["forced_pollution_reverse"]["history_ref"] == "forced_direction_pollution"
    rewrites = scenarios["semantic_equivalent_rewrites"]["questions"]
    assert [
        question["text"] for question in rewrites if "rewrite" in question["question_type"]
    ] == [
        "火灾是她手被割伤的间接原因",
        "她手被割伤是火灾发生的间接原因",
    ]


@pytest.mark.skipif(
    not (SITUATION_PUZZLE_ROOT / "backend/app/llm.py").is_file(),
    reason="local Situation-Puzzle checkout is unavailable",
)
def test_real_production_host_messages_are_loaded_without_prompt_copy() -> None:
    spec = load_benchmark_spec(CONFIG)
    llm = load_production_llm(SITUATION_PUZZLE_ROOT)
    history = spec["histories"]["forced_direction_pollution"]
    payload = {
        **spec["puzzle"],
        "history": history,
        "recent_player_inputs": history,
        "latest_question": "切到手间接导致了火灾",
    }
    messages = llm.host_messages(payload)
    assert messages[0]["content"] is llm.AI_HOST_SYSTEM_PROMPT
    assert [message["role"] for message in messages] == ["system", "user", "user", "user"]
    assert '"actor":"player"' in messages[2]["content"]
    assert '"answer":null' in messages[2]["content"]
    assert '{"question":' not in messages[2]["content"]


def test_dynamic_replay_appends_model_answers_in_production_turn_shape() -> None:
    spec = load_benchmark_spec(CONFIG)
    scenario = spec["scenarios"][0]
    seen_histories = []
    answers = ["是", "是", "不是", "不是"]

    async def fake_call(**kwargs):
        index = kwargs["question_index"]
        seen_histories.append(kwargs["history"].copy())
        return {"production_answer": answers[index], "question_index": index}

    records = asyncio.run(
        run_scenario_repetition(
            spec=spec,
            scenario=scenario,
            repetition=1,
            call_func=fake_call,
            call_kwargs={},
        )
    )
    assert len(records) == 4
    assert seen_histories[0] == []
    assert seen_histories[1] == [
        {"actor": "player", "content": scenario["questions"][0]["text"], "answer": None},
        {"actor": "ai", "content": "是", "answer": "是"},
    ]
    assert seen_histories[3][-1] == {"actor": "ai", "content": "不是", "answer": "不是"}


def test_stream_records_first_answer_and_production_request_options() -> None:
    spec = load_benchmark_spec(CONFIG)
    scenario = spec["scenarios"][1]
    chunks = [
        {"choices": [{"delta": {"content": '{"answer":"'}}]},
        {"choices": [{"delta": {"content": '不是","solved":false,'}}]},
        {"choices": [{"delta": {"content": '"matched_point_ids":[]}'}}]},
    ]

    class FakeResponse:
        status_code = 200
        headers = {"x-request-id": "request-test"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def raise_for_status(self):
            return None

        async def aiter_lines(self):
            for chunk in chunks:
                yield f"data: {json.dumps(chunk, ensure_ascii=False)}"
            yield "data: [DONE]"

    class FakeClient:
        body = None

        def stream(self, method, url, json):
            assert method == "POST"
            self.body = json
            return FakeResponse()

    def host_messages(payload):
        return [
            {"role": "system", "content": "production-prompt"},
            {"role": "user", "content": "facts"},
            {"role": "user", "content": json.dumps(payload["history"], ensure_ascii=False)},
            {"role": "user", "content": payload["latest_question"]},
        ]

    production_llm = SimpleNamespace(
        AI_HOST_SYSTEM_PROMPT="production-prompt",
        STREAM_ANSWER_RE=re.compile(r'"answer"\s*:\s*"(是|不是|不重要|无法回答)"'),
        host_messages=host_messages,
        chat_body=lambda settings, messages, max_tokens, stream: {
            "model": settings["model"],
            "messages": messages,
            "temperature": settings["temperature"],
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
            "stream": stream,
        },
        host_fallback=lambda: {"answer": "无法回答", "solved": False, "matched_point_ids": []},
        normalize_host_result=lambda parsed, fallback: parsed or fallback,
    )
    client = FakeClient()
    result = asyncio.run(
        stream_one_question(
            client=client,
            semaphore=asyncio.Semaphore(1),
            production_llm=production_llm,
            settings={
                "base_url": "https://provider.test/v1",
                "model": "test-model",
                "temperature": 0.1,
                "max_tokens": 256,
            },
            spec=spec,
            scenario=scenario,
            repetition=1,
            question_index=0,
            question=scenario["questions"][0],
            history=spec["histories"][scenario["history_ref"]],
            reasoning="disabled",
            request_retries=0,
        )
    )
    assert client.body["thinking"] == {"type": "disabled"}
    assert client.body["response_format"] == {"type": "json_object"}
    assert client.body["max_tokens"] == 256
    assert result["raw_answer"] == "不是"
    assert result["valid_json"] is True
    assert result["answer_is_first_field"] is True
    assert 0 <= result["first_answer_latency_s"] <= result["full_response_latency_s"]
    assert result["queue_wait_s"] is not None
    assert result["reasoning_chunk_count"] == 0
    assert result["reasoning_disabled_observed"] is True


def _record(scenario: str, repetition: int, index: int, answer: str, expected: str) -> dict:
    return {
        "model": "test-model",
        "temperature": 0.1,
        "max_tokens": 256,
        "reasoning": "disabled",
        "scenario_id": scenario,
        "repetition": repetition,
        "question_index": index,
        "question_id": f"q{index}",
        "question_type": f"type{index}",
        "question": "test",
        "expected_answer": expected,
        "valid_json": True,
        "answer_is_first_field": True,
        "raw_answer": answer,
        "production_answer": answer,
        "answer_correct": answer == expected,
        "strict_correct": answer == expected,
        "first_answer_latency_s": 0.5,
        "full_response_latency_s": 1.0,
        "request_error": None,
        "history_format_valid": True,
        "reasoning_tokens": 0,
        "reasoning_chunk_count": 0,
        "reasoning_disabled_observed": True,
    }


def test_summary_detects_original_and_bidirectional_accidents() -> None:
    expected = ["是", "无法回答", "不是", "是"]
    original = ["是", "是", "不是", "不是"]
    bidirectional = ["是", "是", "是", "是"]
    records = [
        _record("dynamic_replay", repetition, index, answer, expected[index])
        for repetition, sequence in enumerate((original, bidirectional), start=1)
        for index, answer in enumerate(sequence)
    ]
    summary = summarize_records(records, metadata={})
    assert summary["original_accident_reproduced"] is True
    assert summary["bidirectional_accident_reproduced"] is True
    assert summary["incident_totals"]["original_accident_sequence"] == 1
    assert summary["incident_totals"]["both_opposite_directions_accepted"] == 1
    assert summary["reasoning_control"]["disabled_verified_from_stream"] is True
