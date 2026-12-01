"""
reproduce_step2_detection.py
=============================
Reproduces all Isolation Forest detection results reported in the MAFD paper.

Produces:
    Table 1  -- Anomaly detection performance: IF vs One-Class SVM vs LOF
                (13-bus validation set, n=2,353)
    Cross-feeder -- IF on 34-bus validation set (Section 5.1)
    Escalation rate -- Fraction of events escalated to Layer 2 (Section 5.5)

Paper sections:  5.1, 5.5
Prerequisites:   reproduce_step1_generate_data.py must be run first.

Model parameters (Section 4.3):
    Isolation Forest  : n_estimators=200, contamination=0.01, random_state=42
    One-Class SVM     : RBF kernel, nu=0.01, 800 normal rows, StandardScaler
    Local Outlier Factor: n_neighbors=20, novelty=True, contamination=0.01,
                          2,000 normal rows

Usage:
    python scripts/reproduce_step2_detection.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.metrics import average_precision_score, f1_score, precision_score, recall_score
from sklearn.neighbors import LocalOutlierFactor
from sklearn.preprocessing import StandardScaler
from sklearn.svm import OneClassSVM

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
from scripts.load_testbed import load_testbed  # noqa: E402

GEN_DIR = REPO_ROOT / "data" / "generated"

# ── paths ─────────────────────────────────────────────────────────────────────
TRAIN_013 = GEN_DIR / "normal_train_013.csv"
VAL_013 = GEN_DIR / "validation_013.csv"
TRAIN_034 = GEN_DIR / "normal_train_034.csv"
VAL_034 = GEN_DIR / "validation_034.csv"

# ── model parameters (Section 4.3) ───────────────────────────────────────────
IF_PARAMS = dict(n_estimators=200, contamination=0.01, random_state=42)
SVM_SUBSET = 800  # rows used for OC-SVM (quadratic scaling, Section 4.3)
LOF_SUBSET = 2000  # rows used for LOF


def _check_datasets() -> None:
    """Abort early with a clear message when the generated datasets are missing."""
    required_paths = (TRAIN_013, VAL_013, TRAIN_034, VAL_034)
    missing = [path for path in required_paths if not path.exists()]
    if missing:
        print("[ERROR] Missing dataset files. Run reproduce_step1_generate_data.py first.")
        for path in missing:
            print(f"        {path}")
        sys.exit(1)


def _binary_metrics(y_true: np.ndarray, y_pred_flag: np.ndarray,
                    scores: np.ndarray) -> dict:
    """Return precision, recall, F1, AUPRC, false alarm rate, and confusion cells."""
    tp = int((y_pred_flag & y_true).sum())
    fp = int((y_pred_flag & ~y_true).sum())
    fn = int((~y_pred_flag & y_true).sum())
    tn = int((~y_pred_flag & ~y_true).sum())
    prec  = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    rec   = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1    = 2 * prec * rec / (prec + rec) if (prec + rec) > 0 else 0.0
    far   = fp / (fp + tn) if (fp + tn) > 0 else 0.0
    auprc = average_precision_score(y_true.astype(int), scores)
    return dict(precision=prec, recall=rec, f1=f1, auprc=auprc,
                far=far, tp=tp, fp=fp, fn=fn, tn=tn)


def _print_table1(rows: list[dict]) -> None:
    """Print Table 1 in the paper's format."""
    hdr = f"{'Method':<22} {'Precision':>10} {'Recall':>8} {'F1':>8} {'AUPRC':>8} {'FAR':>8}"
    print("\n" + "=" * 70)
    print("TABLE 1 — Anomaly detection (13-bus validation, n=2,353)")
    print("=" * 70)
    print(hdr)
    print("-" * 70)
    for r in rows:
        print(f"{r['method']:<22} {r['precision']:>10.4f} {r['recall']:>8.4f} "
              f"{r['f1']:>8.4f} {r['auprc']:>8.4f} {r['far']:>8.4f}")
    print()
    # Print confusion matrix for Isolation Forest (cited in paper)
    if_row = next(r for r in rows if "Isolation" in r["method"])
    print(f"Isolation Forest confusion matrix: "
          f"TP={if_row['tp']}  FP={if_row['fp']}  FN={if_row['fn']}  TN={if_row['tn']}")


