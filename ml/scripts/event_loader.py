"""
event_loader.py — Power Lab meter EVENT LOG -> condition intervals -> labels for the PQ rows.

THE TWO FILES, AND WHY THIS ONE EXISTS
    ml/pq_loader.py reads the interval export: a snapshot of every meter every
    few minutes, whether or not anything is wrong. Rich measurements, no labels.

    This module reads `meter_events-<from>-<to>.csv`: one line per EVENT, written
    only when something happens. Few measurements, but it says WHAT happened and
    WHEN.

    Together they are a supervised dataset. Diagnostics arrive as SET/CLEAR
    pairs, so every condition has a start and an end; `label_pq_rows()` marks
    each PQ row with the conditions that were open for that meter at that
    moment. That join is the point of this module.

WRITTEN FROM A SCREENSHOT
    No delivered header exists for this file and the data was not in hand. The
    format below was read off a screen-share, so the parsing is deliberately
    TOLERANT: an unrecognised event code is kept with family "unknown" rather
    than dropped, and every regex that fails leaves NaN rather than raising.
    `parse_report()` tells you what fraction of lines each pattern matched —
    run it first, and treat a low match rate as "my regex is wrong", not as
    "the data is sparse".

    Everything the screenshot could not settle is a field on `EventConfig`,
    the same arrangement as PQConfig.

THE SUBTLETY THAT MATTERS MOST
    Sag and swell events are logged at the END of the disturbance ("Detected end
    of voltage sag ... Duration: 18000 cycles"). The row's timestamp is
    therefore the END, and the start has to be back-calculated from the
    duration. Treating the timestamp as the start puts every sag in the wrong
    place — by up to 18 minutes for the saturated ones — and the labels it
    produces would be confidently, invisibly wrong.
"""

from __future__ import annotations

import re
import sys
import warnings
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

ROOT_DIR = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


RAW_COLUMNS = ["feedername", "meter_id", "timestamp", "event_code", "message"]

# Diagnostic number -> the flag column it corresponds to in the PQ export, so a
# label derived here lines up with the column pq_loader produces. diag5 is
# per-phase in the counters but single in the flag, which is why several codes
# can map to one column.
DIAG_TO_PQ_FLAG: dict[int, str] = {
    1: "diag1_polarity_cross_phase_reverse_energy_flow_flag",
    2: "diag2_voltage_imbalance_flag",
    3: "diag3_inactive_phase_current_flag",
    4: "diag4_phase_angle_alert_flag",
    5: "diag5_high_distortion_flag",
    6: "diag6_phase_a_under_voltage_flag",
    7: "diag7_phase_a_over_voltage_flag",
    8: "diag8_high_neutral_current_flag",
}

# Event codes seen in the sample, by family. Anything not here is family
# "unknown" and still parsed — see the module docstring.
OUTAGE_DOWN_CODES = {"LAST_GASP", "NIC_POWER_DOWN", "C1219_PRIMARY_POWER_DOWN"}
OUTAGE_UP_CODES = {
    "NIC_POWER_RESTORE",
    "NIC_POWER_RESTORE_LOG_ENTRY",
    "C1219_PRIMARY_POWER_UP",
}
SAG_CODES = {"KV2C_VOLTAGE_SAG"}
SWELL_CODES = {"KV2C_VOLTAGE_SWELL"}
HOUSEKEEPING_CODES = {"NIC_FIRST_TIME_SET_AFTER_BOOT"}

_DIAG_CODE = re.compile(r"(?:KV2C_)?DIAG(?P<n>\d)_(?P<action>SET|CLEAR)\b", re.IGNORECASE)

# --- message patterns -------------------------------------------------------
# Written against the sample lines; each is optional and leaves NaN on no match.
_RE_MAC = re.compile(r"\b((?:[0-9a-f]{2}:){5,7}[0-9a-f]{2})\b", re.IGNORECASE)
_RE_PHASE = re.compile(r"\bPhase\s+([ABC])\b(?!\s+\d)", re.IGNORECASE)
_RE_DURATION = re.compile(r"Duration:\s*(\d+)\s*cycles", re.IGNORECASE)
_RE_REBOOTS = re.compile(r"(?:Reboot Count|Number of reboots)[:=]\s*(\d+)", re.IGNORECASE)
_RE_RECEIVED = re.compile(r"Received(?:\s+Timestamp)?:\s*([0-9T:\-\.]+Z)", re.IGNORECASE)
_RE_NIC_TS = re.compile(r"NIC timestamp:\s*([0-9T:\-\.]+Z)", re.IGNORECASE)
_RE_FAIL = re.compile(r"Fail Reason:\s*(.+?)(?:,\s*LG_|$)", re.IGNORECASE)
# "Min RMS Voltage: Phase A 12.0 V, Phase B 48.0 V, Phase C 144.0 V"
_RE_RMS_V = re.compile(
    r"(Min|Max)\s+RMS\s+Voltage:\s*"
    r"Phase\s+A\s+([-\d.]+)\s*V,\s*Phase\s+B\s+([-\d.]+)\s*V,\s*Phase\s+C\s+([-\d.]+)\s*V",
    re.IGNORECASE,
)
_RE_RMS_I = re.compile(
    r"RMS\s+Current\s*\(at\s+(?:min|max)\s+voltage\):\s*"
    r"Phase\s+A\s+([-\d.]+)\s*A,\s*Phase\s+B\s+([-\d.]+)\s*A,\s*Phase\s+C\s+([-\d.]+)\s*A",
    re.IGNORECASE,
)


