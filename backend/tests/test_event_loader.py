"""
Tests for ml/scripts/event_loader.py — the Power Lab meter event log and the join onto PQ rows.

The parsing was written from a screen-shared screenshot, so what these tests can
pin is the LOGIC, not that the regexes match the real file. They therefore lean
on exact hand-built log lines in the sampled format, and on the awkward cases
the sample already shows: a CLEAR with no SET, a SET with no CLEAR, a repeated
SET, a saturated duration, and a sag that is really an outage.

`parse_report()` is what tells you whether the regexes survive contact with the
real data — these tests cannot.
"""

from __future__ import annotations

import pandas as pd
import pytest

from ml.scripts.event_loader import (
    DIAG_TO_PQ_FLAG,
    EventConfig,
    classify_code,
    classify_sag,
    condition_intervals,
    join_report,
    label_pq_rows,
    parse_report,
    read_event_log,
    sag_events,
    synthesize_event_log,
)

CFG = EventConfig()


def _write(tmp_path, lines: list[str]):
    p = tmp_path / "meter_events.csv"
    p.write_text("\n".join(lines), encoding="utf-8")
    return p


# --------------------------------------------------------------------------
# event codes
# --------------------------------------------------------------------------


def test_diagnostic_codes_map_to_the_pq_flag_columns():
    """A label derived here must line up with the column pq_loader produces."""
    fam, pol, n = classify_code("KV2C_DIAG4_SET")
    assert (fam, pol, n) == ("diagnostic", "set", 4)
    fam, pol, n = classify_code("KV2C_DIAG1_CLEAR")
    assert (fam, pol, n) == ("diagnostic", "clear", 1)
    assert DIAG_TO_PQ_FLAG[4] == "diag4_phase_angle_alert_flag"
    assert set(DIAG_TO_PQ_FLAG) == set(range(1, 9))


@pytest.mark.parametrize(
    ("code", "family", "polarity"),
    [
        ("KV2C_VOLTAGE_SAG", "sag", "point"),
        ("KV2C_VOLTAGE_SWELL", "swell", "point"),
        ("LAST_GASP", "outage", "set"),
        ("NIC_POWER_DOWN", "outage", "set"),
        ("C1219_PRIMARY_POWER_DOWN", "outage", "set"),
        ("C1219_PRIMARY_POWER_UP", "outage", "clear"),
        ("NIC_POWER_RESTORE", "outage", "clear"),
        ("SOMETHING_NEW", "unknown", "point"),
    ],
)
def test_event_families(code, family, polarity):
    fam, pol, _ = classify_code(code)
    assert (fam, pol) == (family, polarity)


def test_unknown_codes_are_kept_not_dropped(tmp_path):
    """
    The taxonomy came from a screenshot, so it is certainly incomplete. An
    unrecognised code must survive into the frame and be reported, not vanish.
    """
    p = _write(
        tmp_path,
        ["FEEDER 1|900001|2026-01-01 05:00:00+00|KV2C_BRAND_NEW_CODE|Something happened."],
    )
    df = read_event_log(p, CFG)
    assert len(df) == 1
    assert df.loc[0, "family"] == "unknown"
    assert "KV2C_BRAND_NEW_CODE" in parse_report(df)["unknown_event_codes"]


# --------------------------------------------------------------------------
# message parsing
# --------------------------------------------------------------------------


def test_sag_message_fields_are_extracted(tmp_path):
    """
    A sag line in the delivery's exact FORMAT, with synthetic values. The 0.0 A
    currents are the part that matters: a sag with no current is a meter that
    lost supply, so the parser must carry them through rather than drop them.
    """
    line = (
        "FEEDER 1|900002|2026-01-01 05:36:50+00|KV2C_VOLTAGE_SAG|Detected end of voltage sag "
        "on meter 02:00:00:00:00:00:00:01 on one or several phases. Duration: 65535 cycles "
        "or more (18 minutes or more), Min RMS Voltage: Phase A 12.0 V, Phase B 48.0 V, "
        "Phase C 144.0 V, RMS Current (at min voltage): Phase A 0.0 A, Phase B 0.0 A, "
        "Phase C 0.0 A"
    )
    df = read_event_log(_write(tmp_path, [line]), CFG)
    row = df.iloc[0]
    assert row["family"] == "sag"
    assert row["device_mac"] == "02:00:00:00:00:00:00:01"
    assert row["duration_cycles"] == 65535
    assert bool(row["duration_saturated"])
    assert row["rms_v_a"] == pytest.approx(12.0)
    assert row["rms_v_b"] == pytest.approx(48.0)
    assert row["rms_v_c"] == pytest.approx(144.0)
    assert row["rms_i_a"] == pytest.approx(0.0)
    assert row["rms_extreme_kind"] == "min"
    # 240 V base, so 12.0 V is 0.05 pu.
    assert row["rms_v_a_pu"] == pytest.approx(12.0 / 240.0)


