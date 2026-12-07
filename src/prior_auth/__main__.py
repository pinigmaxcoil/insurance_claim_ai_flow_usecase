"""Command line: python -m prior_auth --case-dir <folder>."""

import argparse
import logging
from pathlib import Path

from prior_auth.config import get_settings
from prior_auth.llm import LLMError
from prior_auth.pipeline import NoReadableDocumentsError, PriorAuthPipeline


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Review a prior-authorization case.")
    parser.add_argument("--case-dir", type=Path, required=True, help="Folder with the PDFs")
    parser.add_argument("--output-dir", type=Path, help="Where to write <folder>_<case_id>.json")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx2").setLevel(logging.WARNING)

    settings = get_settings()
    try:
        output = PriorAuthPipeline.from_settings(settings).run(args.case_dir)
    except (FileNotFoundError, NoReadableDocumentsError, LLMError):
        return 1  # already logged by the run

    output_dir = args.output_dir or settings.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    # The folder name keeps cases with the same case_id (such as the synthetic ones) apart
    path = output_dir / f"{args.case_dir.resolve().name}_{output.case_id}.json"
    path.write_text(output.model_dump_json(indent=2), encoding="utf-8")

    print(f"{output.case_id}: {output.recommendation.status}")
    print(output.recommendation.reason)
    print(f"Saved to {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
