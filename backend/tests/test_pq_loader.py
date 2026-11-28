"""
Tests for ml/scripts/pq_loader.py — the Power Lab power-quality export loader.

WHY THESE TESTS EXIST IN THIS FORM
    The loader was written before anyone had access to the data, so it cannot be
    validated against real values. What CAN be validated is the mathematics and
    the assumption-detection, and that is what these tests pin:

      - the symmetrical-component transform against hand-computed cases, and
        against the scalar implementation in ml/test_bed_models/feature_extractor, so the two
        cannot drift apart;
      - the CSV quirks that would otherwise corrupt a load silently (the leading
        spaces, meter numbers losing leading zeros);
      - that each assumption-detector actually fires on the wrong assumption —
        a check that never fires is worse than no check, because it reads as
        reassurance.

    When real data arrives, these stay valid. What is NOT covered is whether the
    PQConfig DEFAULTS match the real export; only the data can answer that, via
    check_angle_convention() and validate_ranges().
"""

from __future__ import annotations

import cmath
import math
import warnings

import numpy as np
import pandas as pd
import pytest

from ml.scripts.pq_loader import (
    DIAG_COUNT_COLUMNS,
    DIAG_FLAG_COLUMNS,
    FUND_PAIRS,
    HEADER_REFERENCE,
    PQConfig,
    active_diags,
    check_angle_convention,
    derive_harmonics,
    derive_sequence,
    diag_increments,
    expected_columns,
    interval_report,
    pq_feature_columns,
    read_pq_csv,
    sequence_components,
    synthesize_pq_frame,
    validate_ranges,
)
from ml.test_bed_models.feature_extractor import FeatureExtractor

# --------------------------------------------------------------------------
# the delivered schema
# --------------------------------------------------------------------------

# data/power_lab/ is gitignored so no utility data can reach GitHub, with the header
# alone negated back in. Someone who excludes even that gets skips, not
# failures — the same choice the repo makes for the real-DB tests, which skip
# when no database answers rather than failing the suite.
needs_header = pytest.mark.skipif(
    not HEADER_REFERENCE.exists(),
    reason=f"{HEADER_REFERENCE.name} not present (gitignored?); schema-contract test needs it",
)


@needs_header
def test_header_reference_is_the_delivered_schema():
    cols = expected_columns()
    assert len(cols) == 98, f"expected the 98 delivered columns, got {len(cols)}"
    assert len(set(cols)) == 98, "duplicate column names after stripping whitespace"
    assert cols[:3] == ["feedername", "meternumber", "gateway_time"]
    # Every name must already be stripped — the raw header has 94 leading spaces.
    assert all(c == c.strip() for c in cols)


@needs_header
def test_fifteen_fundamental_harmonic_pairs_all_exist_in_the_header():
    cols = set(expected_columns())
    assert len(FUND_PAIRS) == 15
    for with_harm, fund_only, _ in FUND_PAIRS:
        assert with_harm in cols, f"{with_harm} is not a delivered column"
        assert fund_only in cols, f"{fund_only} is not a delivered column"


@needs_header
def test_every_diag_flag_and_count_is_a_delivered_column():
    cols = set(expected_columns())
    for c in DIAG_FLAG_COLUMNS + DIAG_COUNT_COLUMNS:
        assert c in cols, f"{c} is not a delivered column"


# --------------------------------------------------------------------------
# the sequence transform
# --------------------------------------------------------------------------


def test_balanced_set_is_pure_positive_sequence():
    """A healthy balanced feeder: I1 carries everything, I0 and I2 are zero."""
    mag = 10.0
    ph = np.array(
        [
            mag * cmath.exp(0j),
            mag * cmath.exp(1j * math.radians(-120)),
            mag * cmath.exp(1j * math.radians(120)),
        ]
    )
    i0, i1, i2 = sequence_components(ph[0:1], ph[1:2], ph[2:3])
    assert abs(i0[0]) == pytest.approx(0.0, abs=1e-9)
    assert abs(i1[0]) == pytest.approx(mag, abs=1e-9)
    assert abs(i2[0]) == pytest.approx(0.0, abs=1e-9)


def test_open_phase_c_gives_exactly_half_ratios():
    """
    Hand-computed: Ia=10/_0, Ib=10/_-120, Ic=0.
      I0 = (10 + 10/_-120)/3            -> |I0| = 10/3
      I1 = (10 + 1/_120 * 10/_-120)/3   -> |I1| = 20/3
      I2 = (10 + 1/_240 * 10/_-120)/3   -> |I2| = 10/3
    So both ratios are exactly 0.5 — the signature of one lost phase.
    """
    a = np.array([10.0 + 0j])
    b = np.array([10.0 * cmath.exp(1j * math.radians(-120))])
    c = np.array([0j])
    i0, i1, i2 = sequence_components(a, b, c)
    assert abs(i0[0]) == pytest.approx(10 / 3, rel=1e-9)
    assert abs(i1[0]) == pytest.approx(20 / 3, rel=1e-9)
    assert abs(i2[0]) == pytest.approx(10 / 3, rel=1e-9)
    assert abs(i0[0]) / abs(i1[0]) == pytest.approx(0.5, rel=1e-9)
    assert abs(i2[0]) / abs(i1[0]) == pytest.approx(0.5, rel=1e-9)


