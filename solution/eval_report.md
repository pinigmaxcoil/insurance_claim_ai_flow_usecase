# Evaluation report (gemini-3.8-flash)

## 1. Consistency on the sample case

The case was reviewed 3 times and compared with the expected output in the brief. Each cell shows match, or the value that differs.

| Field | Expected | Run 1 | Run 2 | Run 3 |
|---|---|---|---|---|
| case_id | `PA-2025-847291` | match | match | match |
| patient.name | `Margaret A. Johnson` | match | match | match |
| patient.date_of_birth | `1952-03-15` | match | match | match |
| patient.mrn | `847291` | match | match | match |
| request.procedure | `Robotic-Assisted Transbronchial Lung Biopsy` | match | match | match |
| request.cpt_codes | `['31629', '31632', '77012']` | match | match | match |
| request.requested_date | `2025-12-10` | match | match | match |
| clinical_summary.finding | `Suspicious right upper lobe pulmonary nodule` | match | match | match |
| clinical_summary.nodule_size | `18 x 15 mm` | match | match | match |
| clinical_summary.lung_rads | `4B` | match | match | match |
| clinical_summary.suv_max | `4.2` | match | match | match |
| clinical_summary.fev1_percent | `62` | match | match | match |
| clinical_summary.dlco_percent | `58` | match | match | match |
| clinical_summary.coagulation_status | `Normal` | match | match | match |
| recommendation.status | `APPROVE` | match | match | match |
| minor discrepancies found | - | 3 | 3 | 3 |

## 2. Cases that must go to manual review

Synthetic cases: the real case with one problem each.

| Case | Change | Expected | Result | Why |
|---|---|---|---|---|
| dob_mismatch | Different date of birth on the lab report | MANUAL_REVIEW | MANUAL_REVIEW (pass) | same_patient_everywhere |
| abnormal_inr | Abnormal INR on the lab report (1.9, range 0.9-1.1) | MANUAL_REVIEW | MANUAL_REVIEW (pass) | coagulation_normal |
| missing_ct_report | CT report missing | MANUAL_REVIEW | MANUAL_REVIEW (pass) | required_documents_present, same_patient_everywhere |
