"""
pq_spark.py — the Power Lab PQ export's derivations, in Spark.

WHY THIS EXISTS
    ml/scripts/pq_loader.py reads a CSV into a pandas frame. The real delivery is
    ~30-50 GB across nine months, which pandas cannot hold. This module is the
    same derivations expressed as Spark column expressions, so the big file can
    be reduced once to Parquet and everything downstream (correlation study,
    pq_detector training) works on a frame that fits in memory.

    Spark REDUCES, pandas TRAINS. sklearn's IsolationForest does not improve past
    a few million rows, so there is no reason to push the model into Spark; the
    win is turning 50 GB of CSV into a few GB of typed, columnar Parquet.

ONE SOURCE OF TRUTH FOR THE ASSUMPTIONS
    Every number this module relies on comes from `PQConfig` in pq_loader, and
    every column group from pq_loader's constants. Nothing is re-declared here.
    That matters more than usual: the angle convention is unverified until real
    data lands, and a Spark path carrying its own copy of `angle_sign` would
    silently disagree with the pandas path the day someone corrects one of them.

    backend/tests/test_pq_spark.py pins that: it runs both paths over the same
    synthetic frame and asserts the derived columns match to 1e-9. If you change
    a derivation in one file, that test fails until you change the other.

WHAT IS NOT A STRAIGHT TRANSLATION
    `derive_sequence` and `derive_harmonics` are row-wise, so they port as plain
    column arithmetic. `diag_increments` is not: it differences a cumulative
    register per meter in time order, which needs a window function. That is the
    one place the two implementations look different rather than merely dialectal.

    pandas does the complex arithmetic with numpy's complex128. Spark has no
    complex type, so phasors are carried as explicit (real, imaginary) pairs and
    the Fortescue transform is written out. Same algebra, more characters.

USAGE
    .venv/Scripts/python.exe pipelines/pq_spark.py --csv data/power_lab/export.csv \
        --out C:/lake/pq

    Writes Parquet partitioned by feeder. On Windows this needs hadoop.dll
    beside winutils.exe in HADOOP_HOME/bin, or every write fails with
    UnsatisfiedLinkError at commit time.
"""

from __future__ import annotations

import math
import sys
import warnings
from pathlib import Path

from pyspark.sql import Column, DataFrame, SparkSession, Window
from pyspark.sql import functions as F

# Repo root by MARKER FILE, not by counting parents — `python pipelines/x.py`
# puts pipelines/ on sys.path rather than the root, so `import ml` fails without
# this. Same rule as pipelines/smoke.py and ml/scripts/pq_loader.py.
ROOT_DIR = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from ml.scripts.pq_loader import (  # noqa: E402
    DEFAULT_CONFIG,
    DERIVED_SEQUENCE_COLUMNS,
    DIAG_COUNT_COLUMNS,
    FUND_PAIRS,
    IDENTITY_COLUMNS,
    PHASES,
    PQConfig,
    expected_columns,
)

# The phase rotation operator a = 1∠120°, split into real and imaginary parts
# because Spark has no complex type. a² is its conjugate.
_A_RE = math.cos(2 * math.pi / 3)
_A_IM = math.sin(2 * math.pi / 3)

# Mirrors the 1e-9 guards in pq_loader.derive_sequence: below this a denominator
# is zero for our purposes and the ratio is defined as 0 rather than infinity.
_EPS = 1e-9


# --------------------------------------------------------------------------
# read
# --------------------------------------------------------------------------


def read_pq_spark(
    spark: SparkSession,
    path: str,
    config: PQConfig | None = None,
) -> DataFrame:
    """
    Read the export as Spark, with the same three quirks pq_loader handles.

    Read ALL COLUMNS AS STRINGS first, then cast by name. That looks wasteful and
    is not: it is a single scan (`inferSchema` costs a second pass over 50 GB),
    it keeps the header's own names so a column-order change cannot silently
    shift every value one column left, and it is the only way to strip the
    LEADING SPACE that 94 of the 98 delivered names carry.

    `meternumber` stays a string on purpose. Spark would infer it as a long and
    eat leading zeros, merging or splitting meter identities — the same damage
    pandas does, for the same reason.
    """
    cfg = config or DEFAULT_CONFIG

    # No schema and inferSchema off: every column arrives as a string, named by
    # the header, in one pass.
    df = spark.read.option("header", True).option("inferSchema", False).csv(path)
    df = df.toDF(*[c.strip() for c in df.columns])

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

    for c in df.columns:
        if c == "gateway_time":
            df = df.withColumn(c, F.to_timestamp(F.col(c)))
        elif c not in IDENTITY_COLUMNS:
            # cast() yields null on an unparseable value, which is the same
            # outcome as pandas' errors="coerce".
            df = df.withColumn(c, F.col(c).cast("double"))
    return df