def test_vectorized_transform_agrees_with_the_feature_extractor():
    """
    Pins the two Fortescue implementations together.

    FeatureExtractor._sequence is scalar (it runs per cycle on a waveform);
    this module needs a vectorized one for whole frames. Two implementations of
    the same transform is a drift risk, so assert they agree — if someone
    changes one, this fails rather than the two paths quietly disagreeing about
    what I2/I1 means.
    """
    rng = np.random.default_rng(7)
    for _ in range(25):
        mags = rng.uniform(0, 100, 3)
        angs = rng.uniform(-180, 180, 3)
        ph = mags * np.exp(1j * np.deg2rad(angs))
        v0, v1, v2 = sequence_components(ph[0:1], ph[1:2], ph[2:3])
        s0, s1, s2 = FeatureExtractor._sequence(ph[0], ph[1], ph[2])
        assert v0[0] == pytest.approx(s0, rel=1e-12, abs=1e-12)
        assert v1[0] == pytest.approx(s1, rel=1e-12, abs=1e-12)
        assert v2[0] == pytest.approx(s2, rel=1e-12, abs=1e-12)


def test_low_current_floor_zeroes_ratios_on_a_dead_phase():
    """
    Below the floor the ratios are noise over noise, so they must read 0 rather
    than a large meaningless number — the same guard FeatureExtractor applies.
    """
    df = synthesize_pq_frame(40, n_meters=2, seed=3)
    for p in ("a", "b", "c"):
        df[f"phase_{p}_current"] = 0.01
    out = derive_sequence(df, PQConfig(low_current_floor=1.0))
    assert (out["i0_i1"] == 0).all()
    assert (out["i2_i1"] == 0).all()


def test_derived_columns_are_never_inf_or_nan():
    """docs/System_Architecture.md section 11: non-finite features biased the testbed."""
    df = synthesize_pq_frame(60, n_meters=3, seed=11)
    df.loc[0, [f"phase_{p}_voltage" for p in ("a", "b", "c")]] = 0.0
    df.loc[1, [f"phase_{p}_current" for p in ("a", "b", "c")]] = 0.0
    out = derive_sequence(df, PQConfig())
    for col in ("i0_i1", "i2_i1", "v0_v1", "v2_v1", "vunb_pct", "iunb_pct"):
        assert np.isfinite(out[col].to_numpy()).all(), f"{col} produced inf/nan"


# --------------------------------------------------------------------------
# the CSV quirks
# --------------------------------------------------------------------------


def test_leading_spaces_and_meter_number_survive_a_round_trip(tmp_path):
    """
    The delivered header has a leading space on 94 of 98 names, and meter
    numbers have leading zeros. Both are silent corruptions: without
    skipinitialspace every lookup raises KeyError, and an int64 meternumber
    merges 00012345 with 12345.
    """
    df = synthesize_pq_frame(12, n_meters=2, seed=5)
    path = tmp_path / "export.csv"
    # Re-introduce the delivered formatting: a space after each comma.
    header = ",".join([df.columns[0]] + [f" {c}" for c in df.columns[1:]])
    body = df.to_csv(index=False, header=False).replace(",", ", ")
    path.write_text(header + "\n" + body, encoding="utf-8")

    loaded = read_pq_csv(path, PQConfig())
    assert list(loaded.columns) == list(df.columns)
    assert loaded["meternumber"].iloc[0].startswith("000"), "leading zeros were eaten"
    assert str(loaded["meternumber"].dtype) == "string"
    assert pd.api.types.is_numeric_dtype(loaded["phase_a_voltage"])
    assert isinstance(loaded["gateway_time"].dtype, pd.DatetimeTZDtype)


@needs_header
def test_strict_columns_raises_on_schema_drift(tmp_path):
    df = synthesize_pq_frame(5, n_meters=1, seed=2).drop(columns=["frequency"])
    path = tmp_path / "drifted.csv"
    df.to_csv(path, index=False)
    with pytest.raises(ValueError, match="column drift"):
        read_pq_csv(path, PQConfig(strict_columns=True))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        read_pq_csv(path, PQConfig(strict_columns=False))
    assert any("column drift" in str(w.message) for w in caught)