def test_last_gasp_exposes_the_device_vs_receive_clock_gap(tmp_path):
    """
    The log stamps device time AND head-end receive time. That gap is the
    evidence bearing on PQConfig.timestamp_is_arrival, so it must be extracted.
    """
    line = (
        "FEEDER 1|900002|2026-01-01 05:36:26+00|LAST_GASP|Last Gasp - NIC power lost for "
        "device: 02:00:00:00:00:00:00:01, Reboot Count: 42, NIC timestamp: "
        "2026-01-01T05:36:26.000Z, Received Timestamp: 2026-01-01T05:36:27.166Z, "
        "Fail Reason: [0x50] LG_PF_DETECTOR ,LG_DIRECT_NOTIFICATION"
    )
    df = read_event_log(_write(tmp_path, [line]), CFG)
    row = df.iloc[0]
    assert row["family"] == "outage"
    assert row["reboot_count"] == 42
    assert row["comms_lag_seconds"] == pytest.approx(1.166, abs=1e-3)
    assert "LG_PF_DETECTOR" in str(row["fail_reason"])


def test_duration_converts_cycles_to_seconds_at_the_configured_frequency(tmp_path):
    """
    The log prints the duration in cycles AND in minutes/seconds, and in the
    delivery those two agreed only at 60 Hz. 18000 cycles is 300 s at 60 Hz
    and 360 s at 50 Hz, so this still separates the two.
    The conversion must follow EventConfig.nominal_hz so a 50 Hz correction
    propagates everywhere.
    """
    line = (
        "FEEDER 1|900005|2026-01-01 05:43:28+00|KV2C_VOLTAGE_SWELL|Detected end of voltage "
        "swell on meter 02:00:00:00:00:00:00:02 on one or several phases. Duration: 18000 "
        "cycles (5 minutes 0 seconds), Max RMS Voltage: Phase A 252.0 V, Phase B 250.0 V, "
        "Phase C 248.0 V, RMS Current (at max voltage): Phase A 0.0 A, Phase B 0.0 A, "
        "Phase C 0.0 A"
    )
    at60 = read_event_log(_write(tmp_path, [line]), EventConfig(nominal_hz=60.0))
    assert at60.loc[0, "duration_seconds"] == pytest.approx(300.0, abs=0.1)  # 5m00.0s
    at50 = read_event_log(_write(tmp_path, [line]), EventConfig(nominal_hz=50.0))
    assert at50.loc[0, "duration_seconds"] == pytest.approx(360.0, abs=0.1)  # 6m00.0s


def test_malformed_lines_are_skipped_with_a_warning(tmp_path):
    p = _write(
        tmp_path,
        [
            "FEEDER 1|900001|2026-01-01 05:00:00+00|KV2C_DIAG4_SET|ok",
            "a continuation line with no pipes at all",
        ],
    )
    with pytest.warns(UserWarning, match="did not have 5"):
        df = read_event_log(p, CFG)
    assert len(df) == 1

    with pytest.raises(ValueError, match="expected 5"):
        read_event_log(p, EventConfig(strict=True))


# --------------------------------------------------------------------------
# SET / CLEAR pairing
# --------------------------------------------------------------------------


def _diag_line(meter, ts, n, action, mac="02:00:00:00:00:00:00:03"):
    verb = "Alert occurred for meter" if action == "SET" else "Condition cleared for meter"
    return f"FEEDER 1|{meter}|{ts}+00|KV2C_DIAG{n}_{action}|Diag{n}: {verb} {mac}."


