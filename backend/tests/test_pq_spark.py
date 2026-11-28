"""
Tests for pipelines/pq_spark.py — the Spark port of the PQ derivations.

THE POINT OF THIS FILE IS PARITY.

There are now two implementations of the same maths: pandas for a frame that
fits in memory, Spark for the ~30-50 GB delivery. Two implementations drift, and
this one would drift SILENTLY — a wrong `angle_sign` or a mis-transcribed
Fortescue term still produces smooth, bounded, plausible numbers, and a model
trained on them reports a perfectly respectable score.

So the central test runs BOTH paths over the same file and asserts the derived
columns agree. Change a derivation in one place and this fails until the other
follows.

These tests read CSV and collect; they never write Parquet, so they pass on
Windows without hadoop.dll — the thing that breaks is writes, not reads.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

pyspark = pytest.importorskip("pyspark", reason="pyspark is in the 'lake' dependency group")

from ml.scripts.pq_loader import (  # noqa: E402
    DERIVED_SEQUENCE_COLUMNS,
    DIAG_COUNT_COLUMNS,
    FUND_PAIRS,
    PQConfig,
    load_pq,
    synthesize_pq_frame,
)
from pipelines.pq_spark import (  # noqa: E402
    build_session,
    derive_all,
    diag_increments_spark,
    read_pq_spark,
)

SORT_KEYS = ["feedername", "meternumber", "gateway_time"]


# --------------------------------------------------------------------------
# fixtures
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def spark():
    session = build_session(app_name="mafd-pq-tests", shuffle_partitions="2")
    session.sparkContext.setLogLevel("ERROR")
    yield session
    session.stop()


@pytest.fixture(scope="module")
def delivery_csv(tmp_path_factory) -> str:
    """
    A synthetic export written the way the real file is DELIVERED.

    94 of the 98 header names carry a leading space. Writing the CSV with clean
    names would let both readers pass while neither handles the actual file, so
    the quirk is reproduced here rather than assumed away.
    """
    df = synthesize_pq_frame(600, n_meters=5, seed=404, config=PQConfig())
    path = tmp_path_factory.mktemp("power_lab") / "export.csv"

    cols = list(df.columns)
    header = ",".join(c if n < 4 else f" {c}" for n, c in enumerate(cols))
    body = df.to_csv(index=False, header=False)
    path.write_text(header + "\n" + body, encoding="utf-8")
    return str(path)


@pytest.fixture(scope="module")
def pandas_frame(delivery_csv) -> pd.DataFrame:
    frame, _ = load_pq(delivery_csv, PQConfig(), verbose=False)
    return frame.sort_values(SORT_KEYS).reset_index(drop=True)


@pytest.fixture(scope="module")
def spark_frame(spark, delivery_csv) -> pd.DataFrame:
    sdf = derive_all(read_pq_spark(spark, delivery_csv, PQConfig()), PQConfig())
    return sdf.toPandas().sort_values(SORT_KEYS).reset_index(drop=True)


# --------------------------------------------------------------------------
# the reader handles the delivered file's quirks
# --------------------------------------------------------------------------


def test_leading_spaces_are_stripped_from_column_names(spark_frame):
    """Without this the file is readable but every lookup past the 4th fails."""
    assert not any(c != c.strip() for c in spark_frame.columns)
    assert "phase_a_voltage" in spark_frame.columns


def test_meternumber_stays_a_string_with_its_leading_zeros(spark, delivery_csv):
    """
    Inferred as a long, `00010000` becomes 10000 and two meters merge. The
    synthetic ids are zero-padded precisely so this test can catch it.
    """
    sdf = read_pq_spark(spark, delivery_csv, PQConfig())
    assert dict(sdf.dtypes)["meternumber"] == "string"
    ids = [r["meternumber"] for r in sdf.select("meternumber").distinct().collect()]
    assert all(len(i) == 8 for i in ids), ids
    assert any(i.startswith("0") for i in ids), "fixture should exercise leading zeros"


def test_numeric_columns_are_doubles_not_strings(spark, delivery_csv):
    """A silent all-strings read is the usual CSV bug; it survives to training."""
    types = dict(read_pq_spark(spark, delivery_csv, PQConfig()).dtypes)
    assert types["phase_a_voltage"] == "double"
    assert types["power_factor"] == "double"
    assert types["gateway_time"] == "timestamp"


# --------------------------------------------------------------------------
# parity with the pandas path — the reason this file exists
# --------------------------------------------------------------------------


def _assert_columns_match(pdf: pd.DataFrame, sdf: pd.DataFrame, cols: list[str]) -> None:
    assert cols, "no columns to compare — the fixture is wrong, not the code"
    for c in cols:
        assert c in pdf.columns, f"{c} missing from the pandas frame"
        assert c in sdf.columns, f"{c} missing from the Spark frame"
        np.testing.assert_allclose(
            sdf[c].to_numpy(dtype="float64"),
            pdf[c].to_numpy(dtype="float64"),
            rtol=1e-9,
            atol=1e-9,
            equal_nan=True,
            err_msg=f"{c} differs between the Spark and pandas derivations",
        )


def test_sequence_columns_match_pandas(pandas_frame, spark_frame):
    """
    The symmetrical components, written twice: numpy complex128 against hand
    expanded real/imaginary Spark columns. If the Fortescue terms were
    mistranscribed this is what catches it.
    """
    _assert_columns_match(pandas_frame, spark_frame, list(DERIVED_SEQUENCE_COLUMNS))


def test_harmonic_columns_match_pandas(pandas_frame, spark_frame):
    names = [name for _, _, name in FUND_PAIRS if name in pandas_frame.columns]
    assert len(names) == 15, f"expected 15 harmonic pairs, got {len(names)}"
    _assert_columns_match(pandas_frame, spark_frame, names)


def test_diag_increments_match_pandas(pandas_frame, spark_frame):
    """
    The one derivation that is not row-wise: groupby+diff against a window
    function. Off-by-one in the window ordering shows up here and nowhere else.
    """
    deltas = [f"{c}_delta" for c in DIAG_COUNT_COLUMNS if f"{c}_delta" in pandas_frame.columns]
    _assert_columns_match(pandas_frame, spark_frame, deltas)


def test_both_paths_produce_the_same_rows(pandas_frame, spark_frame):
    assert len(spark_frame) == len(pandas_frame)
    assert set(pandas_frame.columns) <= set(spark_frame.columns)


# --------------------------------------------------------------------------
# the window semantics, pinned directly
# --------------------------------------------------------------------------


def test_first_row_of_each_meter_has_a_zero_delta_not_a_null(spark_frame):
    """
    A null here would reach a downstream trigger as a missing value rather than
    'nothing happened'. pandas fills 0; the Spark path must too.
    """
    deltas = [f"{c}_delta" for c in DIAG_COUNT_COLUMNS if f"{c}_delta" in spark_frame.columns]
    first_rows = spark_frame.groupby("meternumber", as_index=False).head(1)
    assert not first_rows[deltas].isna().to_numpy().any()
    assert (first_rows[deltas].to_numpy() == 0).all()


def test_a_register_reset_is_clamped_to_zero(spark, delivery_csv):
    """
    A negative difference means the register rolled over or the meter was reset,
    not that the condition un-happened. Negative deltas would read as a fault
    clearing itself.
    """
    sdf = read_pq_spark(spark, delivery_csv, PQConfig())
    col = "diag2_voltage_imbalance_count"
    # Force a reset: zero the register for the latest half of every meter's rows.
    from pyspark.sql import functions as F

    tampered = sdf.withColumn(
        col,
        F.when(F.col("gateway_time") > F.lit("2026-01-02"), F.lit(0.0)).otherwise(F.col(col)),
    )
    out = diag_increments_spark(tampered, PQConfig())
    worst = out.agg(F.min(f"{col}_delta").alias("m")).collect()[0]["m"]
    assert worst >= 0.0, f"a reset produced a negative delta ({worst})"


def test_non_cumulative_counts_pass_through_unchanged(spark, delivery_csv):
    """PQConfig.diag_counts_are_cumulative=False means the counts are already
    per-interval, so differencing them would be wrong."""
    cfg = PQConfig(diag_counts_are_cumulative=False)
    sdf = diag_increments_spark(read_pq_spark(spark, delivery_csv, cfg), cfg)
    got = sdf.select(
        "diag2_voltage_imbalance_count", "diag2_voltage_imbalance_count_delta"
    ).collect()
    assert got, "no rows"
    assert all(r[0] == r[1] for r in got)


# --------------------------------------------------------------------------
# the assumptions stay in one place
# --------------------------------------------------------------------------


def test_angle_sign_flows_from_pqconfig_into_the_spark_path(spark, delivery_csv):
    """
    The Spark path must read its convention from PQConfig, not hold a copy.
    Flipping the sign conjugates every phasor, which swaps I1 and I2 — so a
    path that ignored the config would return an unchanged i2_i1 here.
    """
    base = derive_all(read_pq_spark(spark, delivery_csv, PQConfig()), PQConfig())
    flipped_cfg = PQConfig(angle_sign=-1)
    flipped = derive_all(read_pq_spark(spark, delivery_csv, flipped_cfg), flipped_cfg)

    from pyspark.sql import functions as F

    a = base.agg(F.avg("i2_i1").alias("m")).collect()[0]["m"]
    b = flipped.agg(F.avg("i2_i1").alias("m")).collect()[0]["m"]
    assert not np.isclose(a, b), "angle_sign had no effect — the config is being ignored"


def test_low_current_floor_zeroes_the_ratios(spark, delivery_csv):
    """Below the floor the ratios are noise over noise, in both paths."""
    from pyspark.sql import functions as F

    cfg = PQConfig(low_current_floor=1e9)  # everything is 'dead'
    out = derive_all(read_pq_spark(spark, delivery_csv, cfg), cfg)
    row = out.agg(
        F.max(F.abs(F.col("i0_i1"))).alias("i0"), F.max(F.abs(F.col("i2_i1"))).alias("i2")
    ).collect()[0]
    assert row["i0"] == 0.0 and row["i2"] == 0.0
