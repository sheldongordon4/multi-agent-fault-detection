"""
reproduce_step3_classification.py
===================================
Reproduces all supervised classification results reported in the MAFD paper.

Produces:
    Table 2  -- Fault type classification: Random Forest vs XGBoost
                (8-class, 5-fold stratified cross-validation, 13-bus, n=1,836)
    Table 3  -- Fault category classification: Random Forest vs XGBoost
                (3-class, 5-fold stratified cross-validation, 13-bus, n=1,836)
    Section 5.3 -- Fault location regression: RF MAE and XGBoost MAE

Paper sections:  5.2, 5.3
Prerequisites:   reproduce_step1_generate_data.py must be run first
                 (classification uses the labeled testbed directly,
                  not the generated datasets, but step 1 is required
                  for the detection experiments in step 2).

Model parameters (Section 4.3):
    Random Forest : n_estimators=200, random_state=42
    XGBoost       : n_estimators=200, random_state=42, eval_metric='mlogloss'
    Cross-validation: 5-fold stratified

Usage:
    python scripts/reproduce_step3_classification.py
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor
from sklearn.metrics import (
    accuracy_score,
    classification_report,
    f1_score,
    mean_absolute_error,
    precision_score,
    recall_score,
)
from sklearn.model_selection import cross_val_predict, cross_val_score
from sklearn.preprocessing import LabelEncoder
from xgboost import XGBClassifier, XGBRegressor

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
from scripts.load_testbed import feature_columns  # noqa: E402

BUS13_CSV = REPO_ROOT / "data" / "testbed" / "013 Bus Fault Analysis Batch (mod).csv"

# ── model parameters (Section 4.3) ───────────────────────────────────────────
RF_PARAMS = dict(n_estimators=200, random_state=42)
XGB_PARAMS = dict(
    n_estimators=200,
    random_state=42,
    eval_metric="mlogloss",
    use_label_encoder=False,
    verbosity=0,
)
CV_FOLDS = 5


@dataclass(frozen=True)
class LoadedFaultData:
    features: pd.DataFrame
    fault_type: pd.Series
    fault_category: pd.Series
    location_km: pd.Series


def _load_13bus() -> LoadedFaultData:
    """Load the 13-bus labeled fault data with non-finite rows removed."""
    df = pd.read_csv(BUS13_CSV)
    feature_names = feature_columns(df)
    features = df[feature_names].apply(pd.to_numeric, errors="coerce")

    finite = np.isfinite(features.to_numpy()).all(axis=1)
    features = features[finite].reset_index(drop=True)
    df = df[finite].reset_index(drop=True)

    fault_type = df["target_fault_type"].astype(str)
    fault_category = df["target_fault_category"].astype(str)
    location_km = pd.to_numeric(df["target_location_km"], errors="coerce").fillna(0.0)

    print(f"[step3] 13-bus dataset: {len(features)} rows, {features.shape[1]} features")
    print(f"        Fault type classes : {sorted(fault_type.unique())}")
    print(f"        Category classes   : {sorted(fault_category.unique())}")
    print(f"        Location range     : {location_km.min():.2f} – {location_km.max():.2f} km")
    return LoadedFaultData(features, fault_type, fault_category, location_km)


def _table2_row(cls: str, y_true: pd.Series, rf_pred: np.ndarray,
                xgb_pred: np.ndarray, support: int) -> dict:
    rf_p  = precision_score(y_true, rf_pred,  labels=[cls], average="macro", zero_division=0)
    rf_r  = recall_score   (y_true, rf_pred,  labels=[cls], average="macro", zero_division=0)
    rf_f1 = f1_score       (y_true, rf_pred,  labels=[cls], average="macro", zero_division=0)
    xp    = precision_score(y_true, xgb_pred, labels=[cls], average="macro", zero_division=0)
    xr    = recall_score   (y_true, xgb_pred, labels=[cls], average="macro", zero_division=0)
    xf1   = f1_score       (y_true, xgb_pred, labels=[cls], average="macro", zero_division=0)
    return dict(cls=cls, rf_p=rf_p, rf_r=rf_r, rf_f1=rf_f1,
                xgb_p=xp, xgb_r=xr, xgb_f1=xf1, support=support)


def _print_table2(rows: list[dict], rf_wacc: float, xgb_wacc: float,
                  rf_wf1: float, xgb_wf1: float) -> None:
    print("\n" + "=" * 90)
    print("TABLE 2 — Fault type classification, RF vs XGBoost, 5-fold CV (n=1,836, 13-bus)")
    print("          Bold (marked *) = stronger F1 per class")
    print("=" * 90)
    hdr = (f"{'Fault Type':<12} | {'RF-P':>6} {'RF-R':>6} {'RF-F1':>6} | "
           f"{'XGB-P':>6} {'XGB-R':>6} {'XGB-F1':>6} | {'Support':>7}")
    print(hdr)
    print("-" * 90)
    for r in rows:
        rf_mark  = "*" if r["rf_f1"]  >= r["xgb_f1"] else " "
        xgb_mark = "*" if r["xgb_f1"] >  r["rf_f1"]  else " "
        print(f"{r['cls']:<12} | {r['rf_p']:>6.4f} {r['rf_r']:>6.4f} {r['rf_f1']:>5.4f}{rf_mark} | "
              f"{r['xgb_p']:>6.4f} {r['xgb_r']:>6.4f} {r['xgb_f1']:>5.4f}{xgb_mark} | "
              f"{r['support']:>7}")
    print("-" * 90)
    print(f"{'Weighted avg':<12} | {'':>6} {'':>6} {rf_wf1:>6.4f}  | "
          f"{'':>6} {'':>6} {xgb_wf1:>6.4f}  | {'1,836':>7}")
    print(f"\nOverall accuracy: RF {rf_wacc:.4f}  XGBoost {xgb_wacc:.4f}")


def _print_table3(y_cat: pd.Series, rf_cat_pred: np.ndarray,
                  xgb_cat_pred: np.ndarray) -> None:
    cats = sorted(y_cat.unique())
    support = {c: int((y_cat == c).sum()) for c in cats}
    print("\n" + "=" * 60)
    print("TABLE 3 — Fault category classification, RF vs XGBoost, 5-fold CV (n=1,836)")
    print("=" * 60)
    print(f"{'Category':<16} | {'RF F1':>7} | {'XGB F1':>7} | {'Support':>7}")
    print("-" * 60)
    for c in cats:
        rf_f1  = f1_score(y_cat, rf_cat_pred,  labels=[c], average="macro", zero_division=0)
        xgb_f1 = f1_score(y_cat, xgb_cat_pred, labels=[c], average="macro", zero_division=0)
        print(f"{c:<16} | {rf_f1:>7.4f} | {xgb_f1:>7.4f} | {support[c]:>7}")
    rf_wacc  = accuracy_score(y_cat, rf_cat_pred)
    xgb_wacc = accuracy_score(y_cat, xgb_cat_pred)
    rf_wf1   = f1_score(y_cat, rf_cat_pred,  average="weighted")
    xgb_wf1  = f1_score(y_cat, xgb_cat_pred, average="weighted")
    print("-" * 60)
    print(f"{'Weighted avg':<16} | {rf_wf1:>7.4f} | {xgb_wf1:>7.4f} | {'1,836':>7}")
    print(f"\nOverall accuracy: RF {rf_wacc:.4f}  XGBoost {xgb_wacc:.4f}")


def reproduce_tables_2_and_3() -> None:
    """Tables 2 and 3: RF vs XGBoost on fault type and category."""
    data = _load_13bus()
    X, y_type, y_cat, y_loc = data.features, data.fault_type, data.fault_category, data.location_km

    le_type = LabelEncoder()
    le_cat  = LabelEncoder()
    y_type_enc = le_type.fit_transform(y_type)
    y_cat_enc  = le_cat.fit_transform(y_cat)

    # ── Random Forest ─────────────────────────────────────────────────────────
    print("\n[step3] Running Random Forest 5-fold CV (fault type)...")
    rf_type = RandomForestClassifier(**RF_PARAMS)
    rf_type_pred = cross_val_predict(rf_type, X.values, y_type, cv=CV_FOLDS)

    print("[step3] Running Random Forest 5-fold CV (fault category)...")
    rf_cat = RandomForestClassifier(**RF_PARAMS)
    rf_cat_pred = cross_val_predict(rf_cat, X.values, y_cat, cv=CV_FOLDS)

    # ── XGBoost ───────────────────────────────────────────────────────────────
    print("[step3] Running XGBoost 5-fold CV (fault type)...")
    xgb_type = XGBClassifier(**XGB_PARAMS)
    xgb_type_enc_pred = cross_val_predict(xgb_type, X.values, y_type_enc, cv=CV_FOLDS)
    xgb_type_pred = le_type.inverse_transform(xgb_type_enc_pred)

    print("[step3] Running XGBoost 5-fold CV (fault category)...")
    xgb_cat = XGBClassifier(**XGB_PARAMS)
    xgb_cat_enc_pred = cross_val_predict(xgb_cat, X.values, y_cat_enc, cv=CV_FOLDS)
    xgb_cat_pred = le_cat.inverse_transform(xgb_cat_enc_pred)

    # ── Table 2: fault type ───────────────────────────────────────────────────
    classes = sorted(y_type.unique())
    support = {c: int((y_type == c).sum()) for c in classes}
    rows    = [_table2_row(c, y_type, rf_type_pred, xgb_type_pred, support[c])
               for c in classes]
    rf_wacc  = accuracy_score(y_type, rf_type_pred)
    xgb_wacc = accuracy_score(y_type, xgb_type_pred)
    rf_wf1   = f1_score(y_type, rf_type_pred,  average="weighted")
    xgb_wf1  = f1_score(y_type, xgb_type_pred, average="weighted")
    _print_table2(rows, rf_wacc, xgb_wacc, rf_wf1, xgb_wf1)

    # ── Table 3: fault category ───────────────────────────────────────────────
    _print_table3(y_cat, rf_cat_pred, xgb_cat_pred)

    return X, y_loc


def reproduce_location_regression(X: pd.DataFrame, y_loc: pd.Series) -> None:
    """Fault location regression: RF MAE and XGBoost MAE (Section 5.3)."""
    print("\n[step3] Running fault location regression (5-fold CV)...")

    rf_loc  = RandomForestRegressor(**RF_PARAMS)
    xgb_loc = XGBRegressor(n_estimators=200, random_state=42, verbosity=0)

    rf_mae  = -cross_val_score(rf_loc,  X.values, y_loc.values, cv=CV_FOLDS,
                                scoring="neg_mean_absolute_error").mean()
    rf_rmse = np.sqrt(-cross_val_score(rf_loc, X.values, y_loc.values, cv=CV_FOLDS,
                                       scoring="neg_mean_squared_error")).mean()
    xgb_mae = -cross_val_score(xgb_loc, X.values, y_loc.values, cv=CV_FOLDS,
                                scoring="neg_mean_absolute_error").mean()

    feeder_length = y_loc.max() - y_loc.min()
    relative_err  = rf_mae / feeder_length * 100 if feeder_length > 0 else float("nan")

    print("\n" + "=" * 60)
    print("FAULT LOCATION REGRESSION — Section 5.3")
    print("=" * 60)
    print(f"Feeder range  : {y_loc.min():.2f} – {y_loc.max():.2f} km  "
          f"(span {feeder_length:.2f} km)")
    print(f"RF  MAE       : {rf_mae:.4f} km")
    print(f"RF  RMSE      : {rf_rmse:.4f} km")
    print(f"XGB MAE       : {xgb_mae:.4f} km")
    print(f"Relative error (RF MAE / feeder length): {relative_err:.1f}%")


def main() -> None:
    if not BUS13_CSV.exists():
        print(f"[ERROR] Testbed file not found: {BUS13_CSV}", file=sys.stderr)
        sys.exit(1)
    print("=" * 70)
    print("MAFD — Step 3: Classification results  (Tables 2, 3, location)")
    print("=" * 70)
    X, y_loc = reproduce_tables_2_and_3()
    reproduce_location_regression(X, y_loc)
    print("\n[step3] Done.")


if __name__ == "__main__":
    main()
