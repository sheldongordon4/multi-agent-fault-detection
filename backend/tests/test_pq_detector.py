"""
Tests for ml/pq_detector.py — the IsolationForest on the Power Lab meter export.

These pin the things that make this detector different from the testbed one and
that would otherwise fail silently: that it trains only on known-good rows, that
the flags never leak into the features, that scaling is applied from TRAINING
time rather than refitted per batch, and that the threshold means what it says.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from ml.pq_detector import (
    PQ_MODEL_PATH,
    detect_row,
    evaluate,
    normal_mask,
    top_contributors,
    train,
)
from ml.scripts.pq_loader import (
    DIAG_COUNT_COLUMNS,
    DIAG_FLAG_COLUMNS,
    PQConfig,
    derive_harmonics,
    derive_sequence,
    diag_increments,
    pq_feature_columns,
    synthesize_pq_frame,
)


@pytest.fixture(scope="module")
def frame() -> pd.DataFrame:
    cfg = PQConfig()
    raw = synthesize_pq_frame(1200, n_meters=8, seed=101, config=cfg)
    return diag_increments(derive_harmonics(derive_sequence(raw, cfg)), cfg)


@pytest.fixture(scope="module")
def feats(frame) -> list[str]:
    return pq_feature_columns(frame, PQConfig())


@pytest.fixture(scope="module")
def detector(frame, feats):
    return train(frame, feats, seed=7, save=False, verbose=False)


# --------------------------------------------------------------------------
# what counts as normal
# --------------------------------------------------------------------------


def test_normal_mask_is_all_eight_flags_clear(frame):
    clean = normal_mask(frame)
    assert clean.any() and not clean.all(), "fixture should contain both classes"
    present = [c for c in DIAG_FLAG_COLUMNS if c in frame.columns]
    # Every clean row has no flag set; every dirty row has at least one.
    assert frame.loc[clean, present].to_numpy().sum() == 0
    assert (frame.loc[~clean, present].to_numpy().sum(axis=1) > 0).all()


def test_normal_mask_ignores_the_cumulative_counters(frame):
    """
    A non-zero diag COUNT means the condition happened at some point in the
    meter's life, not that it is happening now. Using the counters here would
    shrink the normal set to almost nothing on a real export, where most meters
    have tripped something eventually.
    """
    df = frame.copy()
    for c in DIAG_COUNT_COLUMNS:
        df[c] = 999.0
    assert normal_mask(df).sum() == normal_mask(frame).sum()


def test_missing_flags_raise_rather_than_assume_everything_is_normal(frame):
    df = frame.drop(columns=[c for c in DIAG_FLAG_COLUMNS if c in frame.columns])
    with pytest.raises(ValueError, match="cannot tell normal from faulted"):
        normal_mask(df)


# --------------------------------------------------------------------------
# no leakage
# --------------------------------------------------------------------------


def test_the_model_never_sees_a_flag_or_counter(detector):
    """Training on the labels would make the detector perfect and useless."""
    for c in DIAG_FLAG_COLUMNS + DIAG_COUNT_COLUMNS:
        assert c not in detector.feature_cols
        assert f"{c}_delta" not in detector.feature_cols


def test_training_uses_only_normal_rows(frame, feats):
    """
    Fit on a frame whose flagged rows are electrically absurd. If those rows
    reached the fit, the scaler's mean would be dragged far off the normal mean.
    """
    df = frame.copy()
    dirty = ~normal_mask(df)
    df.loc[dirty, "phase_a_voltage"] = 1e6

    det = train(df, feats, seed=3, save=False, verbose=False)
    i = det.feature_cols.index("phase_a_voltage")
    clean_mean = float(df.loc[~dirty, "phase_a_voltage"].mean())
    assert det.scaler.mean_[i] == pytest.approx(clean_mean, rel=0.05)


# --------------------------------------------------------------------------
# the threshold means what it says
# --------------------------------------------------------------------------


def test_false_alarm_rate_lands_near_the_budget(frame, feats):
    """
    The threshold is the q-th percentile of held-out NORMAL scores, so the
    false-alarm rate on normal rows should come out near q — not at sklearn's
    `contamination`, which assumes a dirty training set.
    """
    det = train(frame, feats, threshold_quantile=0.02, seed=11, save=False, verbose=False)
    report = evaluate(det, frame)
    assert report["target_false_alarm_rate"] == 0.02
    assert report["false_alarm_rate"] < 0.10, report


def test_a_tighter_budget_flags_fewer_normal_rows(frame, feats):
    loose = train(frame, feats, threshold_quantile=0.10, seed=5, save=False, verbose=False)
    tight = train(frame, feats, threshold_quantile=0.01, seed=5, save=False, verbose=False)
    clean = normal_mask(frame)
    assert loose.predict(frame[clean]).sum() > tight.predict(frame[clean]).sum()


# --------------------------------------------------------------------------
# scoring
# --------------------------------------------------------------------------


def test_scaling_comes_from_training_not_from_the_batch(detector, frame):
    """
    A single row has no spread to scale by, so a detector that refitted a scaler
    per batch would score one row differently from that same row inside a batch.
    The stored scaler must make the two identical.
    """
    batch_scores = detector.score(frame.head(20))
    for i in range(5):
        single = float(detector.score(frame.iloc[[i]])[0])
        assert single == pytest.approx(float(batch_scores[i]), abs=1e-9)


def test_an_absurd_row_scores_worse_than_a_normal_one(detector, frame):
    clean = frame[normal_mask(frame)]
    weird = clean.iloc[[0]].copy()
    for p in ("a", "b", "c"):
        weird[f"phase_{p}_voltage"] = weird[f"phase_{p}_voltage"] * 0.3
    weird["i2_i1"] = 0.8
    assert float(detector.score(weird)[0]) < float(detector.score(clean.iloc[[0]])[0])


def test_missing_training_column_raises_instead_of_scoring_nonsense(detector, frame):
    df = frame.drop(columns=[detector.feature_cols[0]])
    with pytest.raises(ValueError, match="the model trained on are absent"):
        detector.score(df)


def test_detect_row_payload_shape(detector, frame):
    out = detect_row(frame.iloc[0], detector)
    assert set(out) == {
        "is_anomaly",
        "anomaly_score",
        "threshold",
        "severity",
        "detector",
    }
    assert isinstance(out["is_anomaly"], bool)
    assert out["severity"] in {"none", "low", "moderate", "high"}
    assert out["detector"] == "pq_isoforest"


def test_severity_is_none_when_not_anomalous(detector, frame):
    clean = frame[normal_mask(frame)]
    for i in range(min(10, len(clean))):
        out = detect_row(clean.iloc[i], detector)
        if not out["is_anomaly"]:
            assert out["severity"] == "none"


# --------------------------------------------------------------------------
# evaluation + explanation
# --------------------------------------------------------------------------


def test_evaluate_reports_per_condition_not_just_a_headline(detector, frame):
    """
    An aggregate recall hides that a detector may be blind to a whole condition.
    The per-condition breakdown is the point of this report.
    """
    report = evaluate(detector, frame)
    assert report["per_condition_recall"], "no conditions reported"
    for col, stats in report["per_condition_recall"].items():
        assert col in DIAG_FLAG_COLUMNS
        assert 0.0 <= stats["recall"] <= 1.0
        assert stats["n"] > 0
        assert " " in stats["condition"], "condition should be words, not a code"
    c = report["confusion"]
    assert c["tp"] + c["fp"] + c["fn"] + c["tn"] == len(frame)


def test_top_contributors_are_z_scores_against_normal(detector, frame):
    clean = frame[normal_mask(frame)]
    weird = clean.iloc[[0]].copy()
    weird["phase_a_voltage"] = weird["phase_a_voltage"] * 0.2

    out = top_contributors(detector, weird, k=5)
    assert len(out) == 5
    assert abs(out[0]["z_score"]) >= abs(out[-1]["z_score"]), "should be ranked"
    names = [c["feature"] for c in out]
    assert "phase_a_voltage" in names
    hit = next(c for c in out if c["feature"] == "phase_a_voltage")
    assert hit["direction"] == "below normal"


def test_all_flagged_training_data_raises_rather_than_training_on_nothing(frame, feats):
    df = frame.copy()
    df["diag2_voltage_imbalance_flag"] = 1.0
    with pytest.raises(ValueError, match="no normal data to train on"):
        train(df, feats, save=False, verbose=False)


def test_save_and_load_round_trip(frame, feats, tmp_path, monkeypatch):
    import ml.pq_detector as mod

    path = tmp_path / "pq_detector.pkl"
    monkeypatch.setattr(mod, "PQ_MODEL_PATH", path)
    det = mod.train(frame, feats, seed=13, save=True, verbose=False)
    assert path.exists()
    loaded = mod.load_model()
    np.testing.assert_allclose(loaded.score(frame.head(25)), det.score(frame.head(25)), rtol=1e-12)
    assert loaded.feature_cols == det.feature_cols
    assert loaded.threshold == pytest.approx(det.threshold)


def test_training_does_not_write_the_model_when_save_is_false(frame, feats):
    before = PQ_MODEL_PATH.exists()
    train(frame, feats, seed=17, save=False, verbose=False)
    assert PQ_MODEL_PATH.exists() == before
