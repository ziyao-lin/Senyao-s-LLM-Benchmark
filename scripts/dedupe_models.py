"""Merge duplicate provider/model records without losing benchmark references.

The command is read-only by default. Use ``--apply`` only after taking a
database backup. For each duplicate (provider_id, model_id) group, the row
with the most historical references is kept and all dependent rows are moved
to it before the redundant rows are deleted.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from sqlalchemy import func

# Make ``python scripts/dedupe_models.py`` work from the repository root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.db import SessionLocal
from backend.app.models import BenchmarkRun, LLMModel, SpeedSample, TaskResult


def duplicate_groups(session):
    grouped = (
        session.query(LLMModel.provider_id, LLMModel.model_id, func.count(LLMModel.id))
        .group_by(LLMModel.provider_id, LLMModel.model_id)
        .having(func.count(LLMModel.id) > 1)
        .order_by(LLMModel.provider_id, LLMModel.model_id)
        .all()
    )
    return [
        session.query(LLMModel)
        .filter(LLMModel.provider_id == provider_id, LLMModel.model_id == model_id)
        .order_by(LLMModel.id)
        .all()
        for provider_id, model_id, _ in grouped
    ]


def reference_counts(session, model_id: int) -> tuple[int, int, int]:
    benchmark_runs = session.query(BenchmarkRun).filter(BenchmarkRun.model_id == model_id).count()
    task_results = session.query(TaskResult).filter(TaskResult.model_id == model_id).count()
    speed_samples = session.query(SpeedSample).filter(SpeedSample.model_id == model_id).count()
    return benchmark_runs, task_results, speed_samples


def plan(session) -> list[dict]:
    output = []
    for rows in duplicate_groups(session):
        refs = {row.id: reference_counts(session, row.id) for row in rows}
        canonical = max(rows, key=lambda row: (sum(refs[row.id]), *refs[row.id], -row.id))
        output.append(
            {
                "provider_id": canonical.provider_id,
                "model_id": canonical.model_id,
                "keep_id": canonical.id,
                "remove_ids": [row.id for row in rows if row.id != canonical.id],
                "references": {str(row.id): refs[row.id] for row in rows},
            }
        )
    return output


def apply_plan(session, actions: list[dict]) -> None:
    for action in actions:
        keep_id = action["keep_id"]
        remove_ids = action["remove_ids"]
        if not remove_ids:
            continue
        for model_id in remove_ids:
            session.query(BenchmarkRun).filter(BenchmarkRun.model_id == model_id).update(
                {BenchmarkRun.model_id: keep_id}, synchronize_session=False
            )
            session.query(TaskResult).filter(TaskResult.model_id == model_id).update(
                {TaskResult.model_id: keep_id}, synchronize_session=False
            )
            session.query(SpeedSample).filter(SpeedSample.model_id == model_id).update(
                {SpeedSample.model_id: keep_id}, synchronize_session=False
            )
            session.query(LLMModel).filter(LLMModel.id == model_id).delete(synchronize_session=False)
    session.commit()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="apply the merge; default is a read-only plan")
    args = parser.parse_args()

    with SessionLocal() as session:
        actions = plan(session)
        print(json.dumps({"apply": args.apply, "groups": actions}, ensure_ascii=False, indent=2))
        if args.apply:
            apply_plan(session, actions)
            remaining = len(duplicate_groups(session))
            if remaining:
                raise RuntimeError(f"duplicate groups remain after merge: {remaining}")
            print(json.dumps({"ok": True, "remaining_duplicate_groups": 0}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