def test_a_clean_set_clear_pair_becomes_one_interval(tmp_path):
    df = read_event_log(
        _write(
            tmp_path,
            [
                _diag_line("900001", "2026-01-01 05:13:23", 4, "SET"),
                _diag_line("900001", "2026-01-01 05:16:12", 4, "CLEAR"),
            ],
        ),
        CFG,
    )
    iv = condition_intervals(df, CFG)
    assert len(iv) == 1
    row = iv.iloc[0]
    assert row["condition"] == "diag4_phase_angle_alert_flag"
    assert not row["start_censored"] and not row["end_censored"]
    assert row["duration_seconds"] == pytest.approx(169.0)  # 2m49s


def test_a_clear_with_no_set_is_left_censored(tmp_path):
    """
    The sample's first Diag1 line is a CLEAR at 05:19:57, before any SET — the
    condition was open before the file began. The start is UNKNOWN, and must not
    be silently set to the file's first timestamp.
    """
    df = read_event_log(
        _write(tmp_path, [_diag_line("900003", "2026-01-01 05:19:57", 1, "CLEAR")]), CFG
    )
    iv = condition_intervals(df, CFG)
    assert len(iv) == 1
    assert iv.loc[0, "start_censored"]
    assert pd.isna(iv.loc[0, "start"])
    assert pd.isna(iv.loc[0, "duration_seconds"]), "a censored episode has no measured duration"


def test_a_set_with_no_clear_is_right_censored_and_bounded(tmp_path):
    """One lost CLEAR must not label months of PQ rows as faulted."""
    df = read_event_log(
        _write(tmp_path, [_diag_line("900001", "2026-01-01 05:13:23", 4, "SET")]), CFG
    )
    iv = condition_intervals(df, EventConfig(max_condition_hours=24.0))
    assert len(iv) == 1
    assert iv.loc[0, "end_censored"]
    assert (iv.loc[0, "end"] - iv.loc[0, "start"]) == pd.Timedelta(hours=24)
    assert pd.isna(iv.loc[0, "duration_seconds"])


def test_a_repeated_set_continues_the_episode_rather_than_starting_a_new_one(tmp_path):
    """
    A meter re-asserting an open condition is the same episode. Counting it as a
    new one would inflate any per-condition episode count.
    """
    df = read_event_log(
        _write(
            tmp_path,
            [
                _diag_line("900001", "2026-01-01 05:13:23", 4, "SET"),
                _diag_line("900001", "2026-01-01 05:13:50", 4, "SET"),
                _diag_line("900001", "2026-01-01 05:16:12", 4, "CLEAR"),
            ],
        ),
        CFG,
    )
    iv = condition_intervals(df, CFG)
    assert len(iv) == 1
    assert iv.loc[0, "n_set_events"] == 2
    assert iv.loc[0, "start"] == pd.Timestamp("2026-01-01 05:13:23", tz="UTC")


def test_separate_meters_do_not_pair_with_each_other(tmp_path):
    df = read_event_log(
        _write(
            tmp_path,
            [
                _diag_line("900001", "2026-01-01 05:13:23", 4, "SET"),
                _diag_line("900004", "2026-01-01 05:16:12", 4, "CLEAR"),
            ],
        ),
        CFG,
    )
    iv = condition_intervals(df, CFG)
    assert len(iv) == 2
    assert set(iv["meter_id"]) == {"900001", "900004"}
    assert iv.set_index("meter_id").loc["900001", "end_censored"]
    assert iv.set_index("meter_id").loc["900004", "start_censored"]


# --------------------------------------------------------------------------
# sags -> fault-type hypothesis
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("v", "expected"),
    [
        ((0.4, 1.0, 1.0), "SLG"),
        ((0.4, 0.5, 1.0), "LL_or_LLG"),
        ((0.45, 0.46, 0.44), "LLL"),
        ((0.2, 0.5, 0.8), "three_phase_unbalanced"),
        ((1.0, 1.0, 1.0), "no_sag"),
    ],
)
def test_sag_signature_maps_to_a_fault_type(v, expected):
    hypothesis, caveat = classify_sag(*v, CFG)
    assert hypothesis == expected
    if expected not in ("no_sag",):
        assert "delta-wye" in caveat, "the transformer caveat must travel with the hypothesis"