# --------------------------------------------------------------------------
# the assumption detectors — each must FIRE on the wrong assumption
# --------------------------------------------------------------------------


def test_angle_convention_check_confirms_a_correct_config():
    """The synthetic frame is built in degrees with the argument taken directly."""
    df = synthesize_pq_frame(300, n_meters=4, seed=13)
    out = check_angle_convention(df, PQConfig())
    assert out["config_is_best"], out["recommendation"]
    assert out["best"] == "degrees/sign+1"


def test_angle_convention_check_catches_a_flipped_sign():
    """
    The sign is the case the neutral residual CANNOT see: conjugating every
    phasor leaves |I0| identical. It is caught by the median i2_i1 tiebreak, so
    assert both that the recommendation is right and that the tiebreak is what
    decided it.
    """
    df = synthesize_pq_frame(300, n_meters=4, seed=13)
    out = check_angle_convention(df, PQConfig(angle_sign=-1))
    assert not out["config_is_best"]
    assert out["best"] == "degrees/sign+1"
    assert out["decided_sign_by"] == "median i2_i1"
    scores = out["scores"]
    # The two signs are indistinguishable on the neutral residual...
    assert scores["degrees/sign+1"]["neutral_rel_error"] == pytest.approx(
        scores["degrees/sign-1"]["neutral_rel_error"], abs=1e-12
    )
    # ...and the wrong one makes a balanced feeder look all-negative-sequence.
    assert scores["degrees/sign+1"]["median_i2_i1"] < 0.1
    assert scores["degrees/sign-1"]["median_i2_i1"] > 0.5


def test_radians_mistaken_for_degrees_is_reported():
    df = synthesize_pq_frame(50, n_meters=2, seed=17)
    for c in [f"phase_{p}_{q}_angle" for p in ("a", "b", "c") for q in ("voltage", "current")]:
        df[c] = np.deg2rad(df[c])
    findings = validate_ranges(df, PQConfig(angle_unit="degrees"))
    assert any("look like RADIANS" in f for f in findings), findings


def test_wrong_nominal_voltage_is_reported():
    df = synthesize_pq_frame(50, n_meters=2, seed=19)
    findings = validate_ranges(df, PQConfig(nominal_voltage_ln=7200.0))
    assert any("nominal_voltage_ln" in f for f in findings), findings


def test_wrong_nominal_frequency_is_reported():
    """
    The default is 60 Hz on the event log's evidence, but Jamaica is commonly
    cited as 50 Hz, so this detector is the one that settles it against the
    real `frequency` column. Build at 50 and assert a 60 Hz config complains.
    """
    df = synthesize_pq_frame(50, n_meters=2, seed=23, config=PQConfig(nominal_hz=50.0))
    findings = validate_ranges(df, PQConfig(nominal_hz=60.0))
    assert any("nominal_hz" in f for f in findings), findings


def test_phase_a_reference_convention_is_reported():
    df = synthesize_pq_frame(50, n_meters=2, seed=29)
    for q in ("voltage", "current"):
        for p in ("a", "b", "c"):
            df[f"phase_{p}_{q}_angle"] -= df["phase_a_voltage_angle"]
    findings = validate_ranges(df, PQConfig(angle_is_relative_to_phase_a_voltage=False))
    assert any("relative to phase A" in f for f in findings), findings


def test_non_cumulative_counts_are_reported():
    """If the counts are per-interval, differencing them produces negatives."""
    df = synthesize_pq_frame(200, n_meters=4, seed=31)
    rng = np.random.default_rng(0)
    for c in DIAG_COUNT_COLUMNS:
        df[c] = rng.integers(0, 5, len(df)).astype(float)
    findings = validate_ranges(df, PQConfig(diag_counts_are_cumulative=True))
    assert any("NOT cumulative" in f for f in findings), findings


def test_power_factor_as_percent_is_reported():
    df = synthesize_pq_frame(30, n_meters=2, seed=37)
    df["power_factor"] = df["power_factor"] * 100.0
    findings = validate_ranges(df, PQConfig())
    assert any("power_factor" in f and "percent" in f for f in findings), findings


# --------------------------------------------------------------------------
# diag counters, flags and harmonics
# --------------------------------------------------------------------------


def test_cumulative_counts_become_per_interval_deltas():
    df = pd.DataFrame(
        {
            "feedername": ["F1"] * 3 + ["F1"] * 3,
            "meternumber": ["001"] * 3 + ["002"] * 3,
            "gateway_time": pd.to_datetime(
                ["2026-01-01T00:00Z", "2026-01-01T00:15Z", "2026-01-01T00:30Z"] * 2
            ),
            "diag2_voltage_imbalance_count": [5.0, 7.0, 7.0, 100.0, 100.0, 103.0],
        }
    )
    out = diag_increments(df, PQConfig(diag_counts_are_cumulative=True))
    deltas = out.sort_values(["meternumber", "gateway_time"])[
        "diag2_voltage_imbalance_count_delta"
    ].tolist()
    # First row of each meter has no predecessor -> 0, not NaN.
    assert deltas == [0.0, 2.0, 0.0, 0.0, 0.0, 3.0]