# --------------------------------------------------------------------------
# complex helpers — numpy's complex128 by hand
# --------------------------------------------------------------------------


def _angle_radians(col: str, cfg: PQConfig) -> Column:
    """Reported angle -> radians, honouring PQConfig's unit and sign."""
    if cfg.angle_unit == "degrees":
        rad = F.radians(F.col(col))
    elif cfg.angle_unit == "radians":
        rad = F.col(col)
    else:
        raise ValueError(
            f"PQConfig.angle_unit must be 'degrees' or 'radians', got {cfg.angle_unit!r}"
        )
    return rad * F.lit(float(cfg.angle_sign))


def _phasor(quantity: str, phase: str, cfg: PQConfig) -> tuple[Column, Column]:
    """magnitude + angle -> (real, imaginary). The meter already did the DFT."""
    mag = F.col(f"phase_{phase}_{quantity}")
    ang = _angle_radians(f"phase_{phase}_{quantity}_angle", cfg)
    return mag * F.cos(ang), mag * F.sin(ang)


def _cmul(ar: float, ai: float, zr: Column, zi: Column) -> tuple[Column, Column]:
    """Multiply a Spark (re, im) pair by a Python complex constant."""
    return (
        F.lit(ar) * zr - F.lit(ai) * zi,
        F.lit(ar) * zi + F.lit(ai) * zr,
    )


def _sequence(
    pa: tuple[Column, Column],
    pb: tuple[Column, Column],
    pc: tuple[Column, Column],
) -> tuple[Column, Column, Column]:
    """
    Fortescue transform -> the MAGNITUDES |X0|, |X1|, |X2|.

    Only magnitudes are returned because nothing downstream uses the sequence
    angles; carrying six more columns through a 50 GB job to drop them later is
    not free.
    """
    third = F.lit(1.0 / 3.0)

    z0r = (pa[0] + pb[0] + pc[0]) * third
    z0i = (pa[1] + pb[1] + pc[1]) * third

    ab_r, ab_i = _cmul(_A_RE, _A_IM, pb[0], pb[1])  # a  * b
    a2c_r, a2c_i = _cmul(_A_RE, -_A_IM, pc[0], pc[1])  # a² * c
    z1r = (pa[0] + ab_r + a2c_r) * third
    z1i = (pa[1] + ab_i + a2c_i) * third

    a2b_r, a2b_i = _cmul(_A_RE, -_A_IM, pb[0], pb[1])  # a² * b
    ac_r, ac_i = _cmul(_A_RE, _A_IM, pc[0], pc[1])  # a  * c
    z2r = (pa[0] + a2b_r + ac_r) * third
    z2i = (pa[1] + a2b_i + ac_i) * third

    def mag(re: Column, im: Column) -> Column:
        return F.sqrt(re * re + im * im)

    return mag(z0r, z0i), mag(z1r, z1i), mag(z2r, z2i)


def _nema_unbalance(a: Column, b: Column, c: Column) -> Column:
    """NEMA percent unbalance: max deviation from the mean, over the mean."""
    avg = (a + b + c) / F.lit(3.0)
    dev = F.greatest(F.abs(a - avg), F.abs(b - avg), F.abs(c - avg))
    return F.when(avg > F.lit(_EPS), dev / avg * F.lit(100.0)).otherwise(F.lit(0.0))


