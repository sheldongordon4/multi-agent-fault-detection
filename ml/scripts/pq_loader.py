"""
pq_loader.py — Power Lab power-quality meter export -> analysis-ready DataFrame.

WHAT THIS IS, AND WHAT IT IS NOT
    scripts/load_testbed.py does this job for the OpenDSS testbed sweep: one row
    per simulated fault, 30 per-bus features, labelled with fault type. This
    module does it for the utility's real meter export: one row per demand
    subinterval PER METER, 98 columns, unlabelled. They are siblings, not
    replacements — the testbed model cannot score these rows, and
    docs/Power_Lab_PQ_Data.md explains why in detail.

    The short version: a testbed row is a 0.5 s fault WINDOW across a whole
    feeder; a Power Lab row is a multi-minute INTERVAL AGGREGATE at one point. A fault
    that clears in four cycles does not survive into an interval average.

WRITTEN BEFORE THE DATA WAS AVAILABLE
    Every property of the export that the header alone cannot settle lives in
    `PQConfig`, each field carrying its default and a "VERIFY" note saying how to
    confirm it once real rows exist. Nothing is hard-coded in the function
    bodies. Change the dataclass (or pass `PQConfig(...)`) and every derivation
    downstream follows.

    `check_angle_convention()` is the first thing to run against real data: it
    recomputes the neutral current from the phase phasors and compares it to the
    meter's own `imputed_neutral_current`. If the residual is small, the angle
    unit, sign and reference in PQConfig are right and every sequence column
    below is trustworthy. If it is large, one of those three is wrong and the
    sequence columns are garbage that would otherwise look perfectly plausible.
"""

from __future__ import annotations

import math
import sys
import warnings
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

# Repo root by marker file, not by counting parents — same reason as
# ml/test_bed_models/feature_extractor.py: this package has moved before.
ROOT_DIR = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

# The 98-column header as delivered, kept in the repo so a load can assert the
# export still matches what this module was written against.
HEADER_REFERENCE = ROOT_DIR / "data" / "power_lab" / "power_quality_header.csv"

PHASES = ("a", "b", "c")

# Phase rotation operator a = 1 at 120 degrees, for the symmetrical-component
# transform.
_A = complex(math.cos(2 * math.pi / 3), math.sin(2 * math.pi / 3))


# --------------------------------------------------------------------------
# column groups (derived from the delivered header)
# --------------------------------------------------------------------------

IDENTITY_COLUMNS: list[str] = ["feedername", "meternumber", "gateway_time"]

VOLTAGE_COLUMNS: list[str] = [f"phase_{p}_voltage" for p in PHASES]
CURRENT_COLUMNS: list[str] = [f"phase_{p}_current" for p in PHASES]
VOLTAGE_ANGLE_COLUMNS: list[str] = [f"phase_{p}_voltage_angle" for p in PHASES]
CURRENT_ANGLE_COLUMNS: list[str] = [f"phase_{p}_current_angle" for p in PHASES]
ANGLE_COLUMNS: list[str] = VOLTAGE_ANGLE_COLUMNS + CURRENT_ANGLE_COLUMNS

DIAG_COUNT_COLUMNS: list[str] = [
    "diag1_polarity_cross_phase_reverse_energy_flow_count",
    "diag2_voltage_imbalance_count",
    "diag3_inactive_phase_current_count",
    "diag4_phase_angle_alert_count",
    "diag5_high_distortion_phase_a_count",
    "diag5_high_distortion_phase_b_count",
    "diag5_high_distortion_phase_c_count",
    "diag5_high_distortion_all_phases_count",
    "diag6_phase_a_under_voltage_count",
    "diag7_phase_a_over_voltage_count",
    "diag8_high_neutral_current_count",
]

DIAG_FLAG_COLUMNS: list[str] = [
    "diag1_polarity_cross_phase_reverse_energy_flow_flag",
    "diag2_voltage_imbalance_flag",
    "diag3_inactive_phase_current_flag",
    "diag4_phase_angle_alert_flag",
    "diag5_high_distortion_flag",
    "diag6_phase_a_under_voltage_flag",
    "diag7_phase_a_over_voltage_flag",
    "diag8_high_neutral_current_flag",
]

# Plain-language condition behind each flag, for ticket text and SOP queries.
# These are DESCRIPTIONS, not codes: backend/faults/constants.py FAULT_QUERY_TERMS
# exists because a bare code retrieves the wrong SOP.
DIAG_CONDITIONS: dict[str, str] = {
    "diag1_polarity_cross_phase_reverse_energy_flow_flag": (
        "reverse energy flow, crossed phase wiring or reversed current transformer polarity"
    ),
    "diag2_voltage_imbalance_flag": "phase voltage imbalance between the three phases",
    "diag3_inactive_phase_current_flag": (
        "loss of current on one phase, open conductor or blown fuse"
    ),
    "diag4_phase_angle_alert_flag": "phase angle displacement outside the expected range",
    "diag5_high_distortion_flag": "high harmonic distortion on the voltage or current waveform",
    "diag6_phase_a_under_voltage_flag": "sustained under voltage on phase A",
    "diag7_phase_a_over_voltage_flag": "sustained over voltage on phase A",
    "diag8_high_neutral_current_flag": "high neutral current, unbalanced load or neutral fault",
}

DEMAND_REGISTER_COLUMNS: list[str] = [
    f"demand_register_{i}_{kind}_demand"
    for kind in ("previous_int", "momentary")
    for i in range(1, 6)
]

# (fundamental+harmonics, fundamental only, derived harmonic-content name).
# 15 pairs: subtracting them isolates the harmonic content of every demand and
# voltage/current quantity the meter reports. Free features, already in the file.
FUND_PAIRS: list[tuple[str, str, str]] = [
    (f"{stem}_fund_harmonics", f"{stem}_fund_only", f"harm_{stem}")
    for stem in (
        [f"phase_{p}_kw_demand" for p in PHASES]
        + [f"phase_{p}_kvar_demand" for p in PHASES]
        + [f"phase_{p}_voltage_line_to_neutral" for p in PHASES]
        + ["voltage_line_a_to_line_c", "voltage_line_c_to_line_b", "voltage_line_b_to_line_a"]
        + [f"phase_{p}_current" for p in PHASES]
    )
]

