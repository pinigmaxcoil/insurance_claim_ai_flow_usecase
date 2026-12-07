"""Run the evaluation from the terminal (real model, about 10 minutes).

    python run_locally/run_eval.py --repeats 3

Builds the synthetic cases in materials/synthetic/ from materials/real/, then writes the
report to output/eval_report.md.
"""

import argparse
import logging
from pathlib import Path

from prior_auth.config import PROJECT_ROOT, get_settings
from prior_auth.evaluation import run_evaluation
from prior_auth.pipeline import PriorAuthPipeline

MATERIALS = PROJECT_ROOT / "materials"


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate the pipeline with the real model.")
    parser.add_argument("--case-dir", type=Path, default=MATERIALS / "real")
    parser.add_argument("--synthetic-dir", type=Path, default=MATERIALS / "synthetic")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--report", type=Path, default=PROJECT_ROOT / "output" / "eval_report.md")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")
    logging.getLogger("google_genai").setLevel(logging.WARNING)

    settings = get_settings()
    report = run_evaluation(
        PriorAuthPipeline.from_settings(settings),
        args.case_dir,
        args.synthetic_dir,
        args.repeats,
        settings.gemini_model,
    )

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(report, encoding="utf-8")
    print("\n" + report)
    print(f"Saved to {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
