"""Operator-only evaluation CLI; never invoked by startup or deployment."""

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

from .evaluation_inputs import DEFAULT_INPUT_DIRECTORY, EvaluationError, load_inputs
from .evaluation_records import CaseRecord
from .evaluation_runner import run_evaluation
from .settings import Settings


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Record a fixed local evaluation without approving semantic quality"
    )
    parser.add_argument("--mode", choices=["retrieval", "answer"], default="retrieval")
    parser.add_argument("--case", action="append", default=[], dest="cases")
    parser.add_argument("--inputs", type=Path, default=DEFAULT_INPUT_DIRECTORY)
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--now", help="Explicit timezone-aware ISO reference clock; requests remain unchanged"
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--allow-remote", action="store_true")
    args = parser.parse_args()
    try:
        inputs = load_inputs(args.inputs)
        now = datetime.fromisoformat(args.now) if args.now else datetime.now(UTC)

        def receipt(record: CaseRecord) -> None:
            print(
                json.dumps(
                    {
                        "case_id": record.case_id,
                        "outcome": record.outcome,
                        "phase": record.phase,
                        "fixed_error_code": record.failure_code,
                        "model_calls": record.model_calls,
                        "elapsed_ms": round(record.elapsed_ms, 1),
                    }
                ),
                flush=True,
            )

        directory, record = asyncio.run(
            run_evaluation(
                inputs,
                Settings(),
                mode=args.mode,
                selected_ids=tuple(args.cases),
                now=now,
                output=args.output,
                dry_run=args.dry_run,
                allow_remote=args.allow_remote,
                on_case=receipt,
            )
        )
        print(
            json.dumps(
                {
                    "run_id": str(record.run_id),
                    "status": record.status,
                    "mode": record.mode,
                    "planned_cases": len(record.planned_case_ids),
                    "selected_cases": len(record.selected_case_ids),
                    "recorded_cases": len(record.recorded_case_ids),
                    "quality_acceptance": record.quality_acceptance,
                    "artifact_directory": str(directory),
                }
            )
        )
        return 0 if record.status in {"completed", "dry_run"} else 1
    except KeyboardInterrupt:
        print(json.dumps({"error": "evaluation_cancelled"}))
        return 130
    except EvaluationError as error:
        print(json.dumps({"error": str(error)}))
        return 2
    except Exception:
        print(json.dumps({"error": "evaluation_failed"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