THD_COLUMNS: list[str] = (
    [f"phase_{p}_current_total_harmonic_distortion" for p in PHASES]
    + [f"phase_{p}_voltage_total_harmonic_distortion" for p in PHASES]
    + [f"phase_{p}_total_demand_distortion" for p in PHASES]
)

# Columns that are, by construction, the inputs the meter thresholds in order to
# RAISE each flag. Predicting a flag from these is reverse-engineering the
# meter's configuration, not discovering a fault signature —
# scripts/analyze_pq.py reports importance both with and without them for
# exactly this reason.
DIAG_DEFINITIONAL_COLUMNS: dict[str, list[str]] = {
    "diag1_polarity_cross_phase_reverse_energy_flow_flag": (
        ANGLE_COLUMNS
        + ["power_factor", "distortion_power_factor"]
        + [f"phase_{p}_kw_demand_fund_only" for p in PHASES]
    ),
    "diag2_voltage_imbalance_flag": VOLTAGE_COLUMNS + ["vunb_pct", "v0_v1", "v2_v1"],
    "diag3_inactive_phase_current_flag": CURRENT_COLUMNS + ["i0_i1", "i2_i1", "iunb_pct"],
    "diag4_phase_angle_alert_flag": ANGLE_COLUMNS + ["v2_v1", "i2_i1"],
    "diag5_high_distortion_flag": (
        THD_COLUMNS
        + ["distortion_power_factor", "total_register_distortion_power_factor"]
        + [f"phase_{p}_register_distortion_power_factor" for p in PHASES]
        + [f"phase_{p}_distortion_kva_demand" for p in PHASES]
        + [name for _, _, name in FUND_PAIRS]
    ),
    "diag6_phase_a_under_voltage_flag": [
        "phase_a_voltage",
        "phase_a_voltage_line_to_neutral_fund_only",
        "phase_a_voltage_line_to_neutral_fund_harmonics",
        "v_min_pu",
        "phase_a_voltage_pu",
    ],
    "diag7_phase_a_over_voltage_flag": [
        "phase_a_voltage",
        "phase_a_voltage_line_to_neutral_fund_only",
        "phase_a_voltage_line_to_neutral_fund_harmonics",
        "v_max_pu",
        "phase_a_voltage_pu",
    ],
    "diag8_high_neutral_current_flag": (
        ["imputed_neutral_current", "neutral_current_calc", "i0_mag", "i0_i1"] + CURRENT_COLUMNS
    ),
}

# Derived columns this module adds. Named here so pq_feature_columns() and the
# analysis script agree on what is measured and what is computed.
DERIVED_SEQUENCE_COLUMNS: list[str] = [
    "v0_mag",
    "v1_mag",
    "v2_mag",
    "v0_v1",
    "v2_v1",
    "i0_mag",
    "i1_mag",
    "i2_mag",
    "i0_i1",
    "i2_i1",
    "vunb_pct",
    "iunb_pct",
    "neutral_current_calc",
    "neutral_residual",
    "v_min_pu",
    "v_max_pu",
    "phase_a_voltage_pu",
]


# --------------------------------------------------------------------------
# every assumption the header cannot settle
# --------------------------------------------------------------------------


@dataclass
class PQConfig:
    """
    The assumptions this loader runs on. EDIT THIS when you get data access.

    Each field says what it affects and how to verify it. Until a field is
    confirmed, treat every column derived from it as provisional — the point of
    collecting them here is that confirming one value fixes the whole pipeline,
    rather than you having to hunt assumptions through function bodies.
    """

    # --- electrical basics -------------------------------------------------
    nominal_hz: float = 60.0
    """
    System frequency. EVIDENCE: the companion event log states sag/swell
    durations in BOTH cycles and minutes, which makes each line its own
    cross-check. On two independent durations, cycles / 60 matched the printed
    minutes to the second; dividing by 50 would have been out by a fifth in
    both. So the firmware's conversion is 60 Hz.

    CAVEAT: that conversion is done by the METER FIRMWARE, so strictly it proves
    the firmware assumes 60 Hz, not that the grid does. Jamaica's grid is
    commonly cited as 50 Hz, which would make the log's minute figures wrong
    rather than the frequency. VERIFY against the `frequency` column, which
    settles it directly and is what validate_ranges() checks.

    Affects: the frequency-deviation range check only — no sequence maths
    depends on it.
    """

    nominal_voltage_ln: float = 240.0
    """
    Nominal line-to-neutral voltage in the same unit as `phase_a_voltage`.
    EVIDENCE: swell lines in the event log print per-phase RMS maxima, and on
    every one of them all three phases sat just above 240 V — so the meter
    reports roughly 240 V per phase, not the ~110 V of residential service.
    This is a direct measurement, not a firmware-derived figure, so it is
    firmer than the frequency above.

    VERIFY: the median of `phase_a_voltage`. If it is in the thousands the meter
    reports primary volts and this must change again. Affects: every *_pu
    column, and nothing else.
    """

    angle_unit: str = "degrees"
    """
    'degrees' or 'radians'. VERIFY: `check_angle_convention()`, or simply look at
    the angle range — values spanning +/-180 are degrees, values confined within
    +/-6.3 are radians. Affects: ALL sequence columns.
    """

    angle_sign: int = 1
    """
    +1 if the reported angle is the phasor argument directly; -1 if the meter
    reports lag as a positive number (a common revenue-meter convention, which
    is the negative of the argument). VERIFY: `check_angle_convention()` — a
    wrong sign swaps I1 and I2, so i2_i1 reads ~1.0 on a healthy balanced feeder
    instead of ~0. Affects: ALL sequence columns.
    """

    angle_is_relative_to_phase_a_voltage: bool = False
    """
    True if every angle is measured against phase A voltage (so
    `phase_a_voltage_angle` is identically 0). VERIFY: if that column is all
    zeros, set this True. Affects: nothing numerically — the sequence transform
    is rotation-invariant in magnitude — but it tells you whether cross-meter
    angle comparison is meaningful, which matters for locating a fault.
    """

    # --- interval semantics ------------------------------------------------
    diag_counts_are_cumulative: bool = True
    """
    True if `diag*_count` are lifetime registers since the last meter reset (so
    you must diff them), False if each row already holds that interval's count.
    VERIFY: sort one meter by time and check whether the counts are monotonically
    non-decreasing. Affects: `diag_increments()` — getting this wrong turns a
    single event into a count that grows forever, which looks like a worsening
    fault.
    """

    subinterval_seconds: int | None = None
    """
    Length of one demand subinterval, if known. VERIFY: the modal difference
    between consecutive `gateway_time` values for one meter, cross-checked
    against `time_remaining_in_subinterval`. Affects: resampling and the gap
    report only. None means 'infer from the data'.
    """

    timestamp_is_arrival: bool = True
    """
    True if `gateway_time` is when the head-end RECEIVED the read, not when the
    meter closed the interval. The column name says gateway, so this is the
    default. VERIFY: ask the data owner, or look for jitter/bunching in the
    per-meter deltas. Affects: any cross-meter alignment — if True you cannot
    assume two meters' rows with the same timestamp describe the same instant,
    which rules out comparing phase angles between meters to locate a fault.
    """

    # --- guards ------------------------------------------------------------
    low_current_floor: float = 1.0
    """
    Below this positive-sequence current, sequence RATIOS are noise over noise
    and are forced to 0. Mirrors FeatureExtractor.low_current_floor and the
    testbed generator's own guard, so the two paths treat a dead phase alike.
    VERIFY: the 5th percentile of `phase_a_current`.
    """

    strict_columns: bool = False
    """
    True raises if the CSV's columns differ from data/power_lab/power_quality_header.csv.
    False (default) warns and carries on, so a firmware change that adds a column
    does not stop the analysis.
    """

    drop_columns: list[str] = field(default_factory=lambda: ["time_remaining_in_subinterval"])
    """
    Columns excluded from the model-feature list. `time_remaining_in_subinterval`
    is a clock artifact of when the read was taken, not a property of the
    network: leaving it in lets a model learn the polling schedule.
    """


