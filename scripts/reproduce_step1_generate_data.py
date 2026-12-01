"""
reproduce_step1_generate_data.py
=================================
Generate the synthetic training and validation datasets used in the MAFD paper.

This script keeps the exact publication workflow intact while making the dataset
specification explicit and easy to extend.
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
GEN_SCRIPT = REPO_ROOT / "scripts" / "generate_normal_data.py"
OUT_DIR = REPO_ROOT / "data" / "generated"
OUT_DIR.mkdir(parents=True, exist_ok=True)

BUS13_CSV = REPO_ROOT / "data" / "testbed" / "013 Bus Fault Analysis Batch (mod).csv"
BUS34_CSV = REPO_ROOT / "data" / "testbed" / "034 Bus Fault Analysis Batch (orig)" / "dataset_table.csv"


@dataclass(frozen=True)
class DatasetSpec:
    feeder_csv: Path
    n_normal: int
    fault_ratio: float
    seed: int
    output_name: str
    description: str


DATASETS: list[DatasetSpec] = [
    DatasetSpec(BUS13_CSV, 4000, 0.00, 42, "normal_train_013.csv", "13-bus training set (normal only, seed 42)"),
    DatasetSpec(BUS13_CSV, 2000, 0.15, 99, "validation_013.csv", "13-bus validation set (15% faults, seed 99)"),
    DatasetSpec(BUS34_CSV, 4000, 0.00, 42, "normal_train_034.csv", "34-bus training set (normal only, seed 42)"),
    DatasetSpec(BUS34_CSV, 2000, 0.15, 99, "validation_034.csv", "34-bus validation set (15% faults, seed 99)"),
]


def generate_dataset(spec: DatasetSpec) -> None:
    output_path = OUT_DIR / spec.output_name
    print(f"\n[step1] Generating: {spec.description}")
    print(f"        -> {output_path.relative_to(REPO_ROOT)}")

    command = [
        sys.executable,
        str(GEN_SCRIPT),
        "--csv",
        str(spec.feeder_csv),
        "--n-normal",
        str(spec.n_normal),
        "--fault-ratio",
        str(spec.fault_ratio),
        "--out",
        str(output_path),
        "--seed",
        str(spec.seed),
    ]

    result = subprocess.run(command, capture_output=True, text=True)
    print(result.stdout.strip())
    if result.returncode != 0:
        print("[ERROR]", result.stderr[:400], file=sys.stderr)
        sys.exit(result.returncode)


def main() -> None:
    print("=" * 60)
    print("MAFD — Step 1: Dataset generation")
    print("=" * 60)

    for dataset in DATASETS:
        generate_dataset(dataset)

    print("\n[step1] All datasets written to data/generated/")


if __name__ == "__main__":
    main()
