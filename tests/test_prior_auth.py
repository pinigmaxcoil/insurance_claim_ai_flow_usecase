"""Offline tests: a fake LLM and a synthetic patient, so no API key and no real case data."""

from datetime import date

import pytest
from pydantic import BaseModel, ValidationError
from pypdf import PdfWriter

from prior_auth.config import PROJECT_ROOT
from prior_auth.documents import CaseDocuments, load_case_documents
from prior_auth.llm import LLMResponse, LLMUsage
from prior_auth.models import (
    CaseExtraction,
    Check,
    Citation,
    ClinicalFindings,
    CriterionAssessment,
    CriterionStatus,
    Discrepancy,
    Document,
    DocumentProfile,
    DocumentType,
    LabValue,
    PatientDetails,
    Policy,
    Recommendation,
    RequestDetails,
    Severity,
)
from prior_auth.pipeline import NoReadableDocumentsError, PriorAuthPipeline
from prior_auth.rules import (
    CaseChecker,
    CoagulationStatus,
    coagulation_status,
    decide,
    format_person_name,
    parse_date,
)


class FakeLLMClient:
    """Returns a fixed answer and remembers what it was asked."""

    def __init__(self, answer: BaseModel) -> None:
        self.answer = answer
        self.calls: list[dict] = []

    def generate_structured(self, *, system: str, prompt: str, schema: type) -> LLMResponse:
        self.calls.append({"system": system, "prompt": prompt, "schema": schema})
        usage = LLMUsage(model="fake", input_tokens=0, output_tokens=0, latency_ms=0)
        return LLMResponse(parsed=self.answer, usage=usage)


@pytest.fixture
def policy() -> Policy:
    return Policy.from_yaml(PROJECT_ROOT / "policies" / "robotic_lung_biopsy.yaml")


@pytest.fixture
def extraction(policy) -> CaseExtraction:
    """A synthetic case that should be approved. Each test changes one thing."""
    return CaseExtraction(
        documents=[
            DocumentProfile(
                file_name=f"{document_type}.pdf",
                document_type=document_type,
                patient_name="DOE, JANE Q.",
                date_of_birth="07/04/1960",
                mrn=None if document_type == DocumentType.PRIOR_AUTH_FORM else "1001",
            )
            for document_type in policy.required_documents
        ],
        patient=PatientDetails(name="DOE, JANE Q.", date_of_birth="07/04/1960", mrn="1001"),
        request=RequestDetails(
            case_id="PA-TEST-1",
            procedure="Robotic-Assisted Transbronchial Lung Biopsy",
            cpt_codes=["31629"],
            diagnoses=["R91.1 - Solitary pulmonary nodule"],
            requested_date="January 5, 2026",
            requesting_physician="Test Physician, MD",
            facility="Test Hospital",
        ),
        clinical=ClinicalFindings(
            finding="suspicious left lower lobe pulmonary nodule",
            nodule_location="left lower lobe",
            nodule_size="20 x 16 mm",
            nodule_characteristics="solid, spiculated",
            lung_rads="4B",
            pet_ct_result="FDG-avid",
            suv_max=3.5,
            malignancy_risk="60%",
            fev1_percent=70.0,
            dlco_percent=65.5,
            coagulation_tests=[
                LabValue(name="INR", value=1.0, unit=None, reference_low=0.9, reference_high=1.1)
            ],
            procedure_rationale="Peripheral lesion reachable through the airways.",
        ),
        criteria=[
            CriterionAssessment(
                criterion_id=criterion_id,
                status=CriterionStatus.MET,
                rationale="Documented.",
                citations=[Citation(file_name="notes.pdf", page=1, quote="see note")],
            )
            for criterion_id in sorted(policy.criterion_ids)
        ],
        discrepancies=[],
        clinical_justification="The findings support tissue sampling.",
    )


@pytest.fixture
def case() -> CaseDocuments:
    return CaseDocuments(
        documents=[Document(file_name="notes.pdf", pages=["Lung-RADS 4B", "Impression"])],
        unreadable={},
        fingerprint="abc123",
    )


def failed(checks: list[Check]) -> set[str]:
    return {check.name for check in checks if not check.passed}


# Policy and documents


def test_duplicate_criterion_ids_are_rejected():
    criterion = {"id": "same", "description": "anything"}
    with pytest.raises(ValidationError, match="Duplicate criterion ids"):
        Policy(id="p", version="1", procedure="x", required_documents=[], criteria=[criterion] * 2)


def test_bad_files_are_reported_not_raised(tmp_path):
    (tmp_path / "broken.pdf").write_bytes(b"this is not a pdf")
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.write(tmp_path / "scanned.pdf")

    case = load_case_documents(tmp_path)

    assert case.documents == []
    assert set(case.unreadable) == {"broken.pdf", "scanned.pdf"}


# Normalization


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("JOHNSON, MARGARET A.", "Margaret A. Johnson"), ("SMITH-JONES,  ANNA", "Anna Smith-Jones")],
)
def test_format_person_name(raw, expected):
    assert format_person_name(raw) == expected


