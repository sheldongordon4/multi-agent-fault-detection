"""
pq_detector.py — IsolationForest anomaly detector for the Power Lab meter export.

SIBLING OF ml/test_bed_models/fault_detector.py, NOT A REPLACEMENT
    fault_detector scores a testbed EVENT row: 30 per-bus features spanning a
    whole feeder over a 0.5 s fault window, already in per-unit. This module
    scores a METER-INTERVAL row: one point on the network, a multi-minute
    aggregate, in volts and amps. Neither model can read the other's rows, and
    both paths stay live (docs/Power_Lab_PQ_Data.md section 2).

WHAT "NORMAL" MEANS HERE
    The export carries no fault labels, but it does carry the meter's own eight
    diagnostic flags. A row with all eight clear is the closest thing to a known
    good interval, and that is what the model trains on — the same
    train-on-normal-only shape as the testbed path, except the normal set is
    SELECTED from real data rather than generated.

    That set is not pure, and it should not be treated as if it were: a meter
    drifting toward a problem still reads all-zero until its threshold trips.
    Those rows are in the training data. The effect is a model slightly more
    tolerant of early drift than it ideally would be, which is worth knowing
    when its flagged rows are reviewed — see `evaluate()`.

THREE THINGS THIS DOES THAT THE TESTBED DETECTOR DOES NOT
  1. SCALES THE FEATURES. The testbed rows are per-unit and comparable; these
     are not. Voltage is ~240, current ~50, THD ~4, and the sequence ratios
     ~0.03. An IsolationForest splits on raw values, so unscaled it spends
     almost all of its splits on voltage and current and effectively never looks
     at the ratios — which are the columns that carry the unbalanced-fault
     signal. The scaler is fitted on the NORMAL rows only and stored in the
     bundle, so scoring applies the training-time scaling rather than refitting
     to whatever batch arrives.
  2. SETS THE THRESHOLD FROM HELD-OUT NORMAL DATA. sklearn's `contamination`
     assumes the training set contains that fraction of anomalies. Ours is meant
     to be clean, so contamination is the wrong knob. Instead the threshold is
     the q-th percentile of scores on held-out normal rows: "flag the 1% of
     known-good intervals that look least normal" is a false-alarm budget you
     can actually defend to an operator.
  3. HOLDS OUT WHOLE METERS. Consecutive intervals from one meter are nearly
     identical, so a random split lets the model memorise a meter and report a
     score it will not reproduce on a new one.
"""

from __future__ import annotations

import pickle
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.preprocessing import StandardScaler

ROOT_DIR = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from ml.scripts.pq_loader import (  # noqa: E402
    DIAG_CONDITIONS,
    DIAG_FLAG_COLUMNS,
    PQConfig,
    derive_harmonics,
    derive_sequence,
    diag_increments,
    pq_feature_columns,
    synthesize_pq_frame,
)

# Anchored to ROOT_DIR for the same reason the testbed models are: a
# parent-relative path silently follows the module if it is ever moved.
MODEL_DIR = ROOT_DIR / "ml" / "models"
MODEL_DIR.mkdir(parents=True, exist_ok=True)
PQ_MODEL_PATH = MODEL_DIR / "pq_detector.pkl"


@dataclass
class PQDetector:
    """A fitted detector plus everything needed to score a new row the same way."""

    model: IsolationForest
    scaler: StandardScaler
    feature_cols: list[str]
    threshold: float
    """Scores at or below this are anomalous. Chosen on held-out NORMAL rows."""
    threshold_quantile: float
    trained_on: dict = field(default_factory=dict)

    def score(self, df: pd.DataFrame) -> np.ndarray:
        """Anomaly scores (higher = more normal), aligned to the training columns."""
        X = _matrix(df, self.feature_cols, self.scaler)
        return self.model.score_samples(X)

    def predict(self, df: pd.DataFrame) -> np.ndarray:
        """True where the row is anomalous."""
        return self.score(df) <= self.threshold


