"""
Spark smoke job — proves the container's Spark really runs, on this repo's data.

    docker compose -f docker-compose.dev.yaml run --rm spark python pipelines/smoke.py

Starting a JVM proves very little, so this exercises all three things a real job
needs and any one of which can be broken independently:

  1. READ    — a CSV through Spark's own reader, not pandas.
  2. SHUFFLE — a groupBy, which forces the planner and the shuffle machinery.
  3. WRITE   — Parquet to /lake, the step that fails on Windows without winutils
               and the reason this runs in a container at all.

It reads the SAME file ml/test_bed_models/fault_classifier.py trains from, via that module's own
constant, so the job cannot drift from the real training input — and importing
ml/ at all proves the repo is importable inside the image.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from pyspark.sql import SparkSession
from pyspark.sql import functions as F

# Repo root by MARKER FILE, not by counting parents — see the note in
# train_classifier_spark.py. `python pipelines/x.py` puts pipelines/ on
# sys.path, not the root, so without this `import ml` fails on a host run.
ROOT_DIR = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from ml.test_bed_models.fault_classifier import DEFAULT_TRAIN_CSV  # noqa: E402

# Absolute, so the job does not depend on the working directory the way a bare
# relative path handed to spark.read would. Spark accepts forward slashes on
# every platform, including Windows.
CSV_PATH = (ROOT_DIR / DEFAULT_TRAIN_CSV).as_posix()

# Named in docker-compose.dev.yaml. Spark does not read these itself — they are
# applied to the builder below, so the knobs are visible in compose rather than
# buried here. 200 shuffle partitions (Spark's default) on a few cores means 200
# tiny tasks whose scheduling costs more than the work.
SHUFFLE_PARTITIONS = os.environ.get("SPARK_SHUFFLE_PARTITIONS", "8")
DRIVER_MEMORY = os.environ.get("SPARK_DRIVER_MEMORY", "2g")
LAKE_ROOT = os.environ.get("LAKE_ROOT", "/lake")


def main() -> None:
    spark = (
        SparkSession.builder.appName("mafd-smoke")
        .master("local[*]")
        .config("spark.sql.shuffle.partitions", SHUFFLE_PARTITIONS)
        .config("spark.driver.memory", DRIVER_MEMORY)
        .getOrCreate()
    )
    spark.sparkContext.setLogLevel("WARN")

    print(f"spark   {spark.version}")
    print(f"master  {spark.sparkContext.master}")
    print(f"python  {os.environ.get('PYSPARK_PYTHON', '<default>')}")

    # 1. READ. inferSchema costs a second pass but tells us whether Spark read
    #    the numbers as numbers — a silent all-strings read is the usual CSV bug.
    df = spark.read.csv(CSV_PATH, header=True, inferSchema=True)
    numeric = [f.name for f in df.schema.fields if f.dataType.typeName() in {"double", "integer"}]
    print(f"\nread    {DEFAULT_TRAIN_CSV}")
    print(f"        {df.count()} rows x {len(df.columns)} columns, {len(numeric)} numeric")

    # 2. SHUFFLE. The label distribution is worth seeing anyway: a grossly
    #    imbalanced target is the first thing that would skew a classifier.
    print("\nfault types (groupBy — forces a shuffle):")
    counts = df.groupBy("target_fault_type").agg(F.count("*").alias("n")).orderBy(F.desc("n"))
    for row in counts.collect():
        print(f"        {row['target_fault_type']:<12} {row['n']}")

    # 3. WRITE. Parquet rather than CSV: columnar, typed, and the format every
    #    later job would read.
    out = f"{LAKE_ROOT}/_smoke/fault_type_counts"
    counts.write.mode("overwrite").parquet(out)
    back = spark.read.parquet(out)
    print(f"\nwrote   {out}")
    print(f"        read back {back.count()} rows — round trip OK")

    spark.stop()


if __name__ == "__main__":
    main()
