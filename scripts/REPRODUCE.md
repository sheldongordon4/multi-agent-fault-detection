# MAFD — Reproduction Guide

Reproduces all empirical results in:

> **"MAFD: A Two-Layer Multi-Agent System for Electrical Grid Fault Detection and Diagnosis"**
> University of Technology, Jamaica

---

## Requirements

```bash
pip install scikit-learn xgboost numpy pandas
```

The paper's Layer 1 results reproduce exactly with scikit-learn 1.9.0 and xgboost 3.4.1. The Isolation Forest and Random Forest results change slightly under other scikit-learn versions, because the random number use in these estimators changes between releases (for example, scikit-learn 1.7.2 gives Isolation Forest F1 0.9528 instead of 0.9459). Step 7 and the LLM part of Step 4 also need the
project environment (`requirements.txt`: LangChain, ChromaDB, sentence-transformers) and the `AZURE_OPENAI_*`
settings described in `.env.example`.

---

## Testbed data

The following files must be present (not included in the repository due to size):

```
data/testbed/013 Bus Fault Analysis Batch (mod).csv
data/testbed/034 Bus Fault Analysis Batch (orig)/dataset_table.csv
```

---

## Recommended execution order (Steps 1–7)

The paper’s reproducibility flow is:

1. `python scripts/reproduce_step1_generate_data.py`
2. `python scripts/reproduce_step2_detection.py`
3. `python scripts/reproduce_step3_classification.py`
4. `python scripts/reproduce_step4_latency.py`
5. `python scripts/reproduce_step5_noise_sensitivity.py`
6. `python scripts/reproduce_step7_faithfulness.py`, run four times (the paper reports four runs; save them as
   `results/faithfulness_evaluation.json` and `results/faithfulness_evaluation_1.json` to `_3.json`)
7. `python scripts/analyze_step7_results.py results/faithfulness_evaluation*.json`

`reproduce_step6_rag_retrieval.py` is **legacy** (TF-IDF proxy, old four-SOP ground truth) and produces nothing
reported in the paper.

If you want the bundled run for only the first four steps, use:

```bash
python scripts/reproduce_steps_1_4.py
```

This runs Steps 1 through 4 in sequence and prints a summary. Total runtime: approximately 2–5 minutes depending on hardware.

The later steps are intentionally separated because they cover additional robustness and RAG evaluation analyses beyond the main pipeline timing and classification sequence.

---

## Individual steps

Paper sections use the Word manuscript numbering; the IEEE Access version numbers them in Roman (5.8 is V-H).

| Script | Paper section | Output |
|--------|--------------|--------|
| `reproduce_step1_generate_data.py` | 4.2 | Training and validation datasets in `data/generated/` |
| `reproduce_step2_detection.py` | 5.1, 5.5 | Table 1, cross-feeder result, escalation rate |
| `reproduce_step3_classification.py` | 5.2, 5.3 | Tables 2 and 3, location regression MAE |
| `reproduce_step4_latency.py` | 5.4, Table 4 | ML pipeline latency (mean, p95, p99) |
| `reproduce_step5_noise_sensitivity.py` | 4.5, 5.7, Table 5 | Noise robustness for the Isolation Forest under Gaussian and packet-loss stress |
| `reproduce_step6_rag_retrieval.py` | none (legacy) | TF-IDF retrieval proxy; superseded by Step 7 |
| `reproduce_step7_faithfulness.py` | 5.8 | One run of the 24 scenarios: TF-IDF retrieval over the 12 SOPs (k=2), Azure OpenAI ticket generation and LLM-judge faithfulness; saves `results/faithfulness_evaluation.json` |
| `analyze_step7_results.py` | 5.8, Table 6 | Hit@2, CP/CR, class-level faithfulness mean and SD, SD between run means, and ticket fault-type accuracy across runs; saves `results/step7_analysis.json` |

Step 1 must be run before Steps 2 and 4. Step 5 also depends on the generated datasets from Step 1. Step 3 reads the testbed CSV directly and can run independently. Step 7 requires the 12-document SOP corpus under `data/sop/` and the Azure OpenAI configuration. The analysis script needs only the saved Step 7 JSON files.

---

## Fixed random seeds

| Component | Seed / parameter |
|-----------|-----------------|
| Normal training data generation | `--seed 42` |
| Validation set generation | `--seed 99` |
| Isolation Forest | `random_state=42`, `contamination=0.01` |
| Random Forest (all tasks) | `random_state=42`, `n_estimators=200` |
| XGBoost (all tasks) | `random_state=42`, `n_estimators=200` |
| Cross-validation | 5-fold stratified (`cv=5`) |

---

## Notes on reproducibility

**Classification results (Tables 2, 3) are fully reproducible** across platforms given the fixed seeds and deterministic sklearn/XGBoost implementations.

**Detection results (Table 1) are fully reproducible** given the fixed seeds for dataset generation and model fitting.

**Latency results (Table 4) are hardware-dependent.** Step 4 times the app's real local fallback (`app.faults.service._build_local_fault_ticket`, including the `kb_retrieve` call) after one warm-up call. On an Apple M3 with 24 GB it gives about 5.6 ms for the ML layer and 9.9 ms for the heuristic ticket. The paper reports an ML pipeline mean of 43.9 ms and p95 of 64.6 ms (n=200), measured on the development machine. Your values will differ; the relative ordering of components is reproducible.

**LLM path latency** is measured by Step 4 when Azure is configured: the paper reports 5,505.0 ms mean and 6,986.1 ms p95 end to end (n=50, sequential and rate-limited). It varies with the endpoint and network.

**Location regression range:** the testbed fault locations span 0.02 to 0.40 km (0.38 km), and the paper reports the relative error against that span: 0.0623 / 0.38 = 16.4%.

**Layer 2 evaluation (Table 6) varies between runs** because generation and judging use an LLM at temperature 0.1. Retrieval is deterministic (TF-IDF over the 12 SOPs; the deployed system uses ChromaDB dense retrieval instead). The four runs in `results/` give a mean faithfulness of 0.9465 (SD between run means 0.0270), Hit@2 of 24/24, and exact fault-type accuracy of 76/96 tickets. The scenario payloads in Step 7 are hand-set representative values, not testbed rows, and they omit the classifier's fault type label.

---

## Output files

Step 1 writes four CSV files to `data/generated/`:

```
normal_train_013.csv    4,000 synthetic normal rows  (13-bus, seed 42)
validation_013.csv      2,353 mixed rows             (13-bus, 15% faults, seed 99)
normal_train_034.csv    4,000 synthetic normal rows  (34-bus, seed 42)
validation_034.csv      2,353 mixed rows             (34-bus, 15% faults, seed 99)
```

Steps 2–4 print results to stdout only.

Step 5 prints the noise-sensitivity table to stdout.

Step 7 writes a full JSON evaluation to `results/faithfulness_evaluation.json` and prints the aggregate faithfulness metrics to stdout.

The analysis script writes `results/step7_analysis.json` and prints the Table 6 values and the misclassified tickets.