@dataclass
class EventConfig:
    """
    Assumptions for reading the event log. EDIT THIS when you get data access.

    Same arrangement as PQConfig: a default, and a note saying how to settle it.
    """

    delimiter: str = "|"
    """Field separator. VERIFY: the sample is pipe-delimited with 5 fields."""

    has_header: bool = False
    """
    True if the file carries a header row. VERIFY: the sample's first visible
    line is data, but the screenshot was scrolled — check the top of the file.
    """

    join_key: str = "meter_id"
    """
    WHICH COLUMN MATCHES `meternumber` IN THE PQ EXPORT. This gates the entire
    join, so it is config rather than a hardcoded choice.

    The log carries TWO identifiers: the numeric second field (900001) and a
    device MAC inside the message (02:00:00:00:00:00:00:03). In the delivery
    the two looked 1:1, one MAC per numeric id — but
    that is eight rows read off a screenshot, not a finding.

    VERIFY: load both files and check the overlap —
        set(pq.meternumber) & set(events.meter_id)     vs
        set(pq.meternumber) & set(events.device_mac)
    `join_report()` does exactly this. Whichever overlaps is the key; if neither
    does, there is a mapping table to ask Power Lab for. 'meter_id' or 'device_mac'.
    """

    nominal_hz: float = 60.0
    """
    Used to convert sag/swell durations from CYCLES to seconds. Must match
    PQConfig.nominal_hz. The event log's own cycles->minutes text implies 60 Hz
    (see docs/Power_Lab_PQ_Data.md section 8); the PQ `frequency` column settles it.
    Affects: every sag/swell START time, since those are back-calculated.
    """

    nominal_voltage_ln: float = 240.0
    """
    Per-unit base for the sag/swell RMS voltages. Must match
    PQConfig.nominal_voltage_ln. Affects: sag depth and so the fault-type
    hypothesis.
    """

    timestamp_is_event_end: bool = True
    """
    True if a sag/swell row is stamped at the END of the disturbance, so the
    start is `timestamp - duration`. The sample says "Detected END of voltage
    sag", so this is the default. VERIFY: a sag whose computed start lands
    before the previous reading for that meter means this is wrong. Affects:
    where every sag sits on the timeline, by up to 18 minutes.
    """

    saturated_cycles: int = 65535
    """
    The duration sentinel. The sample prints "65535 cycles or more (18 minutes
    or more)", so this value is a LOWER BOUND, not a measurement. Intervals
    built from it are marked `duration_saturated` and their start time is a
    latest-possible estimate. Do not train a duration regression on these.
    """

    sag_threshold_pu: float = 0.9
    """Below this per-unit voltage a phase counts as sagging (IEEE 1159)."""

    swell_threshold_pu: float = 1.1
    """Above this per-unit voltage a phase counts as swelling."""

    balanced_spread_pu: float = 0.05
    """
    Max spread between the three phases for a three-phase sag to be called
    BALANCED (so LLL rather than something unbalanced). VERIFY against the data.
    """

    outage_window_seconds: float = 180.0
    """
    A sag within this many seconds of a power-down event ON THE SAME METER is
    attributed to the outage, not to a fault. The sample shows exactly this
    trap: a meter logs LAST_GASP and PRIMARY_POWER_DOWN, then a deep sag on
    the same meter — which is that meter losing power, not a fault on the
    feeder.
    Without this, every outage becomes a fake fault label.
    """

    max_condition_hours: float = 24.0
    """
    A SET with no matching CLEAR within this long is closed as `end_censored`
    rather than left open forever. Guards against one lost CLEAR labelling
    months of PQ rows as faulted.
    """

    strict: bool = False
    """True raises on an unparseable line; False (default) warns and skips."""

    drop_housekeeping: bool = True
    """
    Exclude NIC_FIRST_TIME_SET_AFTER_BOOT and similar — they describe the comms
    module's own lifecycle, not the network.
    """

    extra_down_codes: list[str] = field(default_factory=list)
    """Additional event codes to treat as a power-down, if the real file has more."""


DEFAULT_EVENT_CONFIG = EventConfig()


# --------------------------------------------------------------------------
# read + classify
# --------------------------------------------------------------------------


