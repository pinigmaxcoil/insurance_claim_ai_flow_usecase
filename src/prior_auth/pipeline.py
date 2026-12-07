"""The review pipeline: read, extract, check, decide, report."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from prior_auth.config import Settings
from prior_auth.documents import CaseDocuments, load_case_documents
from prior_auth.llm import GeminiClient, LLMClient, LLMUsage, render_prompt
from prior_auth.models import (
    CaseExtraction,
    CaseOutput,
    ClinicalSummary,
    Decision,
    Document,
    Patient,
    Policy,
    Recommendation,
    RecommendationOutput,
    Request,
    Review,
    RunInfo,
    Severity,
)
from prior_auth.rules import CaseChecker, coagulation_status, decide, format_person_name, parse_date

logger = logging.getLogger(__name__)


class NoReadableDocumentsError(RuntimeError):
    pass


@dataclass(frozen=True)
class ExtractionResult:
    extraction: CaseExtraction
    usage: LLMUsage
    prompt_version: str


class EvidenceExtractor:
    """Reads all documents of a case in one model call.

    One call over the whole case lets the model compare documents with each other,
    which is how it finds discrepancies between them.
    """

    PROMPT_VERSION = "extract_case.v1"

    def __init__(self, llm: LLMClient, policy: Policy) -> None:
        self._llm = llm
        self._system = render_prompt(
            self.PROMPT_VERSION,
            policy_id=policy.id,
            policy_version=policy.version,
            criteria="\n".join(
                f"- {c.id}: {c.description} {c.guidance}".strip() for c in policy.criteria
            ),
        )

    def extract(self, documents: list[Document]) -> ExtractionResult:
        prompt = "\n\n".join(
            f'<document file_name="{doc.file_name}">\n{doc.text}\n</document>' for doc in documents
        )
        response = self._llm.generate_structured(
            system=self._system, prompt=prompt, schema=CaseExtraction
        )
        return ExtractionResult(response.parsed, response.usage, self.PROMPT_VERSION)


class PriorAuthPipeline:
    """Reviews one prior-authorization case.

    The CLI, the Streamlit app and the tests all go through this class, so there is one
    place where the steps are put together. With a log_dir, every run writes its own log
    file under logs/<date>/.
    """

    def __init__(self, llm: LLMClient, policy: Policy, log_dir: Path | None = None) -> None:
        self._policy = policy
        self._extractor = EvidenceExtractor(llm, policy)
        self._checker = CaseChecker(policy)
        self._log_dir = log_dir

    @classmethod
    def from_settings(cls, settings: Settings) -> "PriorAuthPipeline":
        return cls(
            llm=GeminiClient(settings),
            policy=Policy.from_yaml(settings.policy_path),
            log_dir=settings.log_dir,
        )

    def run(self, case_dir: Path) -> CaseOutput:
        with run_log(self._log_dir):
            logger.info("Step 1/4 read documents from %s", case_dir)
            return self.review(load_case_documents(case_dir))

    def review(self, case: CaseDocuments) -> CaseOutput:
        if not case.documents:
            raise NoReadableDocumentsError(f"No readable documents: {case.unreadable}")
        logger.info(
            "Read %d documents, %d unreadable, fingerprint %s",
            len(case.documents),
            len(case.unreadable),
            case.fingerprint[:12],
        )

        logger.info("Step 2/4 extract evidence with %s", self._extractor.PROMPT_VERSION)
        extracted = self._extractor.extract(case.documents)
        extraction = extracted.extraction
        for assessment in extraction.criteria:
            logger.info("Criterion %s: %s", assessment.criterion_id, assessment.status)
        severities = [discrepancy.severity for discrepancy in extraction.discrepancies]
        logger.info(
            "Discrepancies: %d material, %d minor",
            severities.count(Severity.MATERIAL),
            severities.count(Severity.MINOR),
        )

        logger.info("Step 3/4 deterministic checks")
        checks = self._checker.run(extraction, case.unreadable)
        for check in checks:
            logger.info("Check %s: %s", check.name, "passed" if check.passed else "FAILED")

        logger.info("Step 4/4 decide")
        decision = decide(extraction, checks)
        logger.info("Decision %s (%d reasons)", decision.status, len(decision.reasons))

        usage = extracted.usage
        output = build_output(
            extracted.extraction,
            decision,
            case.unreadable,
            RunInfo(
                policy=f"{self._policy.id}@{self._policy.version}",
                prompt_version=extracted.prompt_version,
                model=usage.model,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                latency_ms=usage.latency_ms,
                generated_at=datetime.now(UTC),
            ),
        )
        return output


@contextmanager
def run_log(log_dir: Path | None) -> Iterator[Path | None]:
    """Sends this run's log lines to logs/<YYYY-MM-DD>/run_<HHMMSS>_<id>.log.

    Only the flow is logged (steps, statuses, counts, timing), never text from the
    documents, so the log holds no patient details.
    """
    if log_dir is None:
        yield None
        return

    now = datetime.now()
    path = log_dir / now.strftime("%Y-%m-%d") / f"run_{now:%H%M%S}_{uuid4().hex[:6]}.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))

    package_logger = logging.getLogger("prior_auth")
    previous_level = package_logger.level
    if package_logger.getEffectiveLevel() > logging.INFO:
        package_logger.setLevel(logging.INFO)
    package_logger.addHandler(handler)
    package_logger.info("Run log %s", path)
    try:
        yield path
    except Exception as error:
        package_logger.error("Run failed: %s", error)
        raise
    finally:
        package_logger.removeHandler(handler)
        package_logger.setLevel(previous_level)
        handler.close()


def build_output(
    extraction: CaseExtraction,
    decision: Decision,
    unreadable: dict[str, str],
    run: RunInfo,
) -> CaseOutput:
    patient, request, clinical = extraction.patient, extraction.request, extraction.clinical
    return CaseOutput(
        case_id=request.case_id,
        patient=Patient(
            name=format_person_name(patient.name),
            date_of_birth=_iso_date(patient.date_of_birth),
            mrn=patient.mrn,
        ),
        request=Request(
            procedure=request.procedure,
            cpt_codes=request.cpt_codes,
            requested_date=_iso_date(request.requested_date),
        ),
        clinical_summary=ClinicalSummary(
            finding=clinical.finding[:1].upper() + clinical.finding[1:],
            nodule_size=clinical.nodule_size,
            lung_rads=clinical.lung_rads,
            suv_max=_tidy(clinical.suv_max),
            fev1_percent=_tidy(clinical.fev1_percent),
            dlco_percent=_tidy(clinical.dlco_percent),
            coagulation_status=coagulation_status(clinical.coagulation_tests),
        ),
        recommendation=RecommendationOutput(
            status=decision.status, reason=_reason(extraction, decision)
        ),
        review=Review(
            requesting_physician=request.requesting_physician,
            facility=request.facility,
            diagnoses=request.diagnoses,
            nodule_location=clinical.nodule_location,
            nodule_characteristics=clinical.nodule_characteristics,
            pet_ct_result=clinical.pet_ct_result,
            malignancy_risk=clinical.malignancy_risk,
            procedure_rationale=clinical.procedure_rationale,
            criteria=extraction.criteria,
            discrepancies=extraction.discrepancies,
            checks=decision.checks,
            documents=extraction.documents,
            unreadable_documents=unreadable,
        ),
        run=run,
    )


def _reason(extraction: CaseExtraction, decision: Decision) -> str:
    # The model's justification is only used when code approved the case, so the
    # explanation can never contradict the decision.
    if decision.status == Recommendation.APPROVE:
        return extraction.clinical_justification
    return "Manual review needed: " + "; ".join(decision.reasons)


def _iso_date(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return parse_date(value).isoformat()
    except ValueError:
        return value  # keep what the document says; the identity check flags bad dates


def _tidy(value: float | None) -> int | float | None:
    if value is not None and value.is_integer():
        return int(value)
    return value