def test_sag_timestamp_is_the_END_so_the_start_is_back_calculated(tmp_path):
    """
    The sample says "Detected END of voltage sag". Treating the timestamp as the
    start would misplace every sag by its whole duration.
    """
    line = (
        "FEEDER 1|900005|2026-01-01 06:00:00+00|KV2C_VOLTAGE_SAG|Detected end of voltage sag "
        "on meter 02:00:00:00:00:00:00:02 on one or several phases. Duration: 600 cycles "
        "(0 minutes 10 seconds), Min RMS Voltage: Phase A 90.0 V, Phase B 238.0 V, "
        "Phase C 239.0 V, RMS Current (at min voltage): Phase A 1.0 A, Phase B 1.0 A, "
        "Phase C 1.0 A"
    )
    sags = sag_events(read_event_log(_write(tmp_path, [line]), CFG), CFG)
    assert len(sags) == 1
    row = sags.iloc[0]
    assert row["end"] == pd.Timestamp("2026-01-01 06:00:00", tz="UTC")
    # 600 cycles at 60 Hz = 10 s before the end.
    assert row["start"] == pd.Timestamp("2026-01-01 05:59:50", tz="UTC")
    assert row["fault_type_hypothesis"] == "SLG"


def test_a_sag_next_to_a_power_down_is_an_outage_not_a_fault(tmp_path):
    """
    The trap the delivery shows: a meter logs LAST_GASP, then a near-zero sag
    on that meter. That is the meter losing supply. Labelling it a fault would
    teach a model that outages are faults.
    """
    mac = "02:00:00:00:00:00:00:01"
    lines = [
        f"FEEDER 1|900002|2026-01-01 05:36:26+00|LAST_GASP|Last Gasp - NIC power lost for "
        f"device: {mac}, Reboot Count: 42",
        f"FEEDER 1|900002|2026-01-01 05:36:50+00|KV2C_VOLTAGE_SAG|Detected end of voltage sag "
        f"on meter {mac} on one or several phases. Duration: 600 cycles (0 minutes 10 "
        f"seconds), Min RMS Voltage: Phase A 12.0 V, Phase B 48.0 V, Phase C 144.0 V, "
        f"RMS Current (at min voltage): Phase A 0.0 A, Phase B 0.0 A, Phase C 0.0 A",
    ]
    sags = sag_events(read_event_log(_write(tmp_path, lines), CFG), CFG)
    row = sags.iloc[0]
    assert row["outage_suspected"]
    assert row["fault_type_hypothesis"] == "outage_not_fault"

    # The same sag with no power-down nearby IS classified as a fault.
    sags_alone = sag_events(read_event_log(_write(tmp_path, lines[1:]), CFG), CFG)
    assert not sags_alone.loc[0, "outage_suspected"]
    assert sags_alone.loc[0, "fault_type_hypothesis"] == "three_phase_unbalanced"


# --------------------------------------------------------------------------
# the join
# --------------------------------------------------------------------------


def _pq_frame(meters, times):
    return pd.DataFrame(
        {
            "meternumber": pd.Series([m for m in meters], dtype="string"),
            "gateway_time": pd.to_datetime(times, utc=True),
            "phase_a_voltage": 240.0,
        }
    )


def test_pq_rows_inside_a_condition_window_are_labelled(tmp_path):
    """The whole point: a PQ snapshot taken during an open condition gets the label."""
    df = read_event_log(
        _write(
            tmp_path,
            [
                _diag_line("900001", "2026-01-01 05:00:00", 4, "SET"),
                _diag_line("900001", "2026-01-01 05:30:00", 4, "CLEAR"),
            ],
        ),
        CFG,
    )
    iv = condition_intervals(df, CFG)
    pq = _pq_frame(
        ["900001"] * 3,
        ["2026-01-01 04:45:00", "2026-01-01 05:15:00", "2026-01-01 05:45:00"],
    )
    out = label_pq_rows(pq, iv, CFG)
    assert out["label_diag4_phase_angle_alert_flag"].tolist() == [False, True, False]
    assert out["any_condition"].tolist() == [False, True, False]
    assert out.loc[1, "active_conditions"] == ["diag4_phase_angle_alert_flag"]