def normal_mask(df: pd.DataFrame) -> pd.Series:
    """
    True where every diagnostic flag is clear — the known-good intervals.

    The flags are the ONLY normal/fault indicator in the export; there is no
    single is_fault column. `diag*_count` cannot substitute: the counters are
    cumulative, so a non-zero count means "ever", not "now".
    """
    present = [c for c in DIAG_FLAG_COLUMNS if c in df.columns]
    if not present:
        raise ValueError(
            "no diag flag columns present — cannot tell normal from faulted. "
            f"Expected some of: {DIAG_FLAG_COLUMNS[:3]}..."
        )
    return df[present].fillna(0).astype("float64").eq(0).all(axis=1)


def _matrix(df: pd.DataFrame, feature_cols: list[str], scaler: StandardScaler) -> np.ndarray:
    """Align to the training columns, impute, scale. Missing columns raise."""
    missing = [c for c in feature_cols if c not in df.columns]
    if missing:
        raise ValueError(
            f"{len(missing)} column(s) the model trained on are absent: {missing[:5]}. "
            "Run the frame through ml.scripts.pq_loader.load_pq so the derived columns exist."
        )
    X = df[feature_cols].apply(pd.to_numeric, errors="coerce")
    X = X.replace([np.inf, -np.inf], np.nan)
    # Median of the incoming batch is wrong for a single row; the scaler's own
    # training mean is the stable fallback.
    X = X.fillna(pd.Series(scaler.mean_, index=feature_cols))
    return scaler.transform(X.to_numpy())


def _meter_split(df: pd.DataFrame, holdout_frac: float, seed: int) -> tuple[np.ndarray, np.ndarray]:
    """
    Split by METER, not by row — see the module docstring.

    Falls back to a row split only when there are too few meters for a meter
    split to leave anything on either side, and says so in the returned stats.
    """
    rng = np.random.default_rng(seed)
    if "meternumber" in df.columns and df["meternumber"].nunique() >= 4:
        meters = np.array(sorted(df["meternumber"].dropna().unique()))
        rng.shuffle(meters)
        n_hold = max(1, int(round(holdout_frac * len(meters))))
        held = set(meters[:n_hold].tolist())
        mask = df["meternumber"].isin(held).to_numpy()
        return ~mask, mask
    idx = rng.permutation(len(df))
    cut = int(round((1 - holdout_frac) * len(df)))
    train = np.zeros(len(df), dtype=bool)
    train[idx[:cut]] = True
    return train, ~train