def classify_code(code: str, config: EventConfig | None = None) -> tuple[str, str, int | None]:
    """
    Map an event code to (family, polarity, diag_number).

    family:    diagnostic | sag | swell | outage | housekeeping | unknown
    polarity:  set | clear | point   ('point' = an instant, not an interval)
    """
    cfg = config or DEFAULT_EVENT_CONFIG
    c = (code or "").strip().upper()

    m = _DIAG_CODE.search(c)
    if m:
        return "diagnostic", m.group("action").lower(), int(m.group("n"))
    if c in SAG_CODES:
        return "sag", "point", None
    if c in SWELL_CODES:
        return "swell", "point", None
    if c in OUTAGE_DOWN_CODES or c in {x.upper() for x in cfg.extra_down_codes}:
        return "outage", "set", None
    if c in OUTAGE_UP_CODES:
        return "outage", "clear", None
    if c in HOUSEKEEPING_CODES:
        return "housekeeping", "point", None
    return "unknown", "point", None


def read_event_log(path: str | Path, config: EventConfig | None = None) -> pd.DataFrame:
    """
    Read the pipe-delimited log into a tidy frame, then parse the free text.

    The message field itself contains the delimiter in some lines, so the split
    is bounded to 4 — everything after the fourth separator is message.
    """
    cfg = config or DEFAULT_EVENT_CONFIG
    text = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    if cfg.has_header and text:
        text = text[1:]

    rows, bad = [], 0
    for line in text:
        if not line.strip():
            continue
        parts = line.split(cfg.delimiter, 4)
        if len(parts) < 5:
            bad += 1
            if cfg.strict:
                raise ValueError(f"expected 5 {cfg.delimiter!r}-separated fields: {line!r}")
            continue
        rows.append([p.strip() for p in parts])

    if bad:
        warnings.warn(
            f"{bad} line(s) did not have 5 '{cfg.delimiter}' fields and were skipped. "
            "A continuation line of a wrapped message looks like this — check whether the "
            "real file wraps long messages.",
            stacklevel=2,
        )

    df = pd.DataFrame(rows, columns=RAW_COLUMNS)
    if df.empty:
        return df.assign(event_time=pd.Series(dtype="datetime64[ns, UTC]"))

    df["meter_id"] = df["meter_id"].astype("string")
    df["feedername"] = df["feedername"].astype("string")
    df["event_time"] = pd.to_datetime(df["timestamp"], errors="coerce", utc=True)
    if df["event_time"].isna().any():
        warnings.warn(
            f"{int(df['event_time'].isna().sum())} timestamp(s) failed to parse.", stacklevel=2
        )

    fam = df["event_code"].map(lambda c: classify_code(c, cfg))
    df["family"] = [f[0] for f in fam]
    df["polarity"] = [f[1] for f in fam]
    df["diag_number"] = [f[2] for f in fam]
    df["pq_flag"] = df["diag_number"].map(lambda n: DIAG_TO_PQ_FLAG.get(n) if pd.notna(n) else None)
    df["condition"] = np.where(
        df["family"] == "diagnostic",
        df["pq_flag"].fillna("diag_unknown"),
        df["family"],
    )

    df = parse_messages(df, cfg)
    if cfg.drop_housekeeping:
        df = df[df["family"] != "housekeeping"].reset_index(drop=True)
    return df


def parse_messages(df: pd.DataFrame, config: EventConfig | None = None) -> pd.DataFrame:
    """Pull the structured values out of the free-text message column."""
    cfg = config or DEFAULT_EVENT_CONFIG
    out = df.copy()
    msg = out["message"].fillna("")

    out["device_mac"] = msg.str.extract(_RE_MAC, expand=False).str.lower().astype("string")
    out["phase"] = msg.str.extract(_RE_PHASE, expand=False).str.upper().astype("string")
    out["duration_cycles"] = pd.to_numeric(
        msg.str.extract(_RE_DURATION, expand=False), errors="coerce"
    )
    out["duration_saturated"] = out["duration_cycles"] >= cfg.saturated_cycles
    out["duration_seconds"] = out["duration_cycles"] / cfg.nominal_hz
    out["reboot_count"] = pd.to_numeric(msg.str.extract(_RE_REBOOTS, expand=False), errors="coerce")
    out["received_time"] = pd.to_datetime(
        msg.str.extract(_RE_RECEIVED, expand=False), errors="coerce", utc=True
    )
    out["nic_time"] = pd.to_datetime(
        msg.str.extract(_RE_NIC_TS, expand=False), errors="coerce", utc=True
    )
    out["fail_reason"] = msg.str.extract(_RE_FAIL, expand=False).str.strip().astype("string")

    rms_v = msg.str.extract(_RE_RMS_V)
    out["rms_extreme_kind"] = rms_v[0].str.lower().astype("string")  # 'min' or 'max'
    for i, p in enumerate(("a", "b", "c"), start=1):
        out[f"rms_v_{p}"] = pd.to_numeric(rms_v[i], errors="coerce")
        out[f"rms_v_{p}_pu"] = out[f"rms_v_{p}"] / cfg.nominal_voltage_ln

    rms_i = msg.str.extract(_RE_RMS_I)
    for i, p in enumerate(("a", "b", "c")):
        out[f"rms_i_{p}"] = pd.to_numeric(rms_i[i], errors="coerce")

    # The gap the PQ export's `gateway_time` question hinges on: this log stamps
    # device time AND head-end receive time, so the lag is measurable here.
    out["comms_lag_seconds"] = (out["received_time"] - out["nic_time"]).dt.total_seconds()
    return out