@pytest.mark.parametrize("raw", ["03/15/1952", "March 15, 1952", "1952-03-15"])
def test_parse_date_accepts_common_formats(raw):
    assert parse_date(raw) == date(1952, 3, 15)


def test_coagulation_status():
    inr = dict(name="INR", unit=None, reference_low=0.9, reference_high=1.1)
    assert coagulation_status([LabValue(value=1.0, **inr)]) == CoagulationStatus.NORMAL
    assert coagulation_status([LabValue(value=1.8, **inr)]) == CoagulationStatus.ABNORMAL
    assert coagulation_status([]) == CoagulationStatus.NOT_DOCUMENTED


# Deterministic checks


def test_clean_case_passes_every_check(policy, extraction):
    assert failed(CaseChecker(policy).run(extraction, unreadable={})) == set()


def test_missing_required_document_fails(policy, extraction):
    extraction.documents = [
        doc for doc in extraction.documents if doc.document_type != DocumentType.LAB_RESULTS
    ]
    assert failed(CaseChecker(policy).run(extraction, unreadable={})) == {
        "required_documents_present"
    }


def test_identity_check_ignores_format_but_catches_conflicts(policy, extraction):
    extraction.documents[0].patient_name = "Jane Q. Doe"
    assert failed(CaseChecker(policy).run(extraction, unreadable={})) == set()

    extraction.documents[1].date_of_birth = "07/05/1960"
    assert failed(CaseChecker(policy).run(extraction, unreadable={})) == {"same_patient_everywhere"}


# Decision


def test_minor_discrepancy_does_not_block_approval(policy, extraction):
    extraction.discrepancies = [
        Discrepancy(description="typo", severity=Severity.MINOR, citations=[])
    ]
    checks = CaseChecker(policy).run(extraction, unreadable={})
    assert decide(extraction, checks).status == Recommendation.APPROVE


@pytest.mark.parametrize("problem", ["material_discrepancy", "unmet_criterion"])
def test_problems_go_to_manual_review(policy, extraction, problem):
    if problem == "material_discrepancy":
        extraction.discrepancies = [
            Discrepancy(description="differs", severity=Severity.MATERIAL, citations=[])
        ]
    else:
        extraction.criteria[0].status = CriterionStatus.INSUFFICIENT

    decision = decide(extraction, CaseChecker(policy).run(extraction, unreadable={}))

    assert decision.status == Recommendation.MANUAL_REVIEW
    assert len(decision.reasons) == 1


# Pipeline end to end


def test_clean_case_end_to_end(policy, extraction, case):
    llm = FakeLLMClient(extraction)

    output = PriorAuthPipeline(llm, policy).review(case)
    data = output.model_dump(mode="json")

    call = llm.calls[0]
    assert call["schema"] is CaseExtraction
    assert all(criterion_id in call["system"] for criterion_id in policy.criterion_ids)
    assert '<document file_name="notes.pdf">' in call["prompt"]
    assert "[page 2]\nImpression" in call["prompt"]

    assert data["patient"] == {"name": "Jane Q. Doe", "date_of_birth": "1960-07-04", "mrn": "1001"}
    assert data["request"]["requested_date"] == "2026-01-05"
    assert data["clinical_summary"]["finding"] == "Suspicious left lower lobe pulmonary nodule"
    assert data["clinical_summary"]["fev1_percent"] == 70
    assert data["clinical_summary"]["coagulation_status"] == "Normal"
    assert data["recommendation"] == {
        "status": "APPROVE",
        "reason": "The findings support tissue sampling.",
    }


def test_unreadable_file_sends_case_to_review(policy, extraction, case):
    case.unreadable = {"labs.pdf": "has no text layer (scanned image?)"}

    output = PriorAuthPipeline(FakeLLMClient(extraction), policy).review(case)

    assert output.recommendation.status == Recommendation.MANUAL_REVIEW
    assert "labs.pdf" in output.recommendation.reason


def test_case_without_readable_documents_stops_early(policy, extraction):
    empty = CaseDocuments(documents=[], unreadable={"a.pdf": "broken"}, fingerprint="x")
    with pytest.raises(NoReadableDocumentsError):
        PriorAuthPipeline(FakeLLMClient(extraction), policy).review(empty)


def test_run_log_records_the_flow_without_patient_data(
    policy, extraction, case, tmp_path, monkeypatch
):
    monkeypatch.setattr("prior_auth.pipeline.load_case_documents", lambda _: case)
    extraction.discrepancies = [
        Discrepancy(description="SECRET", severity=Severity.MINOR, citations=[])
    ]
    pipeline = PriorAuthPipeline(FakeLLMClient(extraction), policy, log_dir=tmp_path / "logs")

    pipeline.run(tmp_path)

    [log_file] = (tmp_path / "logs").glob("*/run_*.log")
    text = log_file.read_text()
    assert all(f"Step {n}/4" in text for n in range(1, 5))
    assert "Decision APPROVE" in text
    assert "SECRET" not in text
    assert "DOE" not in text