def test_a_meter_reset_is_clamped_not_negative():
    df = pd.DataFrame(
        {
            "feedername": ["F1"] * 3,
            "meternumber": ["001"] * 3,
            "gateway_time": pd.to_datetime(
                ["2026-01-01T00:00Z", "2026-01-01T00:15Z", "2026-01-01T00:30Z"]
            ),
            "diag2_voltage_imbalance_count": [90.0, 95.0, 2.0],
        }
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        out = diag_increments(df, PQConfig(diag_counts_are_cumulative=True))
    assert (out["diag2_voltage_imbalance_count_delta"] >= 0).all()
    assert any("reset or rollover" in str(w.message) for w in caught)


def test_non_cumulative_counts_pass_through_unchanged():
    df = synthesize_pq_frame(20, n_meters=2, seed=41)
    out = diag_increments(df, PQConfig(diag_counts_are_cumulative=False))
    for c in DIAG_COUNT_COLUMNS:
        assert (out[f"{c}_delta"] == out[c]).all()


def test_active_diags_names_conditions_in_words_not_codes():
    """
    backend/faults/constants.py FAULT_QUERY_TERMS exists because a bare code
    retrieves the wrong SOP. The trigger payload must carry descriptions.
    """
    df = synthesize_pq_frame(400, n_meters=4, seed=43)
    diags = active_diags(df)
    assert len(diags) == len(df)
    flagged = diags[diags.map(len) > 0]
    assert len(flagged), "the synthetic frame raised no flags at all"
    for conditions in flagged.head(20):
        for text in conditions:
            assert " " in text, f"{text!r} looks like a code, not a description"
            assert not text.startswith("diag")


def test_harmonic_content_is_the_difference_of_the_pair():
    df = synthesize_pq_frame(30, n_meters=2, seed=47)
    out = derive_harmonics(df)
    for with_harm, fund_only, name in FUND_PAIRS:
        assert name in out.columns
        expected = df[with_harm].astype(float) - df[fund_only].astype(float)
        np.testing.assert_allclose(out[name].to_numpy(), expected.to_numpy(), rtol=1e-12)


# --------------------------------------------------------------------------
# the feature list and the cadence report
# --------------------------------------------------------------------------


def test_feature_columns_exclude_the_targets_and_the_clock():
    """
    The flags and counts are what a model PREDICTS or is TRIGGERED by; training
    on them is leakage. time_remaining_in_subinterval is a polling artifact.
    """
    df = synthesize_pq_frame(40, n_meters=2, seed=53)
    df = diag_increments(derive_harmonics(derive_sequence(df, PQConfig())), PQConfig())
    cols = pq_feature_columns(df, PQConfig())
    for c in DIAG_FLAG_COLUMNS + DIAG_COUNT_COLUMNS:
        assert c not in cols
        assert f"{c}_delta" not in cols
    assert "time_remaining_in_subinterval" not in cols
    assert "feedername" not in cols and "meternumber" not in cols
    # The derived physics IS a feature.
    for c in ("i0_i1", "i2_i1", "vunb_pct", "harm_phase_a_kw_demand"):
        assert c in cols, f"{c} should be available to a model"


def test_drop_columns_is_honoured():
    df = synthesize_pq_frame(20, n_meters=2, seed=59)
    df = derive_sequence(df, PQConfig())
    cols = pq_feature_columns(df, PQConfig(drop_columns=["frequency", "power_factor"]))
    assert "frequency" not in cols and "power_factor" not in cols


def test_interval_report_recovers_the_cadence():
    """
    Also covers the string-timestamp coercion: an in-memory frame holds ISO
    strings, and subtracting those raises a TypeError from deep inside pandas
    that reads like a pandas bug rather than an unparsed column — so
    interval_report must coerce rather than assume read_pq_csv ran.
    """
    cfg = PQConfig(subinterval_seconds=900)
    df = synthesize_pq_frame(120, n_meters=4, seed=61, config=cfg)
    # pandas 3 infers StringDtype here where pandas 2 gave object, so assert the
    # thing that actually matters: it is not yet a datetime.
    assert not isinstance(df["gateway_time"].dtype, pd.DatetimeTZDtype)
    rep = interval_report(df, cfg)
    assert rep["modal_interval_seconds"] == pytest.approx(900.0)
    assert "ARRIVAL" in rep["note"]
