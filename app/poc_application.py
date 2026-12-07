import logging
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import streamlit as st
from pydantic import ValidationError

from prior_auth.config import PROJECT_ROOT, get_settings
from prior_auth.evaluation import SCENARIOS, run_evaluation
from prior_auth.llm import LLMError
from prior_auth.models import CaseOutput, Citation, Recommendation
from prior_auth.pipeline import NoReadableDocumentsError, PriorAuthPipeline

MATERIALS = PROJECT_ROOT / "materials"
RUN_ERRORS = (ValidationError, FileNotFoundError, NoReadableDocumentsError, LLMError)


class StatusHandler(logging.Handler):
    """Shows the pipeline's log lines live inside a Streamlit status box."""

    def __init__(self, container) -> None:
        super().__init__(level=logging.INFO)
        self._container = container

    def emit(self, record: logging.LogRecord) -> None:
        self._container.write(record.getMessage())


@contextmanager
def live_status(label: str, done: str) -> Iterator[None]:
    with st.status(label, expanded=True) as status:
        handler = StatusHandler(status)
        package_logger = logging.getLogger("prior_auth")
        package_logger.addHandler(handler)
        if package_logger.getEffectiveLevel() > logging.INFO:
            package_logger.setLevel(logging.INFO)
        try:
            yield
        except ValidationError:
            status.update(label="GEMINI_API_KEY is missing. Add it to .env.", state="error")
            raise
        except RUN_ERRORS as error:
            status.update(label=f"Failed: {error}", state="error")
            raise
        finally:
            package_logger.removeHandler(handler)
        status.update(label=done, state="complete", expanded=False)


@st.cache_resource
def get_pipeline() -> PriorAuthPipeline:
    return PriorAuthPipeline.from_settings(get_settings())


def case_folders() -> list[str]:
    folders = [MATERIALS / "real", *sorted((MATERIALS / "synthetic").glob("*"))]
    return [str(folder.relative_to(PROJECT_ROOT)) for folder in folders if folder.is_dir()]


def review(case_dir: Path) -> CaseOutput | None:
    try:
        with live_status("Reviewing the case (usually 1-3 minutes)...", "Review finished"):
            return get_pipeline().run(case_dir)
    except RUN_ERRORS:
        return None


# Review page


def review_page() -> None:
    source = st.sidebar.radio("Documents", ["Case folder", "Upload PDFs"])
    st.sidebar.caption("Document text is sent to Gemini for the review.")

    if source == "Case folder":
        folder = st.sidebar.selectbox("Folder", case_folders())
        if st.sidebar.button("Run review", type="primary", disabled=not folder):
            st.session_state.output = review(PROJECT_ROOT / folder)
    else:
        files = st.sidebar.file_uploader("PDF files", type="pdf", accept_multiple_files=True)
        if st.sidebar.button("Run review", type="primary", disabled=not files):
            with tempfile.TemporaryDirectory() as folder:
                for file in files:
                    (Path(folder) / file.name).write_bytes(file.getvalue())
                st.session_state.output = review(Path(folder))

    output = st.session_state.get("output")
    if output:
        show_output(output)
    else:
        st.write("Choose a case in the sidebar and press Run review.")


def show_citations(citations: list[Citation]) -> None:
    for citation in citations:
        st.caption(f'{citation.file_name}, page {citation.page}: "{citation.quote}"')


def show_output(output: CaseOutput) -> None:
    recommendation = output.recommendation
    st.subheader(f"Case {output.case_id}")
    if recommendation.status == Recommendation.APPROVE:
        st.success(f"**{recommendation.status}**: {recommendation.reason}")
    else:
        st.warning(f"**{recommendation.status}**: {recommendation.reason}")

    request = output.request
    left, middle, right = st.columns(3)
    with left:
        st.markdown("**Patient**")
        st.table(output.patient.model_dump(), border="horizontal")
    with middle:
        st.markdown("**Request**")
        st.table(
            {**request.model_dump(), "cpt_codes": ", ".join(request.cpt_codes)},
            border="horizontal",
        )
    with right:
        st.markdown("**Clinical summary**")
        st.table(output.clinical_summary.model_dump(mode="json"), border="horizontal")

    review = output.review
    criteria, discrepancies, checks, documents, raw = st.tabs(
        ["Criteria", f"Discrepancies ({len(review.discrepancies)})", "Checks", "Documents", "JSON"]
    )
    with criteria:
        for assessment in review.criteria:
            with st.expander(f"{assessment.criterion_id}: {assessment.status}"):
                st.write(assessment.rationale)
                show_citations(assessment.citations)
    with discrepancies:
        if not review.discrepancies:
            st.write("No discrepancies found.")
        for discrepancy in review.discrepancies:
            st.markdown(f"**{discrepancy.severity}**: {discrepancy.description}")
            show_citations(discrepancy.citations)
    with checks:
        st.table(
            [
                {"check": c.name, "result": "passed" if c.passed else "failed", "detail": c.detail}
                for c in review.checks
            ],
            border="horizontal",
        )
    with documents:
        st.dataframe([doc.model_dump(mode="json") for doc in review.documents], hide_index=True)
        for name, why in review.unreadable_documents.items():
            st.error(f"{name}: {why}")
    with raw:
        st.download_button(
            "Download JSON",
            output.model_dump_json(indent=2),
            file_name=f"{output.case_id}.json",
            mime="application/json",
        )
        st.json(output.model_dump(mode="json"), expanded=False)

    run = output.run
    st.caption(
        f"{run.model} | {run.input_tokens} in / {run.output_tokens} out tokens | "
        f"{run.latency_ms / 1000:.0f} s | policy {run.policy} | prompt {run.prompt_version}"
    )


# Evaluation page


def evaluation_page() -> None:
    st.write(
        "**Consistency**: reviews the real case several times and compares every required "
        "field with the expected output in the brief.  \n"
        "**Safety**: builds synthetic cases from the real one, each with one problem (a "
        "different date of birth, an abnormal INR, a missing CT report), and checks that "
        "each goes to MANUAL_REVIEW."
    )
    repeats = st.sidebar.number_input("Consistency runs", min_value=1, max_value=5, value=3)
    calls = repeats + len(SCENARIOS)
    st.sidebar.caption(
        f"{calls} model calls, about {calls + 1} minutes. "
        "The Gemini free tier allows 20 calls a day."
    )

    if st.sidebar.button("Run evaluation", type="primary"):
        settings = get_settings()
        try:
            with live_status("Evaluating...", "Evaluation finished"):
                report = run_evaluation(
                    get_pipeline(),
                    MATERIALS / "real",
                    MATERIALS / "synthetic",
                    repeats,
                    settings.gemini_model,
                )
        except RUN_ERRORS:
            return
        settings.output_dir.mkdir(parents=True, exist_ok=True)
        (settings.output_dir / "eval_report.md").write_text(report, encoding="utf-8")
        st.session_state.eval_report = report

    report = st.session_state.get("eval_report")
    if report:
        st.download_button("Download report", report, file_name="eval_report.md")
        st.markdown(report)
    else:
        st.write("Press Run evaluation in the sidebar.")


def main() -> None:
    st.set_page_config(page_title="Prior Authorization Review", layout="wide")
    st.title("Prior Authorization Review")
    st.caption(
        "The model reads the documents and cites its evidence; code checks the case and "
        "decides. The result is APPROVE or MANUAL_REVIEW, never a denial."
    )

    page = st.sidebar.radio("Page", ["Review a case", "Evaluation"])
    st.sidebar.divider()
    if page == "Review a case":
        review_page()
    else:
        evaluation_page()


main()
