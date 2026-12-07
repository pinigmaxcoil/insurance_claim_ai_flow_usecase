"""Data models for the whole pipeline: documents, policy, extraction, decision, output.

The extraction models double as the response schema sent to the model, so their field
descriptions are part of the prompt. Values there are copied as written in the
documents; names and dates are normalized in code.
"""

from datetime import datetime
from enum import StrEnum
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, model_validator

# --- Documents and policy ----------------------------------------------------------------


class DocumentType(StrEnum):
    PRIOR_AUTH_FORM = "prior_auth_form"
    CLINICAL_NOTES = "clinical_notes"
    IMAGING_REPORT = "imaging_report"
    LAB_RESULTS = "lab_results"
    PULMONARY_FUNCTION_TEST = "pulmonary_function_test"
    OTHER = "other"


class Document(BaseModel):
    """A source document as loaded from disk, one string per page."""

    file_name: str
    pages: list[str]

    @property
    def text(self) -> str:
        return "\n".join(f"[page {n}]\n{page}" for n, page in enumerate(self.pages, start=1))


class Criterion(BaseModel):
    id: str
    description: str
    guidance: str = ""


class Policy(BaseModel):
    """Coverage criteria for one procedure, kept as data so clinicians can change them."""

    id: str
    version: str
    procedure: str
    required_documents: list[DocumentType]
    criteria: list[Criterion]

    @model_validator(mode="after")
    def _criterion_ids_are_unique(self) -> "Policy":
        ids = [criterion.id for criterion in self.criteria]
        if len(ids) != len(set(ids)):
            raise ValueError(f"Duplicate criterion ids in policy {self.id!r}")
        return self

    @classmethod
    def from_yaml(cls, path: Path) -> "Policy":
        with path.open(encoding="utf-8") as file:
            return cls.model_validate(yaml.safe_load(file))

    @property
    def criterion_ids(self) -> set[str]:
        return {criterion.id for criterion in self.criteria}


# --- LLM extraction schema ---------------------------------------------------------------


class Citation(BaseModel):
    file_name: str
    page: int
    quote: str = Field(description="Short verbatim quote that supports the statement.")


class DocumentProfile(BaseModel):
    file_name: str
    document_type: DocumentType
    patient_name: str | None = Field(description="Patient name exactly as written.")
    date_of_birth: str | None = Field(description="Date of birth exactly as written.")
    mrn: str | None = Field(description="Medical record number, if the document shows one.")


class PatientDetails(BaseModel):
    name: str
    date_of_birth: str
    mrn: str | None


class RequestDetails(BaseModel):
    case_id: str = Field(description="Prior-authorization tracking number.")
    procedure: str
    cpt_codes: list[str] = Field(description="CPT codes only, e.g. '31629'.")
    diagnoses: list[str] = Field(description="ICD-10 code and description, one per item.")
    requested_date: str | None = Field(description="Requested date of service, as written.")
    requesting_physician: str | None
    facility: str | None


class LabValue(BaseModel):
    name: str
    value: float
    unit: str | None
    reference_low: float | None
    reference_high: float | None


class ClinicalFindings(BaseModel):
    finding: str = Field(
        description=(
            "Main finding as a short label: how concerning, where, what. "
            "No size and no texture such as solid or part-solid."
        )
    )
    nodule_location: str | None
    nodule_size: str | None = Field(description="Size as reported by the imaging report.")
    nodule_characteristics: str | None
    lung_rads: str | None = Field(description="Lung-RADS category only, e.g. '4B'.")
    pet_ct_result: str | None
    suv_max: float | None
    malignancy_risk: str | None
    fev1_percent: float | None = Field(description="FEV1 as percent of predicted.")
    dlco_percent: float | None = Field(description="DLCO as percent of predicted.")
    coagulation_tests: list[LabValue] = Field(description="PT, INR, PTT and similar.")
    procedure_rationale: str | None = Field(
        description="Why this procedure was chosen over the alternatives."
    )


class CriterionStatus(StrEnum):
    MET = "met"
    NOT_MET = "not_met"
    INSUFFICIENT = "insufficient_information"


class CriterionAssessment(BaseModel):
    criterion_id: str
    status: CriterionStatus
    rationale: str
    citations: list[Citation]


class Severity(StrEnum):
    MATERIAL = "material"
    MINOR = "minor"


class Discrepancy(BaseModel):
    description: str
    severity: Severity
    citations: list[Citation]


class CaseExtraction(BaseModel):
    """Everything the model reads out of one case."""

    documents: list[DocumentProfile]
    patient: PatientDetails
    request: RequestDetails
    clinical: ClinicalFindings
    criteria: list[CriterionAssessment]
    discrepancies: list[Discrepancy]
    clinical_justification: str = Field(
        description="One or two sentences on whether the findings support the request."
    )


# --- Decision ----------------------------------------------------------------------------


class Recommendation(StrEnum):
    APPROVE = "APPROVE"
    MANUAL_REVIEW = "MANUAL_REVIEW"


class Check(BaseModel):
    """One deterministic check run by code, kept for the audit trail."""

    name: str
    passed: bool
    detail: str


class Decision(BaseModel):
    status: Recommendation
    reasons: list[str]
    checks: list[Check]


# --- Output

type Number = int | float


class Patient(BaseModel):
    name: str
    date_of_birth: str
    mrn: str | None


class Request(BaseModel):
    procedure: str
    cpt_codes: list[str]
    requested_date: str | None


class ClinicalSummary(BaseModel):
    finding: str
    nodule_size: str | None
    lung_rads: str | None
    suv_max: Number | None
    fev1_percent: Number | None
    dlco_percent: Number | None
    coagulation_status: str


class RecommendationOutput(BaseModel):
    status: Recommendation
    reason: str


class Review(BaseModel):
    requesting_physician: str | None
    facility: str | None
    diagnoses: list[str]
    nodule_location: str | None
    nodule_characteristics: str | None
    pet_ct_result: str | None
    malignancy_risk: str | None
    procedure_rationale: str | None
    criteria: list[CriterionAssessment]
    discrepancies: list[Discrepancy]
    checks: list[Check]
    documents: list[DocumentProfile]
    unreadable_documents: dict[str, str]


class RunInfo(BaseModel):
    policy: str
    prompt_version: str
    model: str
    input_tokens: int
    output_tokens: int
    latency_ms: int
    generated_at: datetime


class CaseOutput(BaseModel):
    case_id: str
    patient: Patient
    request: Request
    clinical_summary: ClinicalSummary
    recommendation: RecommendationOutput
    review: Review
    run: RunInfo