def train(
    df: pd.DataFrame,
    feature_cols: list[str] | None = None,
    *,
    n_estimators: int = 300,
    threshold_quantile: float = 0.01,
    holdout_frac: float = 0.3,
    seed: int = 42,
    save: bool = True,
    verbose: bool = True,
) -> PQDetector:
    """
    Fit on the normal rows, set the threshold from held-out normal rows.

    Args:
        df:                 a frame from ml.scripts.pq_loader.load_pq (derived columns present).
        feature_cols:       defaults to pq_feature_columns(df), which already excludes
                            the flags and counters — training on those is leakage.
        threshold_quantile: the false-alarm budget. 0.01 means "flag the 1% of
                            known-good intervals that look least normal".
        holdout_frac:       fraction of METERS held out to set the threshold.
    """
    cols = feature_cols or pq_feature_columns(df)
    cols = [c for c in cols if df[c].notna().any() and df[c].nunique(dropna=True) > 1]
    if not cols:
        raise ValueError("no usable feature columns — every candidate is constant or empty")

    clean = normal_mask(df)
    if not clean.any():
        raise ValueError("every row has a diagnostic flag set — no normal data to train on")
    normal = df[clean]

    fit_mask, hold_mask = _meter_split(normal, holdout_frac, seed)
    if fit_mask.sum() < 10 or hold_mask.sum() < 5:
        # Too little to hold anything out; fit on all of it and accept that the
        # threshold is set in-sample, which is optimistic. Said out loud rather
        # than silently degraded.
        fit_mask = np.ones(len(normal), dtype=bool)
        hold_mask = fit_mask
        split_note = "in-sample threshold (too few normal rows/meters to hold any out)"
    else:
        split_note = f"threshold from {int(hold_mask.sum())} held-out normal rows"

    scaler = StandardScaler().fit(
        normal[fit_mask][cols].apply(pd.to_numeric, errors="coerce").fillna(0).to_numpy()
    )
    model = IsolationForest(
        n_estimators=n_estimators,
        contamination="auto",  # the threshold is set below, not by this
        random_state=seed,
        n_jobs=-1,
    )
    model.fit(_matrix(normal[fit_mask], cols, scaler))

    hold_scores = model.score_samples(_matrix(normal[hold_mask], cols, scaler))
    threshold = float(np.quantile(hold_scores, threshold_quantile))

    det = PQDetector(
        model=model,
        scaler=scaler,
        feature_cols=cols,
        threshold=threshold,
        threshold_quantile=threshold_quantile,
        trained_on={
            "rows_total": int(len(df)),
            "rows_normal": int(clean.sum()),
            "rows_flagged": int((~clean).sum()),
            "rows_fitted": int(fit_mask.sum()),
            "meters": int(df["meternumber"].nunique()) if "meternumber" in df.columns else 0,
            "n_features": len(cols),
            "split_note": split_note,
            "trained_at": datetime.now(UTC).isoformat(),
        },
    )
    if save:
        with open(PQ_MODEL_PATH, "wb") as f:
            pickle.dump(det, f)
    if verbose:
        print(
            f"[pq_detector] fitted on {int(fit_mask.sum())} normal rows "
            f"({len(cols)} features), {split_note}, threshold={threshold:.4f}"
            + (f" -> {PQ_MODEL_PATH}" if save else "")
        )
    return det


def load_model() -> PQDetector:
    if not PQ_MODEL_PATH.exists():
        raise FileNotFoundError(
            f"No PQ detector at {PQ_MODEL_PATH}. Train one first: "
            "ml/pq_detector.py --csv <export.csv>"
        )
    with open(PQ_MODEL_PATH, "rb") as f:
        return pickle.load(f)


def evaluate(det: PQDetector, df: pd.DataFrame) -> dict:
    """
    How well do the model's anomalies line up with the meter's own flags?

    Read the PER-CONDITION recall, not just the headline. An IsolationForest on
    these features finds deviations in MAGNITUDE easily — under/over voltage,
    high distortion — and can be near-blind to conditions that live in the
    angles or in a sign, such as reverse energy flow, because those barely move
    the columns it splits on. One aggregate number hides that completely.

    `false_alarm_rate` is a floor, not a defect: the threshold was CHOSEN to flag
    that fraction of normal rows. The number worth arguing about is whether the
    rows it flags are genuinely uninteresting — some will be the pre-trip drift
    described in the module docstring, which is a find, not an error.
    """
    clean = normal_mask(df)
    scores = det.score(df)
    flagged = scores <= det.threshold

    tp = int((flagged & ~clean).sum())
    fp = int((flagged & clean).sum())
    fn = int((~flagged & ~clean).sum())
    tn = int((~flagged & clean).sum())

    per_condition = {}
    for col in [c for c in DIAG_FLAG_COLUMNS if c in df.columns]:
        on = df[col].fillna(0).astype("float64").gt(0).to_numpy()
        if on.sum() == 0:
            continue
        per_condition[col] = {
            "condition": DIAG_CONDITIONS.get(col, col),
            "n": int(on.sum()),
            "recall": round(float((flagged & on).sum() / on.sum()), 4),
            "median_score": round(float(np.median(scores[on])), 4),
        }

    try:
        from sklearn.metrics import roc_auc_score

        auc = float(roc_auc_score((~clean).astype(int), -scores))
    except (ValueError, ImportError):
        auc = float("nan")

    return {
        "threshold": round(det.threshold, 4),
        "confusion": {"tp": tp, "fp": fp, "fn": fn, "tn": tn},
        "recall_any_condition": round(tp / max(tp + fn, 1), 4),
        "precision": round(tp / max(tp + fp, 1), 4),
        "false_alarm_rate": round(fp / max(fp + tn, 1), 4),
        "target_false_alarm_rate": det.threshold_quantile,
        "roc_auc": round(auc, 4) if np.isfinite(auc) else None,
        "per_condition_recall": dict(
            sorted(per_condition.items(), key=lambda kv: kv[1]["recall"], reverse=True)
        ),
        "note": (
            "Per-condition recall is the number that matters. A low value means this "
            "condition does not show up in the magnitude features an IsolationForest "
            "splits on — use the flag for it, not the model."
        ),
    }


