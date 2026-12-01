"""Offline report/review template CLI. No provider, database or auto judge."""

import argparse
import json
from pathlib import Path
from typing import Any

from .contracts import Contract
from .evaluation_inputs import DEFAULT_INPUT_DIRECTORY, EvaluationError, load_inputs
from .evaluation_records import write_record
from .evaluation_report import compare_runs, load_run, summarize
from .evaluation_reviews import review_template


class ComparisonRecord(Contract):
    comparison: dict[str, Any]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Report structural checks and semantic reviews for fixed evaluations"
    )
    parser.add_argument("directory", type=Path)
    parser.add_argument("--inputs", type=Path, default=DEFAULT_INPUT_DIRECTORY)
    parser.add_argument("--reviews", type=Path)
    parser.add_argument("--compare", type=Path)
    parser.add_argument("--previous-reviews", type=Path)
    parser.add_argument("--review-template", action="store_true")
    args = parser.parse_args()
    try:
        inputs = load_inputs(args.inputs)
        if args.review_template:
            if (
                args.reviews
                or args.compare
                or args.previous_reviews
                or (args.directory / "reviews.json").exists()
            ):
                raise EvaluationError("review_template_requires_new_file_without_other_actions")
            recorded = load_run(args.directory)
            if recorded.run.input_hashes != inputs.hashes:
                raise EvaluationError("evaluation_inputs_do_not_match_run")
            write_record(
                args.directory, "reviews.json", review_template(args.directory, recorded.run)
            )
            print(
                json.dumps(
                    {
                        "run_id": str(recorded.run.run_id),
                        "review_template": "reviews.json",
                        "review_state": "unreviewed",
                    }
                )
            )
            return 0
        if args.previous_reviews and not args.compare:
            raise EvaluationError("previous_reviews_requires_comparison")
        summary = summarize(args.directory, inputs, reviews=args.reviews)
        write_record(args.directory, "summary.json", summary)
        if args.compare:
            comparison = compare_runs(
                args.directory,
                args.compare,
                inputs,
                reviews=args.reviews,
                previous_reviews=args.previous_reviews,
            )
            write_record(args.directory, "comparison.json", ComparisonRecord(comparison=comparison))
        print(
            json.dumps(
                {
                    "run_id": str(summary.run_id),
                    "mode": summary.mode,
                    "counts": summary.counts,
                    "quality_acceptance": summary.quality_acceptance,
                    "reasons": summary.reasons,
                    "summary": "summary.json",
                    "comparison": "comparison.json" if args.compare else None,
                }
            )
        )
        return 0
    except EvaluationError as error:
        print(json.dumps({"error": str(error)}))
        return 2
    except Exception:
        print(json.dumps({"error": "evaluation_reporting_failed"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
