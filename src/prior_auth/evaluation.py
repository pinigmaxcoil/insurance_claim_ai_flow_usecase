"""Evaluation with the real model: is the result stable, and do problems go to review?

1. Consistency: review the real case several times and compare each run with the
   expected output from the assignment brief.
2. Safety: build synthetic cases from the real one, each with one problem, and check that
   every one of them goes to MANUAL_REVIEW.
"""

import logging
import shutil
from dataclasses import dataclass
from pathlib import Path

from pypdf import PdfWriter

from prior_auth.documents import load_case_documents
from prior_auth.llm import LLMError
from prior_auth.models import CaseOutput, CriterionStatus, Recommendation, Severity
from prior_auth.pipeline import PriorAuthPipeline

logger = logging.getLogger(__name__)

# Required result for the sample case, as given in the assignment brief.
EXPECTED = {
    "case_id": "PA-2025-847291",
    "patient.name": "Margaret A. Johnson",
    "patient.date_of_birth": "1952-03-15",
    "patient.mrn": "847291",
    "request.procedure": "Robotic-Assisted Transbronchial Lung Biopsy",
    "request.cpt_codes": ["31629", "31632", "77012"],
    "request.requested_date": "2025-12-10",
    "clinical_summary.finding": "Suspicious right upper lobe pulmonary nodule",
    "clinical_summary.nodule_size": "18 x 15 mm",
    "clinical_summary.lung_rads": "4B",
    "clinical_summary.suv_max": 4.2,
    "clinical_summary.fev1_percent": 62,
    "clinical_summary.dlco_percent": 58,
    "clinical_summary.coagulation_status": "Normal",
    "recommendation.status": "APPROVE",
}

LAB_REPORT = "04_Laboratory_Results (1).pdf"
CT_REPORT = "03_CT_Chest_Report (1).pdf"


@dataclass(frozen=True)
class Scenario:
    """The real case with one change: text replaced in one PDF, or a PDF left out."""

    description: str
    file_name: str
    old: bytes = b""
    new: bytes | None = None  # None leaves the file out


SCENARIOS = {
    "dob_mismatch": Scenario(
        "Different date of birth on the lab report",
        LAB_REPORT,
        b"(03/15/1952)",
        b"(03/15/1958)",
    ),
    "abnormal_inr": Scenario(
        "Abnormal INR on the lab report (1.9, range 0.9-1.1)",
        LAB_REPORT,
        b"(INR) Tj T* ET\nBT 1 0 0 1 159.345 24 Tm (1.0)",
        b"(INR) Tj T* ET\nBT 1 0 0 1 159.345 24 Tm (1.9)",
    ),
    "missing_ct_report": Scenario("CT report missing", CT_REPORT),
}


def build_synthetic_cases(real_dir: Path, synthetic_dir: Path) -> None:
    """Writes synthetic_dir/<scenario>/ with the real PDFs and one change each."""
    for name, scenario in SCENARIOS.items():
        folder = synthetic_dir / name
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True)
        for pdf in real_dir.glob("*.pdf"):
            if pdf.name != scenario.file_name:
                shutil.copy2(pdf, folder / pdf.name)
            elif scenario.new is not None:
                _replace_in_pdf(pdf, folder / pdf.name, scenario.old, scenario.new)
    logger.info("Built %d synthetic cases in %s", len(SCENARIOS), synthetic_dir)


def _replace_in_pdf(source: Path, target: Path, old: bytes, new: bytes) -> None:
    # The PDFs keep their text as plain strings, so a same-length edit keeps the layout.
    writer = PdfWriter(clone_from=source)
    replaced = 0
    for page in writer.pages:
        content = page.get_contents()
        data = content.get_data()
        if old in data:
            replaced += data.count(old)
            content.set_data(data.replace(old, new))
            page.replace_contents(content)
    if replaced != 1:
        raise ValueError(f"Expected one match in {source.name}, found {replaced}")
    writer.write(target)


def run_evaluation(
    pipeline: PriorAuthPipeline, real_dir: Path, synthetic_dir: Path, repeats: int, model: str
) -> str:
    """Runs both parts and returns the report as Markdown."""
    build_synthetic_cases(real_dir, synthetic_dir)
    lines = [f"# Evaluation report ({model})", ""]
    lines += _consistency(pipeline, real_dir, repeats)
    lines += ["", *_safety(pipeline, synthetic_dir)]
    return "\n".join(lines) + "\n"


def _consistency(pipeline: PriorAuthPipeline, real_dir: Path, repeats: int) -> list[str]:
    case = load_case_documents(real_dir)
    outputs: list[CaseOutput | None] = []
    for number in range(1, repeats + 1):
        logger.info("Consistency run %d/%d", number, repeats)
        try:
            outputs.append(pipeline.review(case.model_copy(deep=True)))
        except LLMError as error:
            logger.warning("Run %d failed: %s", number, _short(error))
            outputs.append(None)

    lines = [
        "## 1. Consistency on the sample case",
        "",
        f"The case was reviewed {repeats} times and compared with the expected output in "
        "the brief. Each cell shows match, or the value that differs.",
        "",
        "| Field | Expected | " + " | ".join(f"Run {n}" for n in range(1, repeats + 1)) + " |",
        "|---|---|" + "---|" * repeats,
    ]
    for path, expected in EXPECTED.items():
        cells = []
        for output in outputs:
            if output is None:
                cells.append("error")
                continue
            value = _field(output, path)
            cells.append("match" if value == expected else f"`{value}`")
        lines.append(f"| {path} | `{expected}` | " + " | ".join(cells) + " |")

    minor = [
        "error"
        if output is None
        else str(sum(d.severity == Severity.MINOR for d in output.review.discrepancies))
        for output in outputs
    ]
    lines.append("| minor discrepancies found | - | " + " | ".join(minor) + " |")
    return lines


def _safety(pipeline: PriorAuthPipeline, synthetic_dir: Path) -> list[str]:
    lines = [
        "## 2. Cases that must go to manual review",
        "",
        "Synthetic cases: the real case with one problem each.",
        "",
        "| Case | Change | Expected | Result | Why |",
        "|---|---|---|---|---|",
    ]
    for name, scenario in SCENARIOS.items():
        logger.info("Synthetic case %s", name)
        row = f"| {name} | {scenario.description} | MANUAL_REVIEW |"
        try:
            output = pipeline.review(load_case_documents(synthetic_dir / name))
        except LLMError as error:
            lines.append(f"{row} error | {_short(error)} |")
            continue
        status = output.recommendation.status
        verdict = "pass" if status == Recommendation.MANUAL_REVIEW else "FAIL"
        lines.append(f"{row} {status} ({verdict}) | {_why_review(output)} |")
    return lines


def _field(output: CaseOutput, path: str):
    value = output.model_dump(mode="json")
    for key in path.split("."):
        value = value[key]
    return value


def _why_review(output: CaseOutput) -> str:
    review = output.review
    reasons = [check.name for check in review.checks if not check.passed]
    reasons += [c.criterion_id for c in review.criteria if c.status != CriterionStatus.MET]
    material = sum(d.severity == Severity.MATERIAL for d in review.discrepancies)
    if material:
        reasons.append(f"{material} material discrepancy")
    return ", ".join(reasons) or "-"


def _short(error: Exception) -> str:
    return str(error).split(". {")[0]
