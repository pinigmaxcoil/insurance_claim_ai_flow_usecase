"""Everything decided by code: normalization, deterministic checks and the decision."""

from datetime import date, datetime
from enum import StrEnum

from prior_auth.models import (
    CaseExtraction,
    Check,
    CriterionStatus,
    Decision,
    LabValue,
    Policy,
    Recommendation,
    Severity,
)

_DATE_FORMATS = ("%Y-%m-%d", "%m/%d/%Y", "%B %d, %Y", "%b %d, %Y")


def parse_date(value: str) -> date:
    text = value.strip()
    for date_format in _DATE_FORMATS:
        try:
            return datetime.strptime(text, date_format).date()
        except ValueError:
            continue
    raise ValueError(f"Unrecognized date: {value!r}")


def format_person_name(value: str) -> str:
    """'JOHNSON, MARGARET A.' -> 'Margaret A. Johnson'."""
    text = " ".join(value.split())
    if "," in text:
        last, first = (part.strip() for part in text.split(",", 1))
        text = f"{first} {last}"
    return " ".join(
        "-".join(part[:1].upper() + part[1:].lower() for part in word.split("-"))
        for word in text.split()
    )


class CoagulationStatus(StrEnum):
    NORMAL = "Normal"
    ABNORMAL = "Abnormal"
    NOT_DOCUMENTED = "Not documented"


def coagulation_status(tests: list[LabValue]) -> CoagulationStatus:
    measured = [t for t in tests if t.reference_low is not None and t.reference_high is not None]
    if not measured:
        return CoagulationStatus.NOT_DOCUMENTED
    in_range = all(t.reference_low <= t.value <= t.reference_high for t in measured)
    return CoagulationStatus.NORMAL if in_range else CoagulationStatus.ABNORMAL


class CaseChecker:
    """Checks that code can do reliably on its own, without asking the model."""

    def __init__(self, policy: Policy) -> None:
        self._policy = policy

    def run(self, extraction: CaseExtraction, unreadable: dict[str, str]) -> list[Check]:
        return [
            self._documents_readable(unreadable),
            self._required_documents_present(extraction),
            self._same_patient_everywhere(extraction),
            self._every_criterion_assessed(extraction),
            self._coagulation_normal(extraction),
        ]

    @staticmethod
    def _documents_readable(unreadable: dict[str, str]) -> Check:
        detail = "; ".join(f"{name} {why}" for name, why in unreadable.items())
        return Check(
            name="documents_readable",
            passed=not unreadable,
            detail=detail or "All documents were read.",
        )

    def _required_documents_present(self, extraction: CaseExtraction) -> Check:
        received = {profile.document_type for profile in extraction.documents}
        missing = [doc for doc in self._policy.required_documents if doc not in received]
        return Check(
            name="required_documents_present",
            passed=not missing,
            detail=f"Missing: {', '.join(missing)}" if missing else "All required documents.",
        )

    @staticmethod
    def _same_patient_everywhere(extraction: CaseExtraction) -> Check:
        patient = extraction.patient
        identifiers = [(patient.name, patient.date_of_birth, patient.mrn)] + [
            (doc.patient_name, doc.date_of_birth, doc.mrn) for doc in extraction.documents
        ]

        names, birth_dates, mrns = set(), set(), set()
        try:
            for name, date_of_birth, mrn in identifiers:
                if name:
                    names.add(format_person_name(name).lower())
                if date_of_birth:
                    birth_dates.add(parse_date(date_of_birth))
                if mrn:
                    mrns.add(mrn.strip())
        except ValueError as error:
            return Check(name="same_patient_everywhere", passed=False, detail=str(error))

        conflicts = [
            label
            for label, values in (("name", names), ("date of birth", birth_dates), ("MRN", mrns))
            if len(values) > 1
        ]
        return Check(
            name="same_patient_everywhere",
            passed=not conflicts,
            detail=f"Conflicting {', '.join(conflicts)}" if conflicts else "Identifiers match.",
        )

    def _every_criterion_assessed(self, extraction: CaseExtraction) -> Check:
        assessed = {assessment.criterion_id for assessment in extraction.criteria}
        missing = sorted(self._policy.criterion_ids - assessed)
        return Check(
            name="every_criterion_assessed",
            passed=not missing,
            detail=f"Not assessed: {', '.join(missing)}" if missing else "All criteria assessed.",
        )

    @staticmethod
    def _coagulation_normal(extraction: CaseExtraction) -> Check:
        status = coagulation_status(extraction.clinical.coagulation_tests)
        return Check(
            name="coagulation_normal",
            passed=status == CoagulationStatus.NORMAL,
            detail=f"Coagulation: {status}",
        )


def decide(extraction: CaseExtraction, checks: list[Check]) -> Decision:
    """Approve only when every check passed, every criterion is met and nothing material
    is wrong. Anything else goes to a human; this step never denies a request."""
    reasons = [f"{check.name}: {check.detail}" for check in checks if not check.passed]
    reasons += [
        f"Criterion {assessment.criterion_id} is {assessment.status}: {assessment.rationale}"
        for assessment in extraction.criteria
        if assessment.status != CriterionStatus.MET
    ]
    reasons += [
        f"Material discrepancy: {discrepancy.description}"
        for discrepancy in extraction.discrepancies
        if discrepancy.severity == Severity.MATERIAL
    ]

    status = Recommendation.MANUAL_REVIEW if reasons else Recommendation.APPROVE
    return Decision(status=status, reasons=reasons, checks=checks)