DEFAULT_CONFIG = PQConfig()


# --------------------------------------------------------------------------
# read + normalize
# --------------------------------------------------------------------------


def expected_columns() -> list[str]:
    """The delivered header's column names, normalized (whitespace stripped)."""
    if not HEADER_REFERENCE.exists():
        return []
    raw = HEADER_REFERENCE.read_text(encoding="utf-8-sig").splitlines()[0]
    return [c.strip() for c in raw.split(",")]


def read_pq_csv(csv_path: str | Path, config: PQConfig | None = None) -> pd.DataFrame:
    """
    Read the export with the quirks of this particular file handled.

    Three things that bite otherwise:
      - 94 of the 98 header names carry a LEADING SPACE, so without
        skipinitialspace every lookup but the first four raises KeyError.
      - `meternumber` must stay a string. Pandas reads it as int64 and eats
        leading zeros, which silently merges or splits meter identities.
      - `gateway_time` needs to be tz-aware UTC to join against ticket times.
    """
    cfg = config or DEFAULT_CONFIG
    df = pd.read_csv(
        csv_path,
        skipinitialspace=True,
        dtype={"feedername": "string", "meternumber": "string"},
    )
    df.columns = [str(c).strip() for c in df.columns]

    expected = set(expected_columns())
    if expected:
        missing = sorted(expected - set(df.columns))
        extra = sorted(set(df.columns) - expected)
        if missing or extra:
            msg = (
                "column drift vs data/power_lab/power_quality_header.csv: "
                f"missing={missing} extra={extra}"
            )
            if cfg.strict_columns:
                raise ValueError(msg)
            warnings.warn(msg, stacklevel=2)

    if "gateway_time" in df.columns:
        df["gateway_time"] = pd.to_datetime(df["gateway_time"], errors="coerce", utc=True)

    for c in df.columns:
        if c not in IDENTITY_COLUMNS:
            df[c] = pd.to_numeric(df[c], errors="coerce")

    return df


# --------------------------------------------------------------------------
# derivations
# --------------------------------------------------------------------------


def _to_radians(angles: pd.Series, config: PQConfig) -> np.ndarray:
    if config.angle_unit == "degrees":
        rad = np.deg2rad(angles.astype("float64").to_numpy())
    elif config.angle_unit == "radians":
        rad = angles.astype("float64").to_numpy()
    else:
        raise ValueError(
            f"PQConfig.angle_unit must be 'degrees' or 'radians', got {config.angle_unit!r}"
        )
    return rad * config.angle_sign


def phasors(
    df: pd.DataFrame, quantity: str, config: PQConfig | None = None
) -> dict[str, np.ndarray]:
    """
    Build complex phasors for 'voltage' or 'current' from the magnitude/angle pairs.

    This is the step the testbed path has to spend a 1-cycle DFT on
    (FeatureExtractor._phasors). The meter already did it: a magnitude and an
    angle per phase IS a phasor, which is the one reason these rows can yield
    sequence components at all, where a scalar SCADA reading never could.
    """
    cfg = config or DEFAULT_CONFIG
    out: dict[str, np.ndarray] = {}
    for p in PHASES:
        mag = df[f"phase_{p}_{quantity}"].astype("float64").to_numpy()
        ang = _to_radians(df[f"phase_{p}_{quantity}_angle"], cfg)
        out[p] = mag * np.exp(1j * ang)
    return out