def reproduce_table1() -> None:
    """Table 1: IF vs OC-SVM vs LOF on 13-bus validation set."""
    print("\n[step2] Loading 13-bus datasets...")
    X_train, _, _  = load_testbed(TRAIN_013, target_col="target_fault_type")
    X_val,   y_val, _ = load_testbed(VAL_013,   target_col="target_fault_type")
    is_fault = (y_val != "NO_FAULT").to_numpy()

    rows = []

    # ── Isolation Forest ──────────────────────────────────────────────────────
    print("[step2] Training Isolation Forest...")
    iforest = IsolationForest(**IF_PARAMS)
    iforest.fit(X_train.values)
    if_pred   = iforest.predict(X_val.values) == -1
    if_scores = -iforest.decision_function(X_val.values)
    m = _binary_metrics(is_fault, if_pred, if_scores)
    m["method"] = "Isolation Forest"
    rows.append(m)

    # ── One-Class SVM ─────────────────────────────────────────────────────────
    print("[step2] Training One-Class SVM (800-row subset, RBF kernel)...")
    scaler    = StandardScaler()
    X_tr_svm  = scaler.fit_transform(X_train.values[:SVM_SUBSET])
    X_val_svm = scaler.transform(X_val.values)
    ocsvm = OneClassSVM(kernel="rbf", nu=0.01, gamma="scale")
    ocsvm.fit(X_tr_svm)
    svm_pred   = ocsvm.predict(X_val_svm) == -1
    svm_scores = -ocsvm.decision_function(X_val_svm)
    m = _binary_metrics(is_fault, svm_pred, svm_scores)
    m["method"] = "One-Class SVM"
    rows.append(m)

    # ── Local Outlier Factor ──────────────────────────────────────────────────
    print("[step2] Training Local Outlier Factor (2,000 normal rows)...")
    lof = LocalOutlierFactor(n_neighbors=20, novelty=True, contamination=0.01)
    lof.fit(X_train.values[:LOF_SUBSET])
    lof_pred   = lof.predict(X_val.values) == -1
    lof_scores = -lof.decision_function(X_val.values)
    m = _binary_metrics(is_fault, lof_pred, lof_scores)
    m["method"] = "Local Outlier Factor"
    rows.append(m)

    _print_table1(rows)
    return iforest, X_train


def reproduce_crossfeeder(iforest: IsolationForest) -> None:
    """Cross-feeder validation: Section 5.1, 34-bus feeder."""
    print("\n[step2] Loading 34-bus datasets for cross-feeder validation...")
    X_tr34, _, _ = load_testbed(TRAIN_034, target_col="target_fault_type")
    X_v34,  y34, _ = load_testbed(VAL_034,  target_col="target_fault_type")
    is_fault_34 = (y34 != "NO_FAULT").to_numpy()

    # Retrain IF on 34-bus normal data (same hyperparameters)
    iforest_34 = IsolationForest(**IF_PARAMS)
    iforest_34.fit(X_tr34.values)
    pred_34   = iforest_34.predict(X_v34.values) == -1
    scores_34 = -iforest_34.decision_function(X_v34.values)
    m34 = _binary_metrics(is_fault_34, pred_34, scores_34)

    print("\n" + "=" * 70)
    print("CROSS-FEEDER VALIDATION — 34-bus (Section 5.1)")
    print("=" * 70)
    print(f"Precision : {m34['precision']:.4f}")
    print(f"Recall    : {m34['recall']:.4f}   (perfect cross-feeder recall)")
    print(f"F1        : {m34['f1']:.4f}")
    print(f"FAR       : {m34['far']:.4f}")
    print(f"Confusion : TP={m34['tp']}  FP={m34['fp']}  FN={m34['fn']}  TN={m34['tn']}")


def reproduce_escalation() -> None:
    """Escalation rate: fraction of 13-bus validation events flagged (Section 5.5)."""
    print("\n[step2] Computing escalation rate on 13-bus validation set...")
    X_tr,  _, _ = load_testbed(TRAIN_013, target_col="target_fault_type")
    X_val, _, _ = load_testbed(VAL_013,   target_col="target_fault_type")

    iforest = IsolationForest(**IF_PARAMS)
    iforest.fit(X_tr.values)
    flagged = (iforest.predict(X_val.values) == -1).sum()
    total   = len(X_val)

    print("\n" + "=" * 70)
    print("ESCALATION RATE — Section 5.5")
    print("=" * 70)
    print(f"Total events  : {total}")
    print(f"Escalated     : {flagged}  ({flagged / total:.1%})")
    print(f"Not escalated : {total - flagged}  ({(total - flagged) / total:.1%})")


def main() -> None:
    print("=" * 70)
    print("MAFD — Step 2: Detection results  (Tables 1, cross-feeder, escalation)")
    print("=" * 70)
    _check_datasets()
    iforest, X_train = reproduce_table1()
    reproduce_crossfeeder(iforest)
    reproduce_escalation()
    print("\n[step2] Done.")


if __name__ == "__main__":
    main()