def detect_row(row, det: PQDetector | None = None) -> dict:
    """
    Score ONE meter-interval. Shaped like fault_detector.detect_event so the
    coordinator path can consume it unchanged.
    """
    det = det or load_model()
    if isinstance(row, pd.DataFrame):
        frame = row.head(1)
    elif isinstance(row, pd.Series):
        frame = row.to_frame().T
    else:
        frame = pd.DataFrame([row])

    score = float(det.score(frame)[0])
    is_anomaly = score <= det.threshold
    margin = det.threshold - score
    severity = "none"
    if is_anomaly:
        severity = "low" if margin < 0.02 else "moderate" if margin < 0.06 else "high"
    return {
        "is_anomaly": bool(is_anomaly),
        "anomaly_score": round(score, 6),
        "threshold": round(det.threshold, 6),
        "severity": severity,
        "detector": "pq_isoforest",
    }


def top_contributors(det: PQDetector, row, k: int = 5) -> list[dict]:
    """
    Which features put this row outside normal.

    Scaled distance from the training mean, which for a StandardScaler fitted on
    the normal rows is just the z-score. Not a Shapley value and not claimed to
    be — it is the cheap, legible version: "voltage is 4.2 standard deviations
    below what this feeder normally does".
    """
    if isinstance(row, pd.DataFrame):
        frame = row.head(1)
    elif isinstance(row, pd.Series):
        frame = row.to_frame().T
    else:
        frame = pd.DataFrame([row])
    z = _matrix(frame, det.feature_cols, det.scaler)[0]
    order = np.argsort(np.abs(z))[::-1][:k]
    return [
        {
            "feature": det.feature_cols[i],
            "z_score": round(float(z[i]), 3),
            "direction": "above normal" if z[i] > 0 else "below normal",
            "value": float(pd.to_numeric(frame[det.feature_cols[i]], errors="coerce").iloc[0]),
        }
        for i in order
    ]


if __name__ == "__main__":
    import argparse
    import json

    ap = argparse.ArgumentParser(description="Train + evaluate the PQ IsolationForest.")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--csv", help="Path to a Power Lab power-quality export")
    src.add_argument("--synthetic", type=int, metavar="N", help="N synthetic rows (plumbing only)")
    ap.add_argument("--quantile", type=float, default=0.01, help="False-alarm budget")
    ap.add_argument("--no-save", action="store_true")
    args = ap.parse_args()

    cfg = PQConfig()
    if args.csv:
        from ml.scripts.pq_loader import load_pq

        frame, feats = load_pq(args.csv, cfg)
    else:
        raw = synthesize_pq_frame(args.synthetic, config=cfg)
        frame = diag_increments(derive_harmonics(derive_sequence(raw, cfg)), cfg)
        feats = pq_feature_columns(frame, cfg)
        print(f"[synthetic] {len(frame)} rows — PLUMBING ONLY, findings are circular")

    clean = normal_mask(frame)
    print(f"[pq_detector] normal rows: {int(clean.sum())}, flagged: {int((~clean).sum())}")

    detector = train(frame, feats, threshold_quantile=args.quantile, save=not args.no_save)
    print("\n=== evaluation against the meter's own flags ===")
    print(json.dumps(evaluate(detector, frame), indent=2))

    worst = frame[~clean]
    if len(worst):
        print("\n=== why one flagged row scored anomalous ===")
        print(json.dumps(top_contributors(detector, worst.iloc[0]), indent=2))