def parse_report(df: pd.DataFrame) -> dict:
    """
    How much of the free text did the regexes actually understand?

    Run this FIRST on real data. These patterns were written against a
    screenshot; a low match rate means the pattern is wrong, not that the field
    is rare. Rates are reported against the rows where the field should exist,
    not against the whole file, so a 0.0 is a genuine miss.
    """
    if df.empty:
        return {"rows": 0}
    disturbance = df["family"].isin(["sag", "swell"])
    outage = df["family"] == "outage"
    return {
        "rows": int(len(df)),
        "unparsed_timestamps": int(df["event_time"].isna().sum()),
        "unknown_event_codes": sorted(
            df.loc[df["family"] == "unknown", "event_code"].dropna().unique().tolist()
        )[:20],
        "family_counts": df["family"].value_counts().to_dict(),
        "device_mac_rate": float(df["device_mac"].notna().mean()),
        "duration_rate_on_sag_swell": (
            float(df.loc[disturbance, "duration_cycles"].notna().mean())
            if disturbance.any()
            else None
        ),
        "rms_v_rate_on_sag_swell": (
            float(df.loc[disturbance, "rms_v_a"].notna().mean()) if disturbance.any() else None
        ),
        "reboot_rate_on_outage": (
            float(df.loc[outage, "reboot_count"].notna().mean()) if outage.any() else None
        ),
        "saturated_durations": int(df["duration_saturated"].sum()),
        "median_comms_lag_seconds": (
            float(df["comms_lag_seconds"].median())
            if df["comms_lag_seconds"].notna().any()
            else None
        ),
    }


# --------------------------------------------------------------------------
# SET / CLEAR -> condition intervals
# --------------------------------------------------------------------------


def condition_intervals(df: pd.DataFrame, config: EventConfig | None = None) -> pd.DataFrame:
    """
    Pair SET with CLEAR per (meter, condition) into intervals with a start and end.

    This is what makes the log a label source: an interval can be asked whether
    it contains a given PQ row's timestamp.

    Three real-world cases the sample already shows, all of which must survive:

      - LEFT CENSORED: a CLEAR with no preceding SET, because the condition was
        already open when the file began. The sample's first Diag1 line is a
        CLEAR at 05:19:57, before any Diag1 SET. The interval start is unknown,
        not the file start — marked `start_censored` so it is never mistaken for
        a measured duration.
      - RIGHT CENSORED: a SET with no CLEAR, because the condition was still open
        when the file ended, or the CLEAR was lost. Closed at
        `max_condition_hours` and marked `end_censored`.
      - REPEATED SET: a second SET while one is already open. Treated as the
        same condition continuing (the meter re-asserting), NOT as a new
        interval, so the count of intervals stays a count of episodes.

    Returns one row per episode: meter, condition, start, end, censoring flags.
    """
    cfg = config or DEFAULT_EVENT_CONFIG
    if df.empty:
        return pd.DataFrame(
            columns=[
                "meter_id",
                "device_mac",
                "feedername",
                "condition",
                "family",
                "start",
                "end",
                "start_censored",
                "end_censored",
                "duration_seconds",
                "n_set_events",
                "phase",
            ]
        )

    pairable = df[df["polarity"].isin(["set", "clear"])].copy()
    pairable = pairable.dropna(subset=["event_time"]).sort_values("event_time")
    max_gap = pd.Timedelta(hours=cfg.max_condition_hours)

    episodes: list[dict] = []
    for (meter, condition), grp in pairable.groupby(["meter_id", "condition"], dropna=False):
        open_at: pd.Timestamp | None = None
        open_row: dict | None = None
        n_sets = 0
        for _, row in grp.iterrows():
            t = row["event_time"]
            if row["polarity"] == "set":
                if open_at is None:
                    open_at, open_row, n_sets = t, row, 1
                elif t - open_at > max_gap:
                    # The previous SET's CLEAR was lost; close it and start over.
                    episodes.append(
                        _episode(
                            meter,
                            condition,
                            open_row,
                            open_at,
                            open_at + max_gap,
                            False,
                            True,
                            n_sets,
                        )
                    )
                    open_at, open_row, n_sets = t, row, 1
                else:
                    n_sets += 1  # re-assertion of a condition already open
            else:  # clear
                if open_at is None:
                    # Left-censored: open before the file began.
                    episodes.append(_episode(meter, condition, row, pd.NaT, t, True, False, 0))
                else:
                    episodes.append(
                        _episode(meter, condition, open_row, open_at, t, False, False, n_sets)
                    )
                    open_at, open_row, n_sets = None, None, 0
        if open_at is not None:
            episodes.append(
                _episode(
                    meter, condition, open_row, open_at, open_at + max_gap, False, True, n_sets
                )
            )

    out = pd.DataFrame(episodes)
    if out.empty:
        return out
    # A left-censored episode carries NaT as its start, which makes the column
    # tz-NAIVE and the subtraction below raise. Coerce both ends back to UTC
    # first so censored and measured episodes live in one typed column.
    out["start"] = pd.to_datetime(out["start"], utc=True)
    out["end"] = pd.to_datetime(out["end"], utc=True)
    out["duration_seconds"] = np.where(
        out["start_censored"] | out["end_censored"],
        np.nan,  # a censored episode has no measured duration — never impute one
        (out["end"] - out["start"]).dt.total_seconds(),
    )
    return out.sort_values(["meter_id", "condition", "end"]).reset_index(drop=True)