def sequence_components(
    pa: np.ndarray, pb: np.ndarray, pc: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Fortescue transform, vectorized: 3-phase phasors -> (X0, X1, X2)."""
    x0 = (pa + pb + pc) / 3.0
    x1 = (pa + _A * pb + _A * _A * pc) / 3.0
    x2 = (pa + _A * _A * pb + _A * pc) / 3.0
    return x0, x1, x2


def _nema_unbalance(a: np.ndarray, b: np.ndarray, c: np.ndarray) -> np.ndarray:
    """NEMA percent unbalance: max deviation from the mean, over the mean."""
    avg = (a + b + c) / 3.0
    dev = np.maximum(np.maximum(np.abs(a - avg), np.abs(b - avg)), np.abs(c - avg))
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(avg > 1e-9, dev / avg * 100.0, 0.0)


def derive_sequence(df: pd.DataFrame, config: PQConfig | None = None) -> pd.DataFrame:
    """
    Add the symmetrical-component and unbalance columns.

    These are the columns that make this export comparable to the testbed at
    all: i0_i1 and i2_i1 are two of the six families the fault detector trains
    on (ml/test_bed_models/fault_detector.FEATURE_FAMILIES), and they are the two that respond
    to unbalanced faults, which are the majority of what happens on a feeder.
    """
    cfg = config or DEFAULT_CONFIG
    out = df.copy()

    v = phasors(df, "voltage", cfg)
    i = phasors(df, "current", cfg)

    v0, v1, v2 = sequence_components(v["a"], v["b"], v["c"])
    i0, i1, i2 = sequence_components(i["a"], i["b"], i["c"])

    out["v0_mag"], out["v1_mag"], out["v2_mag"] = np.abs(v0), np.abs(v1), np.abs(v2)
    out["i0_mag"], out["i1_mag"], out["i2_mag"] = np.abs(i0), np.abs(i1), np.abs(i2)

    v1m = out["v1_mag"].to_numpy()
    i1m = out["i1_mag"].to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        out["v0_v1"] = np.where(v1m > 1e-9, out["v0_mag"].to_numpy() / v1m, 0.0)
        out["v2_v1"] = np.where(v1m > 1e-9, out["v2_mag"].to_numpy() / v1m, 0.0)
        i0i1 = np.where(i1m > 1e-9, out["i0_mag"].to_numpy() / i1m, 0.0)
        i2i1 = np.where(i1m > 1e-9, out["i2_mag"].to_numpy() / i1m, 0.0)

    # Low-current guard: on a near-dead phase the ratios are noise over noise.
    dead = i1m < cfg.low_current_floor
    out["i0_i1"] = np.where(dead, 0.0, i0i1)
    out["i2_i1"] = np.where(dead, 0.0, i2i1)

    va = df["phase_a_voltage"].astype("float64").to_numpy()
    vb = df["phase_b_voltage"].astype("float64").to_numpy()
    vc = df["phase_c_voltage"].astype("float64").to_numpy()
    ia = df["phase_a_current"].astype("float64").to_numpy()
    ib = df["phase_b_current"].astype("float64").to_numpy()
    ic = df["phase_c_current"].astype("float64").to_numpy()

    out["vunb_pct"] = _nema_unbalance(va, vb, vc)
    out["iunb_pct"] = _nema_unbalance(ia, ib, ic)

    # The meter's imputed_neutral_current should equal |Ia+Ib+Ic| = 3|I0|.
    # Keeping both lets check_angle_convention() compare them.
    out["neutral_current_calc"] = 3.0 * out["i0_mag"]
    if "imputed_neutral_current" in df.columns:
        out["neutral_residual"] = out["neutral_current_calc"] - df["imputed_neutral_current"]
    else:
        out["neutral_residual"] = np.nan

    base = cfg.nominal_voltage_ln
    out["phase_a_voltage_pu"] = va / base
    out["v_min_pu"] = np.minimum(np.minimum(va, vb), vc) / base
    out["v_max_pu"] = np.maximum(np.maximum(va, vb), vc) / base

    # Never hand inf/nan downstream — docs/System_Architecture.md section 11
    # records the corruption that biased the testbed when we did.
    for c in DERIVED_SEQUENCE_COLUMNS:
        if c in out.columns:
            out[c] = pd.to_numeric(out[c], errors="coerce").replace([np.inf, -np.inf], np.nan)
    return out


def derive_harmonics(df: pd.DataFrame) -> pd.DataFrame:
    """
    Add harmonic content for each of the 15 fundamental/with-harmonics pairs.

    harmonic = (fundamental + harmonics) - (fundamental only). The meter gives
    both halves of every demand, voltage and current quantity, so the harmonic
    component costs one subtraction and is not otherwise in the file.
    """
    out = df.copy()
    for with_harm, fund_only, name in FUND_PAIRS:
        if with_harm in out.columns and fund_only in out.columns:
            out[name] = out[with_harm].astype("float64") - out[fund_only].astype("float64")
    return out


def _ensure_datetime(df: pd.DataFrame) -> pd.DataFrame:
    """
    Guarantee `gateway_time` is tz-aware datetime, coercing if it is not.

    read_pq_csv parses it, but a frame built in memory (synthesize_pq_frame, or
    anything read by another route) can still hold ISO strings. Both the
    differencing helpers below subtract timestamps, and subtracting strings
    raises a TypeError deep inside pandas that reads as a pandas bug rather than
    an unparsed column. Coerce once, here.
    """
    if "gateway_time" not in df.columns:
        return df
    if isinstance(df["gateway_time"].dtype, pd.DatetimeTZDtype):
        return df
    out = df.copy()
    out["gateway_time"] = pd.to_datetime(out["gateway_time"], errors="coerce", utc=True)
    return out


def diag_increments(df: pd.DataFrame, config: PQConfig | None = None) -> pd.DataFrame:
    """
    Turn the cumulative diag registers into per-interval increments.

    Adds `<col>_delta` for each diag count. Per (feedername, meternumber),
    sorted by time, differenced. A negative difference means the register rolled
    over or the meter was reset, not that the condition un-happened, so those are
    clamped to 0 and reported.

    If PQConfig.diag_counts_are_cumulative is False the counts are already
    per-interval and are copied through unchanged.
    """
    cfg = config or DEFAULT_CONFIG
    out = _ensure_datetime(df)
    present = [c for c in DIAG_COUNT_COLUMNS if c in out.columns]
    if not present:
        return out

    if not cfg.diag_counts_are_cumulative:
        for c in present:
            out[f"{c}_delta"] = out[c]
        return out

    keys = [c for c in ("feedername", "meternumber") if c in out.columns]
    sort_cols = keys + (["gateway_time"] if "gateway_time" in out.columns else [])
    if sort_cols:
        out = out.sort_values(sort_cols).reset_index(drop=True)

    diffs = out.groupby(keys, dropna=False)[present].diff() if keys else out[present].diff()
    resets = 0
    for c in present:
        d = diffs[c]
        resets += int((d < 0).sum())
        # The first row of each meter has no predecessor: 0, not NaN, so a
        # downstream trigger does not fire on a missing value.
        out[f"{c}_delta"] = d.clip(lower=0).fillna(0.0)
    if resets:
        warnings.warn(
            f"{resets} negative diag-count differences clamped to 0 (register reset or "
            "rollover). If this is a large fraction of rows, "
            "PQConfig.diag_counts_are_cumulative is probably wrong.",
            stacklevel=2,
        )
    return out


def active_diags(df: pd.DataFrame) -> pd.Series:
    """
    One row -> the list of plain-language conditions currently flagged.

    This is the trigger payload. MAFD is detection-as-trigger
    (docs/AGENT_ARCHITECTURE.md): the coordinator does not run detection, it
    diagnoses whatever fired. A diag flag going 0->1 is already a detector, so
    this alone gives a real-data path to a FaultTicket with no model in it.
    """
    present = [c for c in DIAG_FLAG_COLUMNS if c in df.columns]
    if not present:
        return pd.Series([[] for _ in range(len(df))], index=df.index, dtype="object")
    flags = df[present].fillna(0).astype("float64") > 0
    values = flags.to_numpy()
    return pd.Series(
        [[DIAG_CONDITIONS[c] for c, on in zip(present, row, strict=True) if on] for row in values],
        index=df.index,
        dtype="object",
    )


# --------------------------------------------------------------------------
# the one check to run first against real data
# --------------------------------------------------------------------------


def check_angle_convention(df: pd.DataFrame, config: PQConfig | None = None) -> dict:
    """
    Is PQConfig's angle convention right? Validate it against the meter itself.

    TWO criteria, because neither settles it alone.

    1. NEUTRAL RESIDUAL settles degrees vs radians. `imputed_neutral_current` is
       the meter's own |Ia + Ib + Ic|, and we can recompute it from the
       magnitude/angle pairs; if they agree, the angle scale is right.

       It cannot settle the SIGN. Negating every angle conjugates every phasor,
       and |I0| = |conj(I0)|, so a flipped sign leaves the neutral residual
       exactly unchanged. Checking only this would silently bless a sign error.

    2. MEDIAN I2/I1 settles the sign. Under conjugation I1 and I2 swap
       (conj(I1) is the I2 of the conjugated set), so a flipped sign makes a
       healthy balanced feeder report a NEGATIVE-sequence ratio near 1 and a
       positive-sequence current near zero. Since a real feeder is balanced most
       of the time, the convention whose median i2_i1 is small is the right one.

    So: pick the candidates with the lowest neutral residual, then among those
    the one with the smaller median i2_i1.

    A genuinely ACB-rotated feeder is indistinguishable from a flipped sign by
    this test — and the remedy is the same either way, so that does not matter
    here. What would matter is both at once; if the recommendation looks wrong,
    check the feeder's phase rotation with the data owner.

    Returns the per-candidate scores plus a recommendation. Needs real rows; on
    synthetic data it only confirms self-consistency.
    """
    cfg = config or DEFAULT_CONFIG
    if "imputed_neutral_current" not in df.columns:
        return {"status": "no imputed_neutral_current column to check against"}

    reported = df["imputed_neutral_current"].astype("float64").to_numpy()
    scores: dict[str, dict[str, float]] = {}
    for unit in ("degrees", "radians"):
        for sign in (1, -1):
            trial = PQConfig(angle_unit=unit, angle_sign=sign)
            i = phasors(df, "current", trial)
            i0, i1, i2 = sequence_components(i["a"], i["b"], i["c"])

            calc = 3.0 * np.abs(i0)
            denom = np.where(np.abs(reported) > 1e-6, np.abs(reported), np.nan)
            with np.errstate(divide="ignore", invalid="ignore"):
                rel = np.abs(calc - reported) / denom
                ratio = np.where(np.abs(i1) > 1e-9, np.abs(i2) / np.abs(i1), np.nan)
            finite_rel = rel[np.isfinite(rel)]
            finite_ratio = ratio[np.isfinite(ratio)]
            scores[f"{unit}/sign{sign:+d}"] = {
                "neutral_rel_error": float(np.median(finite_rel)) if finite_rel.size else math.inf,
                "median_i2_i1": (float(np.median(finite_ratio)) if finite_ratio.size else math.inf),
            }

    best_neutral = min(s["neutral_rel_error"] for s in scores.values())
    # Anything within a whisker of the best neutral fit is a tie on criterion 1.
    tol = max(best_neutral * 1.05, best_neutral + 1e-9)
    tied = [k for k, s in scores.items() if s["neutral_rel_error"] <= tol]
    best = min(tied, key=lambda k: scores[k]["median_i2_i1"])

    best_unit, best_sign = best.split("/")
    current = f"{cfg.angle_unit}/sign{cfg.angle_sign:+d}"
    chosen = scores[best]
    return {
        "scores": scores,
        "best": best,
        "decided_sign_by": "median i2_i1" if len(tied) > 1 else "neutral residual alone",
        "current_config": current,
        "config_is_best": best == current,
        "recommendation": (
            f"PQConfig looks right ({current}): neutral residual "
            f"{chosen['neutral_rel_error']:.2e}, median i2_i1 {chosen['median_i2_i1']:.3f}."
            if best == current
            else (
                f"change it: PQConfig(angle_unit='{best_unit}', "
                f"angle_sign={best_sign.replace('sign', '')}) — neutral residual "
                f"{chosen['neutral_rel_error']:.2e} and median i2_i1 "
                f"{chosen['median_i2_i1']:.3f}, against "
                f"{scores.get(current, {}).get('median_i2_i1', float('nan')):.3f} now."
            )
        ),
    }


def validate_ranges(df: pd.DataFrame, config: PQConfig | None = None) -> list[str]:
    """
    Sanity checks that catch a wrong assumption before it reaches a model.

    Each finding names the PQConfig field to change. Physically impossible values
    (|PF| > 1, negative magnitudes) point at a unit or scaling problem;
    out-of-band frequency or voltage points at nominal_hz / nominal_voltage_ln.
    """
    cfg = config or DEFAULT_CONFIG
    findings: list[str] = []

    for col in VOLTAGE_COLUMNS + CURRENT_COLUMNS:
        if col in df.columns and (df[col] < 0).any():
            findings.append(f"{col}: negative magnitudes present — is this a signed quantity?")

    for col in (
        "power_factor",
        "distortion_power_factor",
        "total_register_distortion_power_factor",
    ):
        if col in df.columns and (df[col].abs() > 1.0 + 1e-6).any():
            findings.append(f"{col}: values outside [-1, 1] — probably a percent, not a ratio.")

    if "frequency" in df.columns and df["frequency"].notna().any():
        med = float(df["frequency"].median())
        if abs(med - cfg.nominal_hz) > 1.0:
            findings.append(
                f"frequency median {med:.2f} Hz but PQConfig.nominal_hz={cfg.nominal_hz} "
                "— set nominal_hz to match."
            )

    present_angles = [c for c in ANGLE_COLUMNS if c in df.columns]
    if present_angles:
        amax = float(df[present_angles].abs().max().max())
        if cfg.angle_unit == "degrees" and amax <= 2 * math.pi + 1e-6:
            findings.append(
                f"all angles within +/-{amax:.2f} but PQConfig.angle_unit='degrees' "
                "— these look like RADIANS."
            )
        if cfg.angle_unit == "radians" and amax > 2 * math.pi + 1e-6:
            findings.append(
                f"angles reach {amax:.1f} but PQConfig.angle_unit='radians' "
                "— these look like DEGREES."
            )

    if "phase_a_voltage_angle" in df.columns:
        col = df["phase_a_voltage_angle"].dropna()
        if len(col) and bool((col.abs() < 1e-9).all()):
            if not cfg.angle_is_relative_to_phase_a_voltage:
                findings.append(
                    "phase_a_voltage_angle is identically 0 — angles are relative to phase A "
                    "voltage; set PQConfig(angle_is_relative_to_phase_a_voltage=True). "
                    "Cross-meter angle comparison is then meaningless."
                )

    if "phase_a_voltage" in df.columns and df["phase_a_voltage"].notna().any():
        med = float(df["phase_a_voltage"].median())
        if med > 0 and not 0.5 <= med / cfg.nominal_voltage_ln <= 1.5:
            findings.append(
                f"phase_a_voltage median {med:.1f} vs PQConfig.nominal_voltage_ln="
                f"{cfg.nominal_voltage_ln} — per-unit columns are wrong; set "
                f"nominal_voltage_ln to about {med:.0f}."
            )

    present_counts = [c for c in DIAG_COUNT_COLUMNS if c in df.columns]
    keys = [c for c in ("feedername", "meternumber") if c in df.columns]
    if present_counts and keys and "gateway_time" in df.columns and len(df) > 1:
        s = _ensure_datetime(df).sort_values(keys + ["gateway_time"])
        d = s.groupby(keys, dropna=False)[present_counts].diff()
        neg = int((d < 0).sum().sum())
        total = int(d.notna().sum().sum())
        if total and neg / total > 0.1:
            findings.append(
                f"{neg}/{total} diag-count differences are negative — the counts are probably "
                "NOT cumulative; set PQConfig(diag_counts_are_cumulative=False)."
            )
    return findings


def interval_report(df: pd.DataFrame, config: PQConfig | None = None) -> dict:
    """
    What cadence is this data actually on, and how complete is it?

    Detection latency is bounded by the interval length, so this is the number
    that decides what the PQ path can and cannot be used for. Reports the modal
    per-meter spacing (the de-facto subinterval), the span, and the gap count.
    """
    cfg = config or DEFAULT_CONFIG
    df = _ensure_datetime(df)
    if "gateway_time" not in df.columns or df["gateway_time"].isna().all():
        return {"status": "no usable gateway_time"}
    keys = [c for c in ("feedername", "meternumber") if c in df.columns]
    s = df.sort_values(keys + ["gateway_time"]) if keys else df.sort_values("gateway_time")
    deltas = (
        s.groupby(keys, dropna=False)["gateway_time"].diff() if keys else s["gateway_time"].diff()
    )
    secs = deltas.dt.total_seconds().dropna()
    if secs.empty:
        return {"status": "only one row per meter — cannot infer an interval"}
    modal = float(secs.mode().iloc[0])
    return {
        "modal_interval_seconds": modal,
        "configured_subinterval_seconds": cfg.subinterval_seconds,
        "median_interval_seconds": float(secs.median()),
        "span": f"{df['gateway_time'].min()} .. {df['gateway_time'].max()}",
        "gaps_over_2x_modal": int((secs > 2 * modal).sum()),
        "rows_per_meter": (
            float(df.groupby(keys, dropna=False).size().mean()) if keys else float(len(df))
        ),
        "note": (
            "gateway_time is treated as ARRIVAL time (PQConfig.timestamp_is_arrival): "
            "do not compare phase angles across meters on it."
            if cfg.timestamp_is_arrival
            else "gateway_time is treated as measurement time."
        ),
    }


# --------------------------------------------------------------------------
# the top-level loader
# --------------------------------------------------------------------------


def load_pq(
    csv_path: str | Path,
    config: PQConfig | None = None,
    *,
    derive: bool = True,
    verbose: bool = True,
) -> tuple[pd.DataFrame, list[str]]:
    """
    Load a Power Lab PQ export into (df, feature_cols).

    Mirrors scripts/load_testbed.py's contract — a frame plus the column list, so
    training and inference cannot disagree about what the inputs were — minus the
    target, because this export has no fault labels.

    Returns:
        df            normalized + derived frame, one row per meter-interval
        feature_cols  numeric columns a model may train on (see pq_feature_columns)
    """
    cfg = config or DEFAULT_CONFIG
    df = read_pq_csv(csv_path, cfg)
    if derive:
        df = derive_sequence(df, cfg)
        df = derive_harmonics(df)
        df = diag_increments(df, cfg)

    cols = pq_feature_columns(df, cfg)
    if verbose:
        meters = df["meternumber"].nunique() if "meternumber" in df.columns else 0
        feeders = df["feedername"].nunique() if "feedername" in df.columns else 0
        print(
            f"[load_pq] {len(df)} rows, {meters} meters, {feeders} feeders, "
            f"{len(cols)} feature columns"
        )
        for finding in validate_ranges(df, cfg):
            print(f"[load_pq] CHECK: {finding}")
    return df, cols


def pq_feature_columns(df: pd.DataFrame, config: PQConfig | None = None) -> list[str]:
    """
    Numeric columns a model may train on.

    Excludes identity, the diag flags and counts (those are TARGETS / triggers,
    not inputs — training on them is leakage), and PQConfig.drop_columns.
    """
    cfg = config or DEFAULT_CONFIG
    excluded = (
        set(IDENTITY_COLUMNS)
        | set(DIAG_FLAG_COLUMNS)
        | set(DIAG_COUNT_COLUMNS)
        | {f"{c}_delta" for c in DIAG_COUNT_COLUMNS}
        | set(cfg.drop_columns)
        | {"active_diags"}
    )
    return [c for c in df.columns if c not in excluded and pd.api.types.is_numeric_dtype(df[c])]


# --------------------------------------------------------------------------
# synthetic rows, so the pipeline can be exercised before data access
# --------------------------------------------------------------------------


def synthesize_pq_frame(
    n_rows: int = 2000,
    n_meters: int = 6,
    seed: int = 42,
    config: PQConfig | None = None,
) -> pd.DataFrame:
    """
    Generate a frame in the delivered 98-column schema. FOR PLUMBING ONLY.

    This exists so load_pq, the range checks and scripts/analyze_pq.py can be
    run, tested and reviewed before anyone has data access. It is NOT a model of
    a Jamaican feeder and nothing should ever be trained on it for real: the
    correlations in it are the ones this function was written to contain, so any
    "finding" from it is circular. data/synthetic was deleted from this repo for
    exactly that reason (CLAUDE.md), and this must not become its replacement.

    What it does guarantee is internal consistency: imputed_neutral_current is a
    true |Ia+Ib+Ic| computed from the phasors, so check_angle_convention() has
    something real to find, and the diag flags are genuine threshold functions of
    the continuous columns, so the leakage the analysis script reports is the
    same KIND of leakage the real flags will have.
    """
    cfg = config or DEFAULT_CONFIG
    rng = np.random.default_rng(seed)
    base_v = cfg.nominal_voltage_ln

    rows: list[dict] = []
    start = pd.Timestamp("2026-01-01", tz="UTC")
    interval = pd.Timedelta(seconds=cfg.subinterval_seconds or 900)
    counters: dict[tuple[str, str], dict[str, int]] = {}
    line_stems = [
        "voltage_line_a_to_line_c",
        "voltage_line_c_to_line_b",
        "voltage_line_b_to_line_a",
    ]

    for k in range(n_rows):
        meter = f"{10000 + (k % n_meters):08d}"
        feeder = f"FEEDER_{(k % n_meters) % 3 + 1:02d}"
        ctr = counters.setdefault((feeder, meter), dict.fromkeys(DIAG_COUNT_COLUMNS, 0))

        # Healthy baseline with load variation, then inject a condition sometimes.
        load = float(rng.uniform(20, 120))
        vmag = np.array([base_v, base_v, base_v]) * rng.normal(1.0, 0.012, 3)
        imag = np.array([load, load, load]) * rng.normal(1.0, 0.05, 3)
        vang = np.array([0.0, -120.0, 120.0]) + rng.normal(0, 0.4, 3)
        iang = vang - float(rng.uniform(10, 35)) + rng.normal(0, 0.8, 3)
        thd_i = np.abs(rng.normal(4.0, 1.5, 3))
        thd_v = np.abs(rng.normal(2.0, 0.8, 3))

        condition = rng.choice(
            [
                "healthy",
                "imbalance",
                "open_phase",
                "distortion",
                "undervolt",
                "overvolt",
                "reverse",
            ],
            p=[0.70, 0.06, 0.05, 0.08, 0.04, 0.04, 0.03],
        )
        if condition == "imbalance":
            vmag[1] *= rng.uniform(0.90, 0.95)
            imag[2] *= rng.uniform(1.15, 1.4)
        elif condition == "open_phase":
            imag[2] *= rng.uniform(0.0, 0.03)
        elif condition == "distortion":
            thd_i = np.abs(rng.normal(18.0, 5.0, 3))
            thd_v = np.abs(rng.normal(7.0, 2.0, 3))
        elif condition == "undervolt":
            vmag *= rng.uniform(0.86, 0.91)
        elif condition == "overvolt":
            vmag *= rng.uniform(1.08, 1.14)
        elif condition == "reverse":
            iang = iang + 180.0

        vph = vmag * np.exp(1j * np.deg2rad(vang))
        iph = imag * np.exp(1j * np.deg2rad(iang))
        neutral = float(abs(iph[0] + iph[1] + iph[2]))

        pf = float(np.clip(np.cos(np.deg2rad(float(np.mean(iang - vang)))), -1, 1))
        dpf = float(np.clip(pf / math.sqrt(1 + (float(np.mean(thd_i)) / 100) ** 2), -1, 1))
        kw = vmag * imag * pf / 1000.0
        kvar = vmag * imag * math.sqrt(max(0.0, 1 - pf**2)) / 1000.0
        kva = vmag * imag / 1000.0
        harm_scale = 1.0 + thd_i / 100.0
        vunb = float(np.max(np.abs(vmag - vmag.mean())) / vmag.mean() * 100.0)

        # Flags as THRESHOLD FUNCTIONS of the columns above — the same
        # definitional relationship the real meter's flags will have.
        flags = {
            "diag1_polarity_cross_phase_reverse_energy_flow_flag": int(pf < 0),
            "diag2_voltage_imbalance_flag": int(vunb > 2.0),
            "diag3_inactive_phase_current_flag": int(imag.min() < 1.0),
            "diag4_phase_angle_alert_flag": int(abs(float(np.mean(iang - vang)) + 22.5) > 45),
            "diag5_high_distortion_flag": int(float(np.max(thd_i)) > 10.0),
            "diag6_phase_a_under_voltage_flag": int(vmag[0] < 0.92 * base_v),
            "diag7_phase_a_over_voltage_flag": int(vmag[0] > 1.06 * base_v),
            "diag8_high_neutral_current_flag": int(neutral > 0.25 * float(imag.mean()) + 2),
        }
        bumps = {
            "diag1_polarity_cross_phase_reverse_energy_flow_count": flags[
                "diag1_polarity_cross_phase_reverse_energy_flow_flag"
            ],
            "diag2_voltage_imbalance_count": flags["diag2_voltage_imbalance_flag"],
            "diag3_inactive_phase_current_count": flags["diag3_inactive_phase_current_flag"],
            "diag4_phase_angle_alert_count": flags["diag4_phase_angle_alert_flag"],
            "diag5_high_distortion_phase_a_count": int(thd_i[0] > 10),
            "diag5_high_distortion_phase_b_count": int(thd_i[1] > 10),
            "diag5_high_distortion_phase_c_count": int(thd_i[2] > 10),
            "diag5_high_distortion_all_phases_count": int(bool(np.all(thd_i > 10))),
            "diag6_phase_a_under_voltage_count": flags["diag6_phase_a_under_voltage_flag"],
            "diag7_phase_a_over_voltage_count": flags["diag7_phase_a_over_voltage_flag"],
            "diag8_high_neutral_current_count": flags["diag8_high_neutral_current_flag"],
        }
        for c, b in bumps.items():
            ctr[c] += int(b)

        row: dict = {
            "feedername": feeder,
            "meternumber": meter,
            "gateway_time": (start + interval * (k // n_meters)).isoformat(),
            "distortion_power_factor": dpf,
            "power_factor": pf,
            "frequency": float(rng.normal(cfg.nominal_hz, 0.03)),
            "imputed_neutral_current": neutral,
            "time_remaining_in_subinterval": float(rng.integers(0, 900)),
            "total_register_distortion_power_factor": dpf,
        }
        for n, p in enumerate(PHASES):
            row[f"phase_{p}_voltage"] = float(vmag[n])
            row[f"phase_{p}_current"] = float(imag[n])
            row[f"phase_{p}_voltage_angle"] = float(vang[n])
            row[f"phase_{p}_current_angle"] = float(iang[n])
            row[f"phase_{p}_kw_demand_fund_only"] = float(kw[n])
            row[f"phase_{p}_kw_demand_fund_harmonics"] = float(kw[n] * harm_scale[n])
            row[f"phase_{p}_kvar_demand_fund_only"] = float(kvar[n])
            row[f"phase_{p}_kvar_demand_fund_harmonics"] = float(kvar[n] * harm_scale[n])
            row[f"phase_{p}_distortion_kva_demand"] = float(kva[n] * thd_i[n] / 100.0)
            row[f"phase_{p}_apparent_kva_demand"] = float(kva[n])
            row[f"phase_{p}_voltage_line_to_neutral_fund_only"] = float(vmag[n])
            row[f"phase_{p}_voltage_line_to_neutral_fund_harmonics"] = float(
                vmag[n] * (1 + thd_v[n] / 100.0)
            )
            row[f"phase_{p}_current_fund_only"] = float(imag[n])
            row[f"phase_{p}_current_fund_harmonics"] = float(imag[n] * harm_scale[n])
            row[f"phase_{p}_current_total_harmonic_distortion"] = float(thd_i[n])
            row[f"phase_{p}_voltage_total_harmonic_distortion"] = float(thd_v[n])
            row[f"phase_{p}_total_demand_distortion"] = float(thd_i[n] * 0.8)
            row[f"phase_{p}_register_distortion_power_factor"] = dpf

        vll = np.abs(np.array([vph[0] - vph[2], vph[2] - vph[1], vph[1] - vph[0]]))
        for n, stem in enumerate(line_stems):
            row[f"{stem}_fund_only"] = float(vll[n])
            row[f"{stem}_fund_harmonics"] = float(vll[n] * (1 + float(thd_v.mean()) / 100.0))
        for n in range(1, 6):
            row[f"demand_register_{n}_previous_int_demand"] = float(
                kw.sum() * rng.uniform(0.9, 1.1)
            )
            row[f"demand_register_{n}_momentary_demand"] = float(kw.sum() * rng.uniform(0.9, 1.1))

        row.update(flags)
        row.update({c: float(ctr[c]) for c in DIAG_COUNT_COLUMNS})
        rows.append(row)

    df = pd.DataFrame(rows)
    # Emit in the delivered column order so the schema check is exercised too.
    order = [c for c in expected_columns() if c in df.columns]
    rest = [c for c in df.columns if c not in order]
    return df[order + rest]


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Inspect a Power Lab PQ export (or synthetic stand-in).")
    ap.add_argument("--csv", help="Path to a Power Lab power-quality export")
    ap.add_argument("--synthetic", type=int, metavar="N", help="Use N synthetic rows instead")
    args = ap.parse_args()

    cfg = PQConfig()
    if args.csv:
        frame, feats = load_pq(args.csv, cfg)
    elif args.synthetic:
        raw = synthesize_pq_frame(args.synthetic, config=cfg)
        print(f"[synthetic] {len(raw)} rows in the delivered schema (PLUMBING ONLY)")
        frame = diag_increments(derive_harmonics(derive_sequence(raw, cfg)), cfg)
        feats = pq_feature_columns(frame, cfg)
    else:
        ap.error("pass --csv PATH or --synthetic N")

    print(f"\nfeature columns ({len(feats)}): {feats[:4]} ... {feats[-1]}")
    print("\nangle convention:", check_angle_convention(frame, cfg).get("recommendation"))
    print("\ninterval:", interval_report(frame, cfg))
    print("\nrange checks:")
    for finding in validate_ranges(frame, cfg) or ["(none)"]:
        print(" -", finding)
    diags = active_diags(frame)
    hit = diags[diags.map(len) > 0]
    print("\nactive diag conditions (first flagged row):")
    print(" ", hit.iloc[0] if len(hit) else "(no flags raised)")
