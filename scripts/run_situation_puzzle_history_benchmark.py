from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shlex
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.db import SessionLocal  # noqa: E402
from backend.app.models import Provider  # noqa: E402
from backend.app.security.crypto import decrypt_secret  # noqa: E402
from backend.app.services.situation_puzzle_history_benchmark import (  # noqa: E402
    load_benchmark_spec,
    load_production_llm,
    render_markdown_report,
    run_model_configuration,
    summarize_records,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the Situation-Puzzle causal history pollution benchmark."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=ROOT / "benchmarks" / "situation_puzzle_causal_history_pollution.yaml",
    )
    parser.add_argument("--situation-puzzle-root", type=Path, required=True)
    parser.add_argument("--provider-name", default="AxonHub")
    parser.add_argument("--api-base", default="")
    parser.add_argument("--api-key-env", default="AXONHUB_API_KEY")
    parser.add_argument(
        "--api-key-stdin",
        action="store_true",
        help="Read one API key line from stdin without exposing it in argv.",
    )
    parser.add_argument("--models", nargs="+", default=["deepseek-v4-flash"])
    parser.add_argument("--temperatures", nargs="+", type=float, default=[0.1])
    parser.add_argument("--max-tokens", type=int, default=256)
    parser.add_argument("--reasoning", choices=["disabled"], default="disabled")
    parser.add_argument("--repeats", type=int, default=30)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--timeout-seconds", type=float, default=90.0)
    parser.add_argument("--request-retries", type=int, default=2)
    parser.add_argument("--output-root", type=Path, default=ROOT / "benchmark-results")
    return parser.parse_args()


def resolve_provider(name: str, api_key_env: str, api_key_stdin: bool) -> tuple[str, str]:
    stdin_key = sys.stdin.readline().strip() if api_key_stdin else ""
    env_key = os.getenv(api_key_env, "")
    with SessionLocal() as session:
        provider = session.query(Provider).filter(Provider.name == name).one_or_none()
        if provider is None and not stdin_key and not env_key:
            raise RuntimeError(
                f"provider {name!r} not found and environment variable {api_key_env} is empty"
            )
        api_base = provider.api_base if provider else ""
        api_key = stdin_key or env_key or decrypt_secret(provider.encrypted_api_key)
    if not api_key:
        raise RuntimeError("provider API key is empty")
    return api_base, api_key


def reproduction_command(args: argparse.Namespace, api_base: str) -> str:
    values = [
        "uv",
        "run",
        "python",
        "scripts/run_situation_puzzle_history_benchmark.py",
        "--situation-puzzle-root",
        str(args.situation_puzzle_root.resolve()),
        "--config",
        str(args.config.resolve()),
        "--provider-name",
        args.provider_name,
        "--api-base",
        api_base,
        "--models",
        *args.models,
        "--temperatures",
        *(str(value) for value in args.temperatures),
        "--max-tokens",
        str(args.max_tokens),
        "--reasoning",
        args.reasoning,
        "--repeats",
        str(args.repeats),
        "--concurrency",
        str(args.concurrency),
        "--timeout-seconds",
        str(args.timeout_seconds),
        "--request-retries",
        str(args.request_retries),
    ]
    if args.api_key_stdin:
        values.append("--api-key-stdin")
        credential_command = [
            "python3",
            "/Users/oliver/.agents/skills/bitwarden/scripts/bw_safe_get.py",
            "password",
            args.provider_name,
        ]
        return f"{shlex.join(credential_command)} | {shlex.join(values)}"
    return shlex.join(values)


async def main() -> None:
    args = parse_args()
    if args.repeats < 30:
        raise SystemExit("--repeats must be at least 30 for this core benchmark")
    if args.max_tokens != 256:
        raise SystemExit("--max-tokens must remain 256 for this benchmark")
    if args.concurrency < 1:
        raise SystemExit("--concurrency must be positive")

    spec = load_benchmark_spec(args.config)
    production_llm = load_production_llm(args.situation_puzzle_root)
    provider_api_base, api_key = resolve_provider(
        args.provider_name, args.api_key_env, args.api_key_stdin
    )
    api_base = args.api_base or provider_api_base
    if not api_base:
        raise SystemExit("provider API base is empty")

    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    output_dir = args.output_root / f"{spec['id']}-{run_id}"
    output_dir.mkdir(parents=True, exist_ok=False)
    raw_path = output_dir / "raw-responses.jsonl"
    summary_path = output_dir / "summary.json"
    report_path = output_dir / "report.md"
    started_at = datetime.now(UTC)
    all_records: list[dict] = []

    def progress(message: str) -> None:
        print(f"[{datetime.now(UTC).isoformat()}] {message}", flush=True)

    for model in args.models:
        for temperature in args.temperatures:
            records = await run_model_configuration(
                spec=spec,
                production_llm=production_llm,
                api_base=api_base,
                api_key=api_key,
                model=model,
                temperature=temperature,
                max_tokens=args.max_tokens,
                reasoning=args.reasoning,
                repeats=args.repeats,
                concurrency=args.concurrency,
                timeout_seconds=args.timeout_seconds,
                request_retries=args.request_retries,
                progress=progress,
            )
            all_records.extend(records)

    finished_at = datetime.now(UTC)
    metadata = {
        "run_id": run_id,
        "benchmark_id": spec["id"],
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "duration_s": round((finished_at - started_at).total_seconds(), 3),
        "models": args.models,
        "temperatures": args.temperatures,
        "max_tokens": args.max_tokens,
        "reasoning": args.reasoning,
        "stream": True,
        "response_format": {"type": "json_object"},
        "repeats": args.repeats,
        "concurrency": args.concurrency,
        "timeout_seconds": args.timeout_seconds,
        "request_retries": args.request_retries,
        "provider_name": args.provider_name,
        "api_base": api_base,
        "config_path": str(args.config.resolve()),
        "config_sha256": hashlib.sha256(args.config.read_bytes()).hexdigest(),
        "production_llm_path": production_llm.__benchmark_source_path__,
        "production_llm_sha256": production_llm.__benchmark_source_sha256__,
        "system_prompt_sha256": hashlib.sha256(
            production_llm.AI_HOST_SYSTEM_PROMPT.encode("utf-8")
        ).hexdigest(),
        "raw_jsonl": str(raw_path.resolve()),
        "summary_json": str(summary_path.resolve()),
        "report_markdown": str(report_path.resolve()),
        "reproduction_command": reproduction_command(args, api_base),
        "protocol_deviation": (
            "This is a local client benchmark of a remote LLM API, not a GPU training experiment; "
            "HCCS/tmux/W&B execution contracts are not applicable."
        ),
    }
    summary = summarize_records(all_records, metadata=metadata)
    with raw_path.open("w", encoding="utf-8") as handle:
        for record in sorted(
            all_records,
            key=lambda row: (
                row["model"],
                row["temperature"],
                row["scenario_id"],
                row["repetition"],
                row["question_index"],
            ),
        ):
            handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    report_path.write_text(render_markdown_report(summary, all_records), encoding="utf-8")
    print(
        json.dumps(
            {
                "ok": True,
                "run_id": run_id,
                "sample_count": len(all_records),
                "summary": str(summary_path),
                "report": str(report_path),
                "raw": str(raw_path),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )


if __name__ == "__main__":
    asyncio.run(main())
