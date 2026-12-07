# Prior Authorization Review

Reads the documents of a medical prior-authorization case, checks them against a coverage
policy, and returns a reasoned recommendation: **APPROVE** or **MANUAL_REVIEW**.


## Before you start: an API key

The project calls Google Gemini, so **it can't run without an API key**. I can't share
mine, but getting your own is free and takes a couple of minutes:

1. Go to [Google AI Studio](https://aistudio.google.com/apikey) and sign in.
2. Click **Create API key** and copy it.
3. Create a file named `.env` in the project root with one line:

```
GEMINI_API_KEY=your-key
```

The free tier allows 20 model calls a day. A case review is one call, and the full
evaluation is six.

The default model is `gemini-3.8-flash`. The daily limit is per model, so when it runs
out you can switch to another one by adding a second line to `.env`:

```
GEMINI_MODEL=gemini-3.6-flash
```

You don't need a key for the unit tests (`pytest`); they use a fake model.

## Setup

Requires Python 3.12. From the project root:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e .
```

The case documents are in `materials/`:

```
materials/
  task_ai_approval.docx   the assignment brief
  real/                   the five PDFs of the assignment case
  synthetic/              the same case with one problem each, used by the evaluation for this step ONLY!
```

## Running it in the browser (Streamlit)

This is the easiest way to see everything and check the outputs:

```bash
streamlit run app/poc_application.py
```

It opens at http://localhost:8501. The sidebar has two pages:

- **Review a case.** Pick a folder (the real case or one of the synthetic ones) or upload
  your own PDFs, and press **Run review**. You see each step while it runs (1–3 minutes),
  then the decision and its reason, the extracted fields, every criterion with quotes
  from the documents, the discrepancies, the checks, and the full JSON to download.
- **Evaluation.** Choose how many times to repeat the real case and press
  **Run evaluation** (about 7 minutes for the default). The report appears on the page.

## Running it in the terminal

Review one case:

```bash
python run_locally/run_case.py --case-dir materials/real
```

Run the evaluation:

```bash
python run_locally/run_eval.py --repeats 3
```

The output I got for the assignment case is in
[solution/PA-2025-847291.json](solution/PA-2025-847291.json), and my evaluation report is
in [solution/eval_report.md](solution/eval_report.md).

## How the recommendation is made

The model reads; code decides.

```
PDFs -->  read text ─->LLM extraction ─-> deterministic checks ─-> decision ─-> JSON
```

1. **Read.** Every PDF is turned into text with page markers. A file that can't be read
   (broken, or a scan with no text layer) is recorded, not skipped silently.
2. **Extract.** One Gemini call gets all documents together, so it can compare them. It
   returns a fixed schema (Pydantic):
   - patient, request and clinical values, copied as written
   - an assessment of each policy criterion (`met`, `not_met`, `insufficient_information`),
     each with citations: file, page and a short quote
   - discrepancies between documents, graded `material` or `minor`
3. **Check.** Code runs what code can do reliably:
   - all documents readable
   - all required document types present
   - same patient everywhere (name, date of birth, MRN, after normalizing formats)
   - every criterion assessed
   - coagulation values within their reference ranges
4. **Decide.** APPROVE only if every check passed, every criterion is `met`, and there is
   no `material` discrepancy. Otherwise, MANUAL_REVIEW, and the reason lists exactly what
   failed.

A discrepancy is **material** when it puts the clinical need in doubt. Clerical issues,
or a coding question such as an add-on CPT code, are **minor**: they are shown to the
reviewer but don't block approval.

The policy is data, not code: [policies/robotic_lung_biopsy.yaml](policies/robotic_lung_biopsy.yaml)
holds the required documents and the four criteria. A new procedure means a new YAML file.

## Why these choices

- **The LLM never decides.** It extracts and cites; the decision is a few lines of
  Python that can be tested and explained. The model's text is used as the reason only
  when code approved, so the explanation can't contradict the decision.
- **Citations for every criterion,** so a reviewer can check each claim in seconds.
- **No REJECT.** A wrong denial hurts a patient; a wrong manual review costs a few
  minutes of a reviewer's time.
- **Gemini free tier** (`gemini-3.8-flash`): strong enough for structured extraction
  from five short documents, at no cost. The client is behind a small interface
  (`LLMClient`), so another provider is one new class.
- **No patient data in logs.** The run log records steps, statuses, counts and timing,
  never document text. A test checks this.

## Why no RAG or LangChain

- **No RAG.** The whole case is five short documents (about 6,700 tokens), so it fits in
  one model call. The review depends on comparing documents with each other; retrieving
  only some passages could hide exactly those discrepancies. RAG becomes useful with a
  library of many policies, very long medical histories, or a search over past cases.
- **No LangChain or LangGraph.** The flow is linear: read, one model call, code checks,
  decision. A framework would add a heavy dependency and a layer over the Gemini SDK
  without adding a capability. LangGraph fits agents that loop and choose their next step;
  here code decides, on purpose.

## Tests

```bash
pytest
```

18 tests, all offline: a fake LLM client and a synthetic patient, so no API key or real
case data is needed. GitHub Actions runs lint (`ruff`) and the tests on every push and
pull request to `dev` and `main`.

## Evaluation

The evaluation answers two questions with the real model:

1. **Is the result stable?** It reviews the real case several times and compares every
   required field with the expected output in the brief.
2. **Do problems go to a person?** It rebuilds `materials/synthetic/` from the real case,
   each folder with one problem, and checks that every one ends in MANUAL_REVIEW:

| Case | What was changed |
|---|---|
| `dob_mismatch` | The lab report shows a different date of birth |
| `abnormal_inr` | The lab report shows INR 1.9 (normal range 0.9–1.1) |
| `missing_ct_report` | The CT report was left out |

The changes are made inside the PDF text, so the documents look exactly like the real
ones apart from that one detail. The scenarios are defined in
[evaluation.py](src/prior_auth/evaluation.py).

## Known limitations

- **Run-to-run variation.** In three evaluation runs every required field and the
  decision came out the same, but the wording of the minor discrepancies can change.
- **Privacy.** Google may use data sent to the free tier to improve its
  products, so it is suitable only for test data like this case, not for real patients.
- **Text PDFs only.** Scanned documents are flagged as unreadable; there is no OCR.
- **One policy, one procedure.** Only robotic lung biopsy is defined.
- **Free tier.** Gemini sometimes returns 503 or times out under load. The SDK retries,
  but a run can still fail and needs to be started again.
- **Whole case in one call.** Fine for five documents; very large cases would need
  chunking.

## Going to production

- **Run history table.** Store every run (decision, failed checks, model, prompt version,
  tokens, a fingerprint of the input files) in a database, for audit and to measure
  quality over time. The POC keeps only per-run log files.
- **Larger evaluation set.** Many labeled cases, run on every prompt or model change, with
  a consistency check that runs each case several times.
- **OCR** for scanned documents.
- **Paid model tier** with a data-processing agreement, since the documents contain
  health information.