def test_labels_do_not_leak_to_another_meter(tmp_path):
    df = read_event_log(
        _write(
            tmp_path,
            [
                _diag_line("900001", "2026-01-01 05:00:00", 4, "SET"),
                _diag_line("900001", "2026-01-01 05:30:00", 4, "CLEAR"),
            ],
        ),
        CFG,
    )
    iv = condition_intervals(df, CFG)
    pq = _pq_frame(["900001", "900004"], ["2026-01-01 05:15:00", "2026-01-01 05:15:00"])
    out = label_pq_rows(pq, iv, CFG)
    assert out["label_diag4_phase_angle_alert_flag"].tolist() == [True, False]


def test_a_censored_episode_marks_its_rows_as_censored(tmp_path):
    """
    A row labelled only by a guessed boundary must be distinguishable, so it can
    be dropped before training rather than passing as a measurement.
    """
    df = read_event_log(
        _write(tmp_path, [_diag_line("900001", "2026-01-01 05:00:00", 4, "SET")]), CFG
    )
    iv = condition_intervals(df, EventConfig(max_condition_hours=24.0))
    pq = _pq_frame(["900001"], ["2026-01-01 06:00:00"])
    out = label_pq_rows(pq, iv, CFG)
    assert out.loc[0, "label_diag4_phase_angle_alert_flag"]
    assert out.loc[0, "label_censored"]


def test_join_report_finds_the_right_identifier(tmp_path):
    """
    We do not know whether `meternumber` matches the numeric id or the MAC, so
    the report measures the overlap both ways instead of assuming.
    """
    df = read_event_log(
        _write(tmp_path, [_diag_line("900001", "2026-01-01 05:00:00", 4, "SET")]), CFG
    )
    numeric = _pq_frame(["900001"], ["2026-01-01 05:10:00"])
    rep = join_report(numeric, df)
    assert rep["recommended_join_key"] == "meter_id"

    by_mac = _pq_frame(["02:00:00:00:00:00:00:03"], ["2026-01-01 05:10:00"])
    rep = join_report(by_mac, df)
    assert rep["recommended_join_key"] == "device_mac"

    neither = _pq_frame(["999999"], ["2026-01-01 05:10:00"])
    rep = join_report(neither, df)
    assert rep["recommended_join_key"] is None
    assert "mapping table" in rep["note"]


def test_join_key_config_is_honoured(tmp_path):
    df = read_event_log(
        _write(
            tmp_path,
            [
                _diag_line("900001", "2026-01-01 05:00:00", 4, "SET"),
                _diag_line("900001", "2026-01-01 05:30:00", 4, "CLEAR"),
            ],
        ),
        CFG,
    )
    iv = condition_intervals(df, CFG)
    pq = _pq_frame(["02:00:00:00:00:00:00:03"], ["2026-01-01 05:15:00"])
    out = label_pq_rows(pq, iv, EventConfig(join_key="device_mac"))
    assert out.loc[0, "label_diag4_phase_angle_alert_flag"]


# --------------------------------------------------------------------------
# end to end on the synthetic log
# --------------------------------------------------------------------------


def test_synthetic_log_round_trips_through_every_stage(tmp_path):
    lines = synthesize_event_log(n_episodes=40, seed=3, config=CFG)
    df = read_event_log(_write(tmp_path, lines), CFG)
    assert len(df) > 40

    rep = parse_report(df)
    assert rep["unparsed_timestamps"] == 0
    assert rep["device_mac_rate"] == pytest.approx(1.0)
    assert rep["duration_rate_on_sag_swell"] == pytest.approx(1.0)
    assert rep["rms_v_rate_on_sag_swell"] == pytest.approx(1.0)

    iv = condition_intervals(df, CFG)
    assert not iv.empty
    assert iv["start_censored"].any(), "generator should include a left-censored episode"
    assert iv["end_censored"].any(), "generator should include a right-censored episode"

    sags = sag_events(df, CFG)
    assert (sags["fault_type_hypothesis"] == "outage_not_fault").any()
    assert (sags["start"] <= sags["end"]).all()