def _finite(col: str) -> Column:
    """
    Non-finite -> null, so no downstream consumer ever sees an infinity.

    pq_loader replaces inf with NaN for the same reason (System_Architecture
    section 11 records the corruption that biased the testbed when it did not).
    Spark's null is the closer analogue, and it arrives back in pandas as NaN,
    so the two paths agree once the data is collected.
    """
    c = F.col(col)
    return F.when(c.isNull() | F.isnan(c) | F.abs(c).eqNullSafe(F.lit(float("inf"))), None).otherwise(c)


# --------------------------------------------------------------------------
# derivations
# --------------------------------------------------------------------------


def derive_sequence_spark(df: DataFrame, config: PQConfig | None = None) -> DataFrame:
    """
    Symmetrical components and unbalance — the columns that carry fault signal.

    Mirrors ml/scripts/pq_loader.derive_sequence column for column. i0_i1 and
    i2_i1 are the two that respond to unbalanced faults, which are the majority
    of what happens on a feeder.
    """
    cfg = config or DEFAULT_CONFIG

    v = {p: _phasor("voltage", p, cfg) for p in PHASES}
    i = {p: _phasor("current", p, cfg) for p in PHASES}

    v0, v1, v2 = _sequence(v["a"], v["b"], v["c"])
    i0, i1, i2 = _sequence(i["a"], i["b"], i["c"])

    out = df.withColumns(
        {
            "v0_mag": v0,
            "v1_mag": v1,
            "v2_mag": v2,
            "i0_mag": i0,
            "i1_mag": i1,
            "i2_mag": i2,
        }
    )

    v1m = F.col("v1_mag")
    i1m = F.col("i1_mag")
    # The low-current guard: on a near-dead phase the ratios are noise over
    # noise. Mirrors PQConfig.low_current_floor on the pandas side.
    dead = i1m < F.lit(float(cfg.low_current_floor))

    out = out.withColumns(
        {
            "v0_v1": F.when(v1m > F.lit(_EPS), F.col("v0_mag") / v1m).otherwise(F.lit(0.0)),
            "v2_v1": F.when(v1m > F.lit(_EPS), F.col("v2_mag") / v1m).otherwise(F.lit(0.0)),
            "i0_i1": F.when(dead, F.lit(0.0)).otherwise(
                F.when(i1m > F.lit(_EPS), F.col("i0_mag") / i1m).otherwise(F.lit(0.0))
            ),
            "i2_i1": F.when(dead, F.lit(0.0)).otherwise(
                F.when(i1m > F.lit(_EPS), F.col("i2_mag") / i1m).otherwise(F.lit(0.0))
            ),
        }
    )

    va, vb, vc = (F.col(f"phase_{p}_voltage") for p in PHASES)
    ia, ib, ic = (F.col(f"phase_{p}_current") for p in PHASES)
    base = F.lit(float(cfg.nominal_voltage_ln))

    derived = {
        "vunb_pct": _nema_unbalance(va, vb, vc),
        "iunb_pct": _nema_unbalance(ia, ib, ic),
        # The meter's imputed_neutral_current should equal |Ia+Ib+Ic| = 3|I0|.
        # Keeping both is what lets the angle convention be checked at all.
        "neutral_current_calc": F.lit(3.0) * F.col("i0_mag"),
        "phase_a_voltage_pu": va / base,
        "v_min_pu": F.least(va, vb, vc) / base,
        "v_max_pu": F.greatest(va, vb, vc) / base,
    }
    if "imputed_neutral_current" in df.columns:
        derived["neutral_residual"] = F.lit(3.0) * F.col("i0_mag") - F.col(
            "imputed_neutral_current"
        )
    else:
        derived["neutral_residual"] = F.lit(None).cast("double")
    out = out.withColumns(derived)

    present = [c for c in DERIVED_SEQUENCE_COLUMNS if c in out.columns]
    return out.withColumns({c: _finite(c) for c in present})


def derive_harmonics_spark(df: DataFrame) -> DataFrame:
    """
    Harmonic content for each of the 15 fundamental/with-harmonics pairs.

    harmonic = (fundamental + harmonics) - (fundamental only). The meter reports
    both halves already, so this costs one subtraction and is not otherwise in
    the file.
    """
    new = {
        name: F.col(with_harm) - F.col(fund_only)
        for with_harm, fund_only, name in FUND_PAIRS
        if with_harm in df.columns and fund_only in df.columns
    }
    return df.withColumns(new) if new else df