def _episode(meter, condition, row, start, end, start_censored, end_censored, n_sets) -> dict:
    return {
        "meter_id": meter,
        "device_mac": row.get("device_mac") if row is not None else None,
        "feedername": row.get("feedername") if row is not None else None,
        "condition": condition,
        "family": row.get("family") if row is not None else None,
        "phase": row.get("phase") if row is not None else None,
        "start": start,
        "end": end,
        "start_censored": bool(start_censored),
        "end_censored": bool(end_censored),
        "n_set_events": int(n_sets),
    }


# --------------------------------------------------------------------------
# sags -> a fault-type hypothesis
# --------------------------------------------------------------------------


def classify_sag(
    va_pu: float, vb_pu: float, vc_pu: float, config: EventConfig | None = None
) -> tuple[str, str]:
    """
    Guess a fault type from how many phases sagged, and by how much.

    Standard sag classification: one phase down is a single-line-to-ground, two
    is line-to-line, three together is a three-phase fault.

    Returns (hypothesis, caveat). The caveat is not decoration — read it:

      - This is INFERENCE, never a confirmed label. Nobody wrote it down.
      - TRANSFORMER WINDINGS DISTORT THE PATTERN. A delta-wye between the fault
        and this meter rotates and rescales the sag, so an SLG upstream can
        present here as a two-phase sag. Undoing that needs the feeder topology,
        which this repo does not have. Treat the hypothesis as a prior, not a
        label, until the topology is known.
      - The meter sees the sag WHERE IT IS, not where the fault is. This yields a
        fault TYPE and never a location.
    """
    cfg = config or DEFAULT_EVENT_CONFIG
    vals = [va_pu, vb_pu, vc_pu]
    if any(pd.isna(v) for v in vals):
        return "unknown", "no RMS voltages parsed from the message"

    sagged = [v for v in vals if v < cfg.sag_threshold_pu]
    n = len(sagged)
    caveat = (
        "inferred from the sag signature, not a recorded label; a delta-wye transformer "
        "between the fault and this meter changes the pattern"
    )
    if n == 0:
        return "no_sag", f"no phase below {cfg.sag_threshold_pu} pu"
    if n == 1:
        return "SLG", caveat
    if n == 2:
        return "LL_or_LLG", caveat + "; LL and LLG are not separable from voltage alone"
    spread = max(sagged) - min(sagged)
    if spread <= cfg.balanced_spread_pu:
        return "LLL", caveat
    return "three_phase_unbalanced", caveat + "; all three sagged but unevenly"


def sag_events(df: pd.DataFrame, config: EventConfig | None = None) -> pd.DataFrame:
    """
    Sag/swell rows with a real start time, a depth, and a fault-type hypothesis.

    Two corrections applied here, both of which change the answer:

      1. The timestamp is the END (see the module docstring), so
         start = timestamp - duration. Saturated durations give a LATEST-POSSIBLE
         start, flagged as such.
      2. OUTAGE EXCLUSION. A sag within `outage_window_seconds` of a power-down
         on the same meter is the meter losing power, not a fault on the feeder.
         The delivery contains exactly this shape: a meter logs LAST_GASP and
         PRIMARY_POWER_DOWN, then a near-zero sag. Labelling that as a fault
         would teach a model that outages are faults.
    """
    cfg = config or DEFAULT_EVENT_CONFIG
    dist = df[df["family"].isin(["sag", "swell"])].copy()
    if dist.empty:
        return dist.assign(start=pd.NaT, fault_type_hypothesis=None, outage_suspected=False)

    dist["end"] = dist["event_time"]
    dur = pd.to_timedelta(dist["duration_seconds"].fillna(0), unit="s")
    dist["start"] = (dist["end"] - dur) if cfg.timestamp_is_event_end else dist["end"]
    dist["start_is_upper_bound"] = dist["duration_saturated"]

    downs = df[(df["family"] == "outage") & (df["polarity"] == "set")]
    window = pd.Timedelta(seconds=cfg.outage_window_seconds)
    suspected = []
    for _, row in dist.iterrows():
        same = downs[downs["meter_id"] == row["meter_id"]]
        if same.empty or pd.isna(row["end"]):
            suspected.append(False)
            continue
        near = ((same["event_time"] - row["end"]).abs() <= window).any()
        suspected.append(bool(near))
    dist["outage_suspected"] = suspected

    hypotheses, caveats = [], []
    for _, row in dist.iterrows():
        if row["family"] == "swell":
            hypotheses.append("swell")
            caveats.append("overvoltage, not a short-circuit fault")
        elif row["outage_suspected"]:
            hypotheses.append("outage_not_fault")
            caveats.append(
                f"a power-down event on this meter within {cfg.outage_window_seconds:.0f}s — "
                "this is the meter losing supply, not a feeder fault"
            )
        else:
            h, c = classify_sag(row["rms_v_a_pu"], row["rms_v_b_pu"], row["rms_v_c_pu"], cfg)
            hypotheses.append(h)
            caveats.append(c)
    dist["fault_type_hypothesis"] = hypotheses
    dist["hypothesis_caveat"] = caveats
    dist["depth_pu"] = dist[["rms_v_a_pu", "rms_v_b_pu", "rms_v_c_pu"]].min(axis=1)
    return dist.reset_index(drop=True)


