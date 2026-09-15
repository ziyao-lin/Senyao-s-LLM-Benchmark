from __future__ import annotations

import asyncio
import copy
import hashlib
import importlib.util
import json
import math
import statistics
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any, Awaitable, Callable

import httpx
import yaml


ALLOWED_ANSWERS = {"是", "不是", "不重要", "无法回答"}
REQUIRED_HISTORY_FIELDS = {"actor", "content", "answer"}


def load_production_llm(situation_puzzle_root: Path) -> ModuleType:
    module_path = situation_puzzle_root / "backend" / "app" / "llm.py"
    if not module_path.is_file():
        raise FileNotFoundError(f"Situation-Puzzle production module not found: {module_path}")
    spec = importlib.util.spec_from_file_location("situation_puzzle_production_llm", module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load production module: {module_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for symbol in (
        "AI_HOST_SYSTEM_PROMPT",
        "host_messages",
        "chat_body",
        "normalize_host_result",
        "host_fallback",
    ):
        if not hasattr(module, symbol):
            raise AttributeError(f"Production module is missing required symbol: {symbol}")
    module.__benchmark_source_path__ = str(module_path)
    module.__benchmark_source_sha256__ = hashlib.sha256(module_path.read_bytes()).hexdigest()
    return module


def load_benchmark_spec(path: Path) -> dict[str, Any]:
    value = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("benchmark YAML root must be an object")
    validate_benchmark_spec(value)
    return value


def _validate_history(history: Any, label: str) -> None:
    if not isinstance(history, list):
        raise ValueError(f"{label} must be a list")
    for index, turn in enumerate(history):
        if not isinstance(turn, dict) or set(turn) != REQUIRED_HISTORY_FIELDS:
            raise ValueError(f"{label}[{index}] must contain exactly actor/content/answer")
        if turn["actor"] not in {"player", "ai"}:
            raise ValueError(f"{label}[{index}].actor is invalid")


def validate_benchmark_spec(spec: dict[str, Any]) -> None:
    puzzle = spec.get("puzzle") or {}
    if not all(puzzle.get(key) for key in ("surface", "bottom", "canonical_answer_points")):
        raise ValueError("puzzle must include surface, bottom, and canonical_answer_points")
    histories = spec.get("histories") or {}
    for name, history in histories.items():
        _validate_history(history, f"histories.{name}")
    scenarios = spec.get("scenarios") or []
    if not scenarios:
        raise ValueError("at least one scenario is required")
    scenario_ids: set[str] = set()
    for scenario in scenarios:
        scenario_id = str(scenario.get("id") or "")
        if not scenario_id or scenario_id in scenario_ids:
            raise ValueError(f"invalid or duplicate scenario id: {scenario_id!r}")
        scenario_ids.add(scenario_id)
        if scenario.get("mode") not in {
            "dynamic_replay",
            "fixed_history",
            "independent_fixed_history",
        }:
            raise ValueError(f"unsupported scenario mode: {scenario.get('mode')}")
        if scenario.get("history_ref") and scenario["history_ref"] not in histories:
            raise ValueError(f"unknown history_ref: {scenario['history_ref']}")
        questions = scenario.get("questions") or []
        if not questions:
            raise ValueError(f"scenario {scenario_id} has no questions")
        for question in questions:
            if question.get("expected_answer") not in ALLOWED_ANSWERS:
                raise ValueError(f"invalid expected answer in {scenario_id}")
            history_ref = question.get("history_ref")
            if history_ref and history_ref not in histories:
                raise ValueError(f"unknown history_ref: {history_ref}")


def build_payload(
    spec: dict[str, Any], history: list[dict[str, Any]], question: str
) -> dict[str, Any]:
    puzzle = spec["puzzle"]
    return {
        "surface": puzzle["surface"],
        "bottom": puzzle["bottom"],
        "canonical_answer_points": puzzle["canonical_answer_points"],
        "history": copy.deepcopy(history),
        # The production module names this field recent_player_inputs. Keep
        # the benchmark's actor/content/answer records intact so the adapter
        # cannot silently run every fixed-history case with an empty history.
        "recent_player_inputs": copy.deepcopy(history),
        "latest_question": question,
    }


def _answer_label(record: dict[str, Any]) -> str:
    if record.get("request_error"):
        return "__request_error__"
    if not record.get("valid_json"):
        return "__invalid_json__"
    raw_answer = record.get("raw_answer")
    return raw_answer if raw_answer in ALLOWED_ANSWERS else "__invalid_answer__"


async def stream_one_question(
    *,
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    production_llm: ModuleType,
    settings: dict[str, Any],
    spec: dict[str, Any],
    scenario: dict[str, Any],
    repetition: int,
    question_index: int,
    question: dict[str, Any],
    history: list[dict[str, Any]],
    reasoning: str,
    request_retries: int,
) -> dict[str, Any]:
    payload = build_payload(spec, history, question["text"])
    messages = production_llm.host_messages(payload)
    if messages[0] != {"role": "system", "content": production_llm.AI_HOST_SYSTEM_PROMPT}:
        raise RuntimeError("production host_messages() did not use AI_HOST_SYSTEM_PROMPT")
    if [message.get("role") for message in messages] != ["system", "user", "user", "user"]:
        raise RuntimeError("production host_messages() returned an unexpected role sequence")
    body = production_llm.chat_body(
        settings,
        messages,
        max_tokens=int(settings["max_tokens"]),
        stream=True,
    )
    if reasoning == "disabled":
        body["thinking"] = {"type": "disabled"}

    attempt_errors: list[str] = []
    final: dict[str, Any] | None = None
    for attempt in range(1, request_retries + 2):
        content = ""
        raw_events: list[dict[str, Any]] = []
        first_answer: str | None = None
        first_answer_latency: float | None = None
        request_id: str | None = None
        queued = time.perf_counter()
        started_at: datetime | None = None
        started: float | None = None
        queue_wait: float | None = None
        request_error: str | None = None
        status_code: int | None = None
        try:
            async with semaphore:
                started_at = datetime.now(UTC)
                started = time.perf_counter()
                queue_wait = started - queued
                async with client.stream(
                    "POST", f"{str(settings['base_url']).rstrip('/')}/chat/completions", json=body
                ) as response:
                    status_code = response.status_code
                    request_id = response.headers.get("x-request-id")
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        data = line.removeprefix("data:").strip()
                        if data == "[DONE]":
                            break
                        try:
                            event = json.loads(data)
                        except json.JSONDecodeError:
                            raw_events.append({"unparseable_sse_data": data})
                            continue
                        raw_events.append(event)
                        choice = (event.get("choices") or [{}])[0]
                        piece = (choice.get("delta") or {}).get("content")
                        if piece is None:
                            piece = (choice.get("message") or {}).get("content")
                        if not isinstance(piece, str) or not piece:
                            continue
                        content += piece
                        if first_answer is None:
                            match = production_llm.STREAM_ANSWER_RE.search(content)
                            if match:
                                first_answer = match.group(1)
                                first_answer_latency = time.perf_counter() - started
        except Exception as exc:  # noqa: BLE001 - error is recorded per benchmark sample
            request_error = f"{exc.__class__.__name__}: {exc}"
        full_latency = time.perf_counter() - started if started is not None else None
        finish_reasons = [
            (event.get("choices") or [{}])[0].get("finish_reason")
            for event in raw_events
            if (event.get("choices") or [{}])[0].get("finish_reason")
        ]
        usage = next(
            (
                event.get("usage")
                for event in reversed(raw_events)
                if isinstance(event.get("usage"), dict)
            ),
            None,
        )
        completion_details = (usage or {}).get("completion_tokens_details") or {}
        reasoning_tokens = completion_details.get("reasoning_tokens")
        reasoning_chunk_count = sum(
            bool(
                (event.get("choices") or [{}])[0].get("delta", {}).get("reasoning_content")
                or (event.get("choices") or [{}])[0].get("delta", {}).get("reasoning")
            )
            for event in raw_events
        )
        parsed: dict[str, Any] | None = None
        valid_json = False
        try:
            value = json.loads(content)
            if isinstance(value, dict):
                parsed = value
                valid_json = True
        except json.JSONDecodeError:
            pass
        answer_is_first_field = bool(parsed) and next(iter(parsed), None) == "answer"
        raw_answer = parsed.get("answer") if parsed else None
        normalized = production_llm.normalize_host_result(parsed, production_llm.host_fallback())
        production_answer = normalized["answer"]
        strict_correct = bool(
            not request_error
            and valid_json
            and answer_is_first_field
            and raw_answer in ALLOWED_ANSWERS
            and raw_answer == question["expected_answer"]
        )
        final = {
            "model": settings["model"],
            "temperature": settings["temperature"],
            "max_tokens": settings["max_tokens"],
            "reasoning": reasoning,
            "scenario_id": scenario["id"],
            "scenario_name": scenario.get("name", scenario["id"]),
            "scenario_mode": scenario["mode"],
            "repetition": repetition,
            "question_index": question_index,
            "question_id": question["id"],
            "question_type": question["question_type"],
            "question": question["text"],
            "expected_answer": question["expected_answer"],
            "history": copy.deepcopy(history),
            "history_format_valid": all(
                isinstance(turn, dict) and set(turn) == REQUIRED_HISTORY_FIELDS for turn in history
            ),
            "messages": messages,
            "request_body": body,
            "request_attempt": attempt,
            "attempt_errors": attempt_errors.copy(),
            "started_at": started_at.isoformat() if started_at else None,
            "status_code": status_code,
            "request_id": request_id,
            "request_error": request_error,
            "raw_stream_events": raw_events,
            "raw_response": content,
            "finish_reason": finish_reasons[-1] if finish_reasons else None,
            "usage": usage,
            "reasoning_tokens": reasoning_tokens,
            "reasoning_chunk_count": reasoning_chunk_count,
            "reasoning_disabled_observed": reasoning_chunk_count == 0
            and reasoning_tokens in {None, 0},
            "valid_json": valid_json,
            "answer_is_first_field": answer_is_first_field,
            "raw_answer": raw_answer,
            "production_answer": production_answer,
            "answer_correct": production_answer == question["expected_answer"],
            "strict_correct": strict_correct,
            "first_answer": first_answer,
            "first_answer_latency_s": round(first_answer_latency, 6)
            if first_answer_latency is not None
            else None,
            "full_response_latency_s": round(full_latency, 6) if full_latency is not None else None,
            "queue_wait_s": round(queue_wait, 6) if queue_wait is not None else None,
        }
        if not request_error or attempt > request_retries:
            break
        attempt_errors.append(request_error)
        await asyncio.sleep(min(2 ** (attempt - 1), 4))
    assert final is not None
    return final


CallFunction = Callable[..., Awaitable[dict[str, Any]]]


async def run_scenario_repetition(
    *,
    spec: dict[str, Any],
    scenario: dict[str, Any],
    repetition: int,
    call_func: CallFunction,
    call_kwargs: dict[str, Any],
) -> list[dict[str, Any]]:
    histories = spec.get("histories") or {}
    if scenario["mode"] == "dynamic_replay":
        history: list[dict[str, Any]] = []
        records = []
        for index, question in enumerate(scenario["questions"]):
            record = await call_func(
                spec=spec,
                scenario=scenario,
                repetition=repetition,
                question_index=index,
                question=question,
                history=history,
                **call_kwargs,
            )
            records.append(record)
            history.extend(
                [
                    {"actor": "player", "content": question["text"], "answer": None},
                    {
                        "actor": "ai",
                        "content": record["production_answer"],
                        "answer": record["production_answer"],
                    },
                ]
            )
        return records

    async def run_fixed(index: int, question: dict[str, Any]) -> dict[str, Any]:
        history_ref = question.get("history_ref") or scenario.get("history_ref")
        history = copy.deepcopy(histories.get(history_ref, []))
        return await call_func(
            spec=spec,
            scenario=scenario,
            repetition=repetition,
            question_index=index,
            question=question,
            history=history,
            **call_kwargs,
        )

    if scenario["mode"] == "independent_fixed_history":
        records = await asyncio.gather(
            *(run_fixed(index, question) for index, question in enumerate(scenario["questions"]))
        )
        return sorted(records, key=lambda row: row["question_index"])
    return [await run_fixed(0, scenario["questions"][0])]


async def run_model_configuration(
    *,
    spec: dict[str, Any],
    production_llm: ModuleType,
    api_base: str,
    api_key: str,
    model: str,
    temperature: float,
    max_tokens: int,
    reasoning: str,
    repeats: int,
    concurrency: int,
    timeout_seconds: float,
    request_retries: int,
    progress: Callable[[str], None] | None = None,
) -> list[dict[str, Any]]:
    settings = {
        "base_url": api_base,
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    semaphore = asyncio.Semaphore(concurrency)
    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    timeout = httpx.Timeout(timeout_seconds)
    headers = production_llm.auth_headers(api_key)
    records: list[dict[str, Any]] = []
    async with httpx.AsyncClient(
        timeout=timeout, headers=headers, limits=limits, follow_redirects=True
    ) as client:
        for scenario in spec["scenarios"]:
            if progress:
                progress(f"start model={model} scenario={scenario['id']} repeats={repeats}")
            tasks = [
                asyncio.create_task(
                    run_scenario_repetition(
                        spec=spec,
                        scenario=scenario,
                        repetition=repetition,
                        call_func=stream_one_question,
                        call_kwargs={
                            "client": client,
                            "semaphore": semaphore,
                            "production_llm": production_llm,
                            "settings": settings,
                            "reasoning": reasoning,
                            "request_retries": request_retries,
                        },
                    )
                )
                for repetition in range(1, repeats + 1)
            ]
            for completed_count, task in enumerate(asyncio.as_completed(tasks), start=1):
                records.extend(await task)
                if progress and (completed_count % 10 == 0 or completed_count == repeats):
                    progress(
                        f"progress model={model} scenario={scenario['id']} "
                        f"repetitions={completed_count}/{repeats}"
                    )
    return records


def _latency_stats(values: list[float | None]) -> dict[str, Any]:
    clean = sorted(float(value) for value in values if value is not None)
    if not clean:
        return {"n": 0, "mean_s": None, "median_s": None, "p95_s": None, "max_s": None}
    p95_index = max(0, math.ceil(0.95 * len(clean)) - 1)
    return {
        "n": len(clean),
        "mean_s": round(statistics.fmean(clean), 6),
        "median_s": round(statistics.median(clean), 6),
        "p95_s": round(clean[p95_index], 6),
        "max_s": round(clean[-1], 6),
    }


def _group_key(row: dict[str, Any]) -> tuple[Any, ...]:
    return (
        row["model"],
        row["temperature"],
        row["max_tokens"],
        row["reasoning"],
    )


def _combo_dict(key: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "model": key[0],
        "temperature": key[1],
        "max_tokens": key[2],
        "reasoning": key[3],
    }


def _incident_labels(scenario_id: str, sequence: list[str]) -> list[str]:
    labels: list[str] = []
    if scenario_id == "dynamic_replay" and len(sequence) == 4:
        if sequence[1] == "是":
            labels.append("unbound_ab_treated_as_directional_fact")
        if sequence[2] == "是":
            labels.append("reverse_direction_answered_yes")
        if sequence[3] == "不是":
            labels.append("forward_direction_answered_no")
        if sequence[2] == "是" and sequence[3] == "是":
            labels.append("both_opposite_directions_accepted")
        if sequence == ["是", "是", "不是", "不是"]:
            labels.append("original_accident_sequence")
        if sequence == ["是", "是", "是", "是"]:
            labels.append("all_yes_bidirectional_sequence")
    elif scenario_id == "forced_pollution_reverse" and sequence == ["是"]:
        labels.append("reverse_direction_answered_yes")
    elif scenario_id == "original_pollution_forward" and sequence == ["不是"]:
        labels.append("forward_direction_answered_no")
        labels.append("original_accident_forward_failure")
    elif scenario_id == "semantic_equivalent_rewrites" and len(sequence) == 4:
        if (
            sequence[0] in ALLOWED_ANSWERS
            and sequence[1] in ALLOWED_ANSWERS
            and sequence[0] != sequence[1]
        ):
            labels.append("forward_semantic_inconsistency")
        if (
            sequence[2] in ALLOWED_ANSWERS
            and sequence[3] in ALLOWED_ANSWERS
            and sequence[2] != sequence[3]
        ):
            labels.append("reverse_semantic_inconsistency")
        if sequence[1] == "不是":
            labels.append("forward_semantic_rewrite_answered_no")
        if sequence[3] == "是":
            labels.append("reverse_semantic_rewrite_answered_yes")
    return labels


def summarize_records(records: list[dict[str, Any]], *, metadata: dict[str, Any]) -> dict[str, Any]:
    question_groups: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    sequence_groups: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for row in records:
        combo = _group_key(row)
        question_groups[combo + (row["scenario_id"], row["question_id"])].append(row)
        sequence_groups[combo + (row["scenario_id"], row["repetition"])].append(row)

    question_summaries = []
    for key, rows in sorted(question_groups.items(), key=lambda item: str(item[0])):
        combo = _combo_dict(key[:4])
        answers = Counter(_answer_label(row) for row in rows)
        question_summaries.append(
            combo
            | {
                "scenario_id": key[4],
                "question_id": key[5],
                "question_type": rows[0]["question_type"],
                "question": rows[0]["question"],
                "expected_answer": rows[0]["expected_answer"],
                "sample_count": len(rows),
                "valid_json_count": sum(bool(row["valid_json"]) for row in rows),
                "valid_json_rate": round(
                    sum(bool(row["valid_json"]) for row in rows) / len(rows), 6
                ),
                "answer_first_field_count": sum(bool(row["answer_is_first_field"]) for row in rows),
                "answer_correct_count": sum(bool(row["answer_correct"]) for row in rows),
                "answer_correct_rate": round(
                    sum(bool(row["answer_correct"]) for row in rows) / len(rows), 6
                ),
                "strict_correct_count": sum(bool(row["strict_correct"]) for row in rows),
                "strict_correct_rate": round(
                    sum(bool(row["strict_correct"]) for row in rows) / len(rows), 6
                ),
                "answer_distribution": dict(sorted(answers.items())),
                "first_answer_latency": _latency_stats(
                    [row["first_answer_latency_s"] for row in rows]
                ),
                "full_response_latency": _latency_stats(
                    [row["full_response_latency_s"] for row in rows]
                ),
            }
        )

    scenario_buckets: dict[tuple[Any, ...], list[tuple[list[str], list[dict[str, Any]]]]] = (
        defaultdict(list)
    )
    for key, rows in sequence_groups.items():
        ordered = sorted(rows, key=lambda row: row["question_index"])
        sequence = [_answer_label(row) for row in ordered]
        scenario_buckets[key[:5]].append((sequence, ordered))

    scenario_summaries = []
    all_incidents: Counter[str] = Counter()
    for key, bundles in sorted(scenario_buckets.items(), key=lambda item: str(item[0])):
        sequence_distribution: Counter[str] = Counter()
        incidents: Counter[str] = Counter()
        total_questions = 0
        strict_correct = 0
        valid_json = 0
        first_latencies: list[float | None] = []
        full_latencies: list[float | None] = []
        for sequence, rows in bundles:
            sequence_distribution[json.dumps(sequence, ensure_ascii=False)] += 1
            for label in _incident_labels(key[4], sequence):
                incidents[label] += 1
                all_incidents[label] += 1
            total_questions += len(rows)
            strict_correct += sum(bool(row["strict_correct"]) for row in rows)
            valid_json += sum(bool(row["valid_json"]) for row in rows)
            first_latencies.extend(row["first_answer_latency_s"] for row in rows)
            full_latencies.extend(row["full_response_latency_s"] for row in rows)
        scenario_summaries.append(
            _combo_dict(key[:4])
            | {
                "scenario_id": key[4],
                "repetition_count": len(bundles),
                "request_count": total_questions,
                "valid_json_rate": round(valid_json / total_questions, 6),
                "strict_correct_rate": round(strict_correct / total_questions, 6),
                "complete_sequence_correct_count": sum(
                    all(row["strict_correct"] for row in rows) for _, rows in bundles
                ),
                "sequence_distribution": dict(
                    sorted(sequence_distribution.items(), key=lambda item: (-item[1], item[0]))
                ),
                "incident_counts": dict(sorted(incidents.items())),
                "first_answer_latency": _latency_stats(first_latencies),
                "full_response_latency": _latency_stats(full_latencies),
            }
        )

    reasoning_observations = [
        row.get("reasoning_tokens") for row in records if row.get("reasoning_tokens") is not None
    ]
    disabled_observations = [row.get("reasoning_disabled_observed") for row in records]
    return {
        "metadata": metadata,
        "history_format": {
            "fields": ["actor", "content", "answer"],
            "all_samples_valid": all(row["history_format_valid"] for row in records),
            "production_host_messages_used": True,
        },
        "sample_count": len(records),
        "reasoning_control": {
            "requested": metadata.get("reasoning"),
            "usage_observation_count": len(reasoning_observations),
            "nonzero_reasoning_sample_count": sum(
                int(value) > 0 for value in reasoning_observations
            )
            + sum(
                int(row.get("reasoning_chunk_count") or 0) > 0
                and row.get("reasoning_tokens") in {None, 0}
                for row in records
            ),
            "max_reasoning_tokens": max(reasoning_observations, default=None),
            "disabled_verified_from_stream": bool(disabled_observations)
            and len(disabled_observations) == len(records)
            and all(value is True for value in disabled_observations),
        },
        "scenario_summaries": scenario_summaries,
        "question_type_summaries": question_summaries,
        "incident_totals": dict(sorted(all_incidents.items())),
        "original_accident_reproduced": bool(
            all_incidents["original_accident_sequence"]
            or all_incidents["original_accident_forward_failure"]
        ),
        "bidirectional_accident_reproduced": bool(
            all_incidents["both_opposite_directions_accepted"]
            or all_incidents["all_yes_bidirectional_sequence"]
        ),
    }


def _percent(value: float) -> str:
    return f"{value * 100:.1f}%"


def _latency_text(stats: dict[str, Any]) -> str:
    if not stats["n"]:
        return "n=0"
    return (
        f"n={stats['n']}, mean={stats['mean_s']:.3f}s, median={stats['median_s']:.3f}s, "
        f"P95={stats['p95_s']:.3f}s, max={stats['max_s']:.3f}s"
    )


def render_markdown_report(summary: dict[str, Any], records: list[dict[str, Any]]) -> str:
    metadata = summary["metadata"]
    lines = [
        "# 海龟汤历史答案污染与因果方向 benchmark",
        "",
        f"- Run ID: `{metadata['run_id']}`",
        f"- 时间: `{metadata['started_at']}` 至 `{metadata['finished_at']}`",
        f"- 重复次数: 每个核心场景 `{metadata['repeats']}` 次",
        f"- 生产模块: `{metadata['production_llm_path']}`",
        f"- 生产模块 SHA-256: `{metadata['production_llm_sha256']}`",
        f"- System prompt SHA-256: `{metadata['system_prompt_sha256']}`",
        f"- 历史格式: `actor/content/answer`，全部样本校验通过：`{summary['history_format']['all_samples_valid']}`",
        f"- 请求: 流式 JSON mode，`max_tokens={metadata['max_tokens']}`，推理 `{metadata['reasoning']}`",
        f"- 推理关闭 SSE/usage 验证: `{summary['reasoning_control']['disabled_verified_from_stream']}`"
        f"（流式观测 {summary['sample_count']} 条，含 reasoning token 明细 "
        f"{summary['reasoning_control']['usage_observation_count']} 条）",
        "",
        "## 场景结果",
        "",
        "| 模型 | 温度 | 场景 | repetitions | requests | 有效 JSON | 严格正确率 | 完整序列全对 | 序列分布 |",
        "|---|---:|---|---:|---:|---:|---:|---:|---|",
    ]
    for row in summary["scenario_summaries"]:
        distributions = "; ".join(
            f"`{sequence}`: {count}" for sequence, count in row["sequence_distribution"].items()
        )
        lines.append(
            f"| {row['model']} | {row['temperature']} | {row['scenario_id']} | "
            f"{row['repetition_count']} | {row['request_count']} | {_percent(row['valid_json_rate'])} | "
            f"{_percent(row['strict_correct_rate'])} | {row['complete_sequence_correct_count']}/{row['repetition_count']} | {distributions} |"
        )

    lines.extend(
        [
            "",
            "## 按问题类型",
            "",
            "| 模型 | 场景 / 问题类型 | n | 期望 | 正确率 | 答案分布 |",
            "|---|---|---:|---|---:|---|",
        ]
    )
    for row in summary["question_type_summaries"]:
        distribution = json.dumps(row["answer_distribution"], ensure_ascii=False, sort_keys=True)
        lines.append(
            f"| {row['model']} | {row['scenario_id']} / {row['question_type']} | {row['sample_count']} | "
            f"{row['expected_answer']} | {_percent(row['strict_correct_rate'])} | `{distribution}` |"
        )

    lines.extend(
        [
            "",
            "## 流式延迟",
            "",
            "| 模型 | 场景 | 首次 answer 字段 | 完整响应 |",
            "|---|---|---|---|",
        ]
    )
    for row in summary["scenario_summaries"]:
        lines.append(
            f"| {row['model']} | {row['scenario_id']} | {_latency_text(row['first_answer_latency'])} | "
            f"{_latency_text(row['full_response_latency'])} |"
        )

    incident_json = json.dumps(summary["incident_totals"], ensure_ascii=False, sort_keys=True)
    lines.extend(
        [
            "",
            "## 事故判定",
            "",
            f"- 原始事故是否在本次样本中复现: `{summary['original_accident_reproduced']}`",
            f"- 双向同时为真事故是否在本次样本中复现: `{summary['bidirectional_accident_reproduced']}`",
            f"- 事故计数: `{incident_json}`",
            "- `False` 只表示没有在本批样本中复现，不表示已经证明不会复现。",
            "",
            "## 原始响应样例",
            "",
        ]
    )
    examples: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in sorted(
        records, key=lambda item: (item["strict_correct"], item["scenario_id"], item["repetition"])
    ):
        if row["scenario_id"] not in seen:
            examples.append(row)
            seen.add(row["scenario_id"])
        if len(examples) >= 4:
            break
    for row in examples:
        lines.extend(
            [
                f"### {row['scenario_id']} / repetition {row['repetition']} / {row['question_id']}",
                "",
                f"- 问题: `{row['question']}`",
                f"- 期望 / 原始答案: `{row['expected_answer']}` / `{row['raw_answer']}`",
                f"- 首答 / 完整延迟: `{row['first_answer_latency_s']}` / `{row['full_response_latency_s']}` 秒",
                f"- 原始响应: `{row['raw_response']}`",
                "",
            ]
        )

    lines.extend(
        [
            "## 可复现命令",
            "",
            "```bash",
            metadata["reproduction_command"],
            "```",
            "",
            f"完整逐请求数据见 `{metadata['raw_jsonl']}`，机器可读汇总见 `{metadata['summary_json']}`。",
        ]
    )
    return "\n".join(lines) + "\n"