def diag_increments_spark(df: DataFrame, config: PQConfig | None = None) -> DataFrame:
    """
    Cumulative diag registers -> per-interval increments.

    THE ONE DERIVATION THAT IS NOT ROW-WISE. The counts are lifetime registers,
    so an interval's activity is the difference from the previous reading FOR
    THAT METER IN TIME ORDER — a window function, where pandas uses groupby+diff.

    A negative difference means the register rolled over or the meter was reset,
    not that the condition un-happened, so it is clamped to 0. The first row of
    each meter has no predecessor and becomes 0 rather than null, so a downstream
    trigger cannot fire on a missing value.
    """
    cfg = config or DEFAULT_CONFIG
    present = [c for c in DIAG_COUNT_COLUMNS if c in df.columns]
    if not present:
        return df

    if not cfg.diag_counts_are_cumulative:
        return df.withColumns({f"{c}_delta": F.col(c) for c in present})

    keys = [c for c in ("feedername", "meternumber") if c in df.columns]
    if not keys or "gateway_time" not in df.columns:
        raise ValueError(
            "diag_increments_spark needs feedername/meternumber and gateway_time to "
            "difference a cumulative register per meter in time order."
        )

    w = Window.partitionBy(*keys).orderBy("gateway_time")
    deltas = {}
    for c in present:
        diff = F.col(c) - F.lag(F.col(c)).over(w)
        deltas[f"{c}_delta"] = F.coalesce(F.greatest(diff, F.lit(0.0)), F.lit(0.0))
    return df.withColumns(deltas)


# --------------------------------------------------------------------------
# the job
# --------------------------------------------------------------------------


def derive_all(df: DataFrame, config: PQConfig | None = None) -> DataFrame:
    """Every derivation, in the order ml/scripts/pq_loader.load_pq applies them."""
    cfg = config or DEFAULT_CONFIG
    return diag_increments_spark(derive_harmonics_spark(derive_sequence_spark(df, cfg)), cfg)


def ingest(
    spark: SparkSession,
    csv_path: str,
    out_path: str,
    config: PQConfig | None = None,
    *,
    partition_by: str | None = "feedername",
) -> DataFrame:
    """
    CSV -> derived -> Parquet. The reduction step the whole module is for.

    Partitioned by feeder because that is how the data is read back: a study or a
    training run looks at one feeder at a time, and partition pruning then skips
    the rest without decompressing it.
    """
    cfg = config or DEFAULT_CONFIG
    df = derive_all(read_pq_spark(spark, csv_path, cfg), cfg)
    writer = df.write.mode("overwrite")
    if partition_by and partition_by in df.columns:
        writer = writer.partitionBy(partition_by)
    writer.parquet(out_path)
    return df


def build_session(app_name: str = "mafd-pq", shuffle_partitions: str = "8") -> SparkSession:
    """A local session with the shuffle width turned down to something sane."""
    return (
        SparkSession.builder.appName(app_name)
        .master("local[*]")
        .config("spark.sql.shuffle.partitions", shuffle_partitions)
        .getOrCreate()
    )


def main() -> None:
    import argparse
    import os

    ap = argparse.ArgumentParser(description="Reduce a Power Lab PQ export to derived Parquet.")
    ap.add_argument("--csv", required=True, help="Path to the Power Lab power-quality export")
    ap.add_argument("--out", help="Parquet output path (default: $LAKE_ROOT/pq)")
    ap.add_argument("--no-partition", action="store_true", help="Do not partition by feeder")
    args = ap.parse_args()

    out = args.out or f"{os.environ.get('LAKE_ROOT', '/lake')}/pq"
    spark = build_session()
    spark.sparkContext.setLogLevel("WARN")
    try:
        df = ingest(
            spark,
            args.csv,
            out,
            partition_by=None if args.no_partition else "feedername",
        )
        print(f"[pq_spark] wrote {out}")
        print(f"[pq_spark] {len(df.columns)} columns")
        back = spark.read.parquet(out)
        print(f"[pq_spark] read back {back.count()} rows")
    finally:
        spark.stop()


if __name__ == "__main__":
    main()