# --------------------------------------------------------------------------
# the join
# --------------------------------------------------------------------------


def join_report(pq_df: pd.DataFrame, events_df: pd.DataFrame) -> dict:
    """
    Which identifier actually joins the two files? Settles EventConfig.join_key.

    The log carries a numeric id and a device MAC and we do not know which one
    is `meternumber`. Rather than guess, measure the overlap both ways. Run this
    before trusting any label.
    """
    if "meternumber" not in pq_df.columns or events_df.empty:
        return {"status": "need a PQ frame with meternumber and a non-empty event frame"}
    pq_ids = set(pq_df["meternumber"].dropna().astype(str))
    out = {"pq_meters": len(pq_ids)}
    for cand in ("meter_id", "device_mac"):
        if cand in events_df.columns:
            ev = set(events_df[cand].dropna().astype(str))
            hit = pq_ids & ev
            out[cand] = {
                "event_values": len(ev),
                "overlap": len(hit),
                "pct_of_pq_meters": round(100 * len(hit) / max(len(pq_ids), 1), 2),
            }
    best = max(
        (c for c in ("meter_id", "device_mac") if isinstance(out.get(c), dict)),
        key=lambda c: out[c]["overlap"],
        default=None,
    )
    out["recommended_join_key"] = best if best and out[best]["overlap"] else None
    out["note"] = (
        "no overlap on either identifier — there is a mapping table to ask Power Lab for"
        if not out.get("recommended_join_key")
        else f"set EventConfig(join_key='{out['recommended_join_key']}')"
    )
    return out


def label_pq_rows(
    pq_df: pd.DataFrame,
    intervals: pd.DataFrame,
    config: EventConfig | None = None,
    *,
    time_col: str = "gateway_time",
    pq_meter_col: str = "meternumber",
) -> pd.DataFrame:
    """
    Mark every PQ row with the conditions open for that meter at that instant.

    This is the join the whole module exists for. For each (meter, condition)
    the episodes form non-overlapping intervals, so the lookup is an
    IntervalIndex per group rather than a row-by-row scan.

    Adds, for each condition seen: `label_<condition>` (bool). Plus
    `active_conditions` (list), `any_condition` (bool) and `label_censored`
    (bool) — the last one marks rows whose only label comes from a censored
    episode, where the true start or end is unknown. Drop those before training
    rather than letting a guessed boundary look like a measurement.
    """
    cfg = config or DEFAULT_EVENT_CONFIG
    out = pq_df.copy()
    if time_col not in out.columns:
        raise KeyError(f"PQ frame has no {time_col!r} column")
    if not isinstance(out[time_col].dtype, pd.DatetimeTZDtype):
        out[time_col] = pd.to_datetime(out[time_col], errors="coerce", utc=True)

    conditions = sorted(intervals["condition"].dropna().unique()) if not intervals.empty else []
    for cond in conditions:
        out[f"label_{cond}"] = False
    out["label_censored"] = False
    if intervals.empty:
        out["active_conditions"] = [[] for _ in range(len(out))]
        out["any_condition"] = False
        return out

    key = cfg.join_key
    if key not in intervals.columns:
        raise KeyError(f"EventConfig.join_key={key!r} is not a column of the interval frame")

    meters = out[pq_meter_col].astype("string")
    times = out[time_col]
    for (meter, cond), grp in intervals.groupby([key, "condition"], dropna=False):
        usable = grp.dropna(subset=["start", "end"])
        if usable.empty:
            continue
        rows = meters == str(meter)
        if not rows.any():
            continue
        idx = pd.IntervalIndex.from_arrays(usable["start"], usable["end"], closed="both")
        pos = idx.get_indexer(times[rows])
        inside = pos >= 0
        if not inside.any():
            continue
        target = out.index[rows][inside]
        out.loc[target, f"label_{cond}"] = True
        censored = usable.iloc[pos[inside]][["start_censored", "end_censored"]].any(axis=1)
        if censored.any():
            out.loc[target[censored.to_numpy()], "label_censored"] = True

    label_cols = [f"label_{c}" for c in conditions]
    out["any_condition"] = out[label_cols].any(axis=1)
    out["active_conditions"] = [
        [c for c in conditions if row[f"label_{c}"]] for _, row in out[label_cols].iterrows()
    ]
    return out


# --------------------------------------------------------------------------
# synthetic log, so the join can be exercised before data access
# --------------------------------------------------------------------------


def synthesize_event_log(
    n_meters: int = 4,
    n_episodes: int = 60,
    seed: int = 7,
    config: EventConfig | None = None,
    start: str = "2026-01-01T00:00:00+00:00",
) -> list[str]:
    """
    Generate log LINES in the sampled format. FOR PLUMBING ONLY.

    Same warning as pq_loader.synthesize_pq_frame: this is not a model of
    anything, and no finding from it is real. It exists so the parsing, the
    SET/CLEAR pairing and the join can be run and tested today. It deliberately
    includes the awkward cases — a left-censored CLEAR, a SET with no CLEAR, a
    repeated SET, a saturated duration, and a sag that is really an outage.
    """
    cfg = config or DEFAULT_EVENT_CONFIG
    rng = np.random.default_rng(seed)
    t0 = pd.Timestamp(start)
    # Synthetic ids only. 9xxxxx numbers and 02: (locally-administered) MACs,
    # so nothing here can be mistaken for a real meter.
    meters = [(f"9000{1 + i:02d}", f"02:00:00:00:00:00:00:{1 + i:02x}") for i in range(n_meters)]
    lines: list[str] = []

    def stamp(ts: pd.Timestamp) -> str:
        return ts.strftime("%Y-%m-%d %H:%M:%S+00")

    # Left-censored: a CLEAR before any SET, as in the sample.
    mid, mac = meters[0]
    lines.append(
        f"FEEDER 1{cfg.delimiter}{mid}{cfg.delimiter}{stamp(t0 + pd.Timedelta(minutes=2))}"
        f"{cfg.delimiter}KV2C_DIAG1_CLEAR{cfg.delimiter}Diag1 Condition cleared for meter {mac}."
    )

    t = t0 + pd.Timedelta(minutes=5)
    for i in range(n_episodes):
        mid, mac = meters[int(rng.integers(0, n_meters))]
        t = t + pd.Timedelta(minutes=float(rng.uniform(3, 25)))
        kind = rng.choice(["diag", "sag", "outage"], p=[0.6, 0.25, 0.15])

        if kind == "diag":
            n = int(rng.choice([1, 2, 3, 4, 5, 6, 7, 8]))
            phase = rng.choice(["A", "B", "C"])
            lines.append(
                f"FEEDER 1{cfg.delimiter}{mid}{cfg.delimiter}{stamp(t)}{cfg.delimiter}"
                f"KV2C_DIAG{n}_SET{cfg.delimiter}Diag{n}: Alert occurred for meter {mac}. "
                f"Out of tolerance Phase {phase}."
            )
            if i % 11 == 0:  # repeated SET, condition re-asserted
                lines.append(
                    f"FEEDER 1{cfg.delimiter}{mid}{cfg.delimiter}"
                    f"{stamp(t + pd.Timedelta(seconds=30))}{cfg.delimiter}"
                    f"KV2C_DIAG{n}_SET{cfg.delimiter}Diag{n}: Alert occurred for meter {mac}. "
                    f"Out of tolerance Phase {phase}."
                )
            if i % 9 != 0:  # most clear; some are left open (right-censored)
                lines.append(
                    f"FEEDER 1{cfg.delimiter}{mid}{cfg.delimiter}"
                    f"{stamp(t + pd.Timedelta(minutes=float(rng.uniform(1, 9))))}"
                    f"{cfg.delimiter}KV2C_DIAG{n}_CLEAR{cfg.delimiter}"
                    f"Diag{n} Condition cleared for meter {mac}."
                )

        elif kind == "sag":
            saturated = i % 7 == 0
            cycles = cfg.saturated_cycles if saturated else int(rng.integers(300, 40000))
            base = cfg.nominal_voltage_ln
            pattern = rng.choice(["slg", "ll", "lll"])
            v = np.array([base, base, base], dtype=float)
            if pattern == "slg":
                v[0] = base * rng.uniform(0.25, 0.7)
            elif pattern == "ll":
                v[0] = base * rng.uniform(0.3, 0.75)
                v[1] = base * rng.uniform(0.3, 0.75)
            else:
                v = v * rng.uniform(0.3, 0.6)
            mins = int((cycles / cfg.nominal_hz) // 60)
            secs = (cycles / cfg.nominal_hz) % 60
            dur = (
                f"{cycles} cycles or more ({mins} minutes or more)"
                if saturated
                else f"{cycles} cycles ({mins} minutes {secs:.0f} seconds)"
            )
            lines.append(
                f"FEEDER 1{cfg.delimiter}{mid}{cfg.delimiter}{stamp(t)}{cfg.delimiter}"
                f"KV2C_VOLTAGE_SAG{cfg.delimiter}Detected end of voltage sag on meter {mac} "
                f"on one or several phases. Duration: {dur}, Min RMS Voltage: "
                f"Phase A {v[0]:.1f} V, Phase B {v[1]:.1f} V, Phase C {v[2]:.1f} V, "
                f"RMS Current (at min voltage): Phase A 0.0 A, Phase B 0.0 A, Phase C 0.0 A"
            )

        else:  # outage, followed by the sag it causes — the trap from the sample
            reboot = int(rng.integers(1000, 9000))
            lines.append(
                f"FEEDER 1{cfg.delimiter}{mid}{cfg.delimiter}{stamp(t)}{cfg.delimiter}"
                f"LAST_GASP{cfg.delimiter}Last Gasp - NIC power lost for device: {mac}, "
                f"Reboot Count: {reboot}, NIC timestamp: "
                f"{t.strftime('%Y-%m-%dT%H:%M:%S.000Z')}, Received Timestamp: "
                f"{(t + pd.Timedelta(seconds=1.166)).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3]}Z, "
                f"Fail Reason: [0x50] LG_PF_DETECTOR ,LG_DIRECT_NOTIFICATION"
            )
            lines.append(
                f"FEEDER 1{cfg.delimiter}{mid}{cfg.delimiter}"
                f"{stamp(t + pd.Timedelta(seconds=20))}{cfg.delimiter}"
                f"KV2C_VOLTAGE_SAG{cfg.delimiter}Detected end of voltage sag on meter {mac} "
                f"on one or several phases. Duration: 600 cycles (0 minutes 10 seconds), "
                f"Min RMS Voltage: Phase A 12.0 V, Phase B 48.0 V, Phase C 144.0 V, "
                f"RMS Current (at min voltage): Phase A 0.0 A, Phase B 0.0 A, Phase C 0.0 A"
            )
            lines.append(
                f"FEEDER 1{cfg.delimiter}{mid}{cfg.delimiter}"
                f"{stamp(t + pd.Timedelta(seconds=45))}{cfg.delimiter}"
                f"C1219_PRIMARY_POWER_UP{cfg.delimiter}"
                f"Primary Power Up occurred for meter {mac}."
            )
    return lines


if __name__ == "__main__":
    import argparse
    import json

    ap = argparse.ArgumentParser(description="Read a Power Lab meter event log (or a synthetic one).")
    ap.add_argument("--csv", help="Path to meter_events-*.csv")
    ap.add_argument("--synthetic", type=int, metavar="N", help="Use N synthetic episodes")
    ap.add_argument("--pq", help="Optional PQ export to join labels onto")
    args = ap.parse_args()

    cfg = EventConfig()
    if args.csv:
        events = read_event_log(args.csv, cfg)
    elif args.synthetic:
        tmp = ROOT_DIR / "data" / "power_lab" / "_synthetic_events.csv"
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text("\n".join(synthesize_event_log(n_episodes=args.synthetic, config=cfg)))
        print(f"[synthetic] wrote {tmp} (PLUMBING ONLY)")
        events = read_event_log(tmp, cfg)
    else:
        ap.error("pass --csv PATH or --synthetic N")

    print(f"\n[events] {len(events)} rows")
    print("\nparse report:\n", json.dumps(parse_report(events), indent=2, default=str))

    intervals = condition_intervals(events, cfg)
    print(f"\n[intervals] {len(intervals)} episodes")
    if not intervals.empty:
        print(
            intervals.groupby("condition")
            .agg(
                episodes=("condition", "size"),
                median_seconds=("duration_seconds", "median"),
                left_censored=("start_censored", "sum"),
                right_censored=("end_censored", "sum"),
            )
            .to_string()
        )

    sags = sag_events(events, cfg)
    if not sags.empty:
        print(f"\n[sags] {len(sags)} disturbance(s); fault-type hypotheses:")
        print(sags["fault_type_hypothesis"].value_counts().to_string())
        print(
            "\nNOTE: hypotheses are inferred from the sag signature, not recorded labels. "
            "A delta-wye transformer between the fault and the meter changes the pattern."
        )

    if args.pq:
        from ml.scripts.pq_loader import load_pq

        pq, _ = load_pq(args.pq)
        print("\njoin report:\n", json.dumps(join_report(pq, events), indent=2, default=str))
        labelled = label_pq_rows(pq, intervals, cfg)
        print(
            f"\n[labels] {int(labelled['any_condition'].sum())} / {len(labelled)} PQ rows "
            f"fall inside a condition; {int(labelled['label_censored'].sum())} are censored"
        )
