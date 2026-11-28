"""
event_frequency.py — what events each feeder logs, and how often.

    .venv/Scripts/python.exe scripts/event_frequency.py --csv data/power_lab/meter_events.csv
    .venv/Scripts/python.exe scripts/event_frequency.py --synthetic   # see the shape now

WHAT THIS ANSWERS
    For every feeder in the event log: which event codes appear, how many times
    each one fired, and how that compares with the other feeders. It is a
    census, not a model — no thresholds, no labels, nothing inferred.



THE THREE THINGS THAT MAKE A COUNT MISLEADING
  1. HOUSEKEEPING IS COUNTED HERE. The loader drops
     NIC_FIRST_TIME_SET_AFTER_BOOT by default because it is noise for labelling.
     A census that silently omits a code is wrong, so this script forces
     drop_housekeeping=False. Expect codes the labelling path never shows you.

  2. RAW COUNTS ARE NOT COMPARABLE BETWEEN FEEDERS. A feeder with 400 meters
     logs more of everything than one with 40. Every table therefore carries
     per-meter and per-share figures beside the count. If one feeder's share of
     a code is 10x another's, that is a finding; if its count is 10x, that may
     just be its size.

  3. SET AND CLEAR BOTH COUNT AS EVENTS. A condition that opened and closed
     logs two lines. For "how many times did this condition happen", read the
     `set` column in the family roll-up, not the total.

OUTPUT
    Markdown tables to stdout, and with --out DIR the same tables as CSVs:
    feeder_summary.csv, events_by_feeder.csv, event_matrix.csv, family_matrix.csv,
    event_spread.csv.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

ROOT_DIR = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from ml.scripts.event_loader import (  # noqa: E402
    EventConfig,
    read_event_log,
    synthesize_event_log,
)

FEEDER = "feedername"
CODE = "event_code"


# --------------------------------------------------------------------------- #
# formatting
# --------------------------------------------------------------------------- #
def _fmt(v: object) -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "-"
    # bool before int: bool IS an int in Python, so the thousands-separator
    # branch below would render a flag column as 0 / 1 instead of yes / no.
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, float):
        return f"{v:,.2f}" if abs(v) < 1000 else f"{v:,.0f}"
    if isinstance(v, int):
        return f"{v:,}"
    return str(v)


def _md_table(df: pd.DataFrame, max_rows: int | None = None) -> str:
    """Markdown table without pulling in `tabulate`, which is not a dependency."""
    shown = df if max_rows is None else df.head(max_rows)
    cols = [str(c) for c in shown.columns]
    body = [[_fmt(v) for v in row] for row in shown.itertuples(index=False)]
    # strict=True on purpose: every row must have exactly one cell per column,
    # so a mismatch is a bug in a frame above, not something to pad over.
    widths = [
        max([len(cols[i])] + [r[i] and len(r[i]) or 0 for r in body]) for i in range(len(cols))
    ]
    out = [
        "| " + " | ".join(c.ljust(w) for c, w in zip(cols, widths, strict=True)) + " |",
        "|" + "|".join("-" * (w + 2) for w in widths) + "|",
    ]
    out += [
        "| " + " | ".join(v.ljust(w) for v, w in zip(r, widths, strict=True)) + " |" for r in body
    ]
    if max_rows is not None and len(df) > max_rows:
        out.append(f"\n_({len(df) - max_rows} more rows; full table in the CSV)_")
    return "\n".join(out)


def _h(title: str) -> None:
    print(f"\n\n## {title}\n")


# --------------------------------------------------------------------------- #
# the census
# --------------------------------------------------------------------------- #
def feeder_summary(df: pd.DataFrame) -> pd.DataFrame:
    """One row per feeder: size, span, and how much it logs."""
    g = df.groupby(FEEDER, observed=True)
    out = pd.DataFrame(
        {
            "events": g.size(),
            "distinct_codes": g[CODE].nunique(),
            "meters": g["meter_id"].nunique(),
            "first_event": g["event_time"].min(),
            "last_event": g["event_time"].max(),
        }
    )
    # Per-meter is the comparable number; see note 2 in the module docstring.
    out["events_per_meter"] = (out["events"] / out["meters"]).where(out["meters"] > 0)
    span_days = (out["last_event"] - out["first_event"]).dt.total_seconds() / 86400.0
    out["span_days"] = span_days
    out["events_per_meter_per_day"] = (out["events_per_meter"] / span_days).where(span_days > 0)
    return out.reset_index().sort_values("events", ascending=False)


def events_by_feeder(df: pd.DataFrame) -> pd.DataFrame:
    """The main answer: every (feeder, event code) pair with its count and share."""
    out = (
        df.groupby([FEEDER, CODE, "family", "polarity"], observed=True)
        .size()
        .reset_index(name="count")
    )
    totals = out.groupby(FEEDER, observed=True)["count"].transform("sum")
    out["pct_of_feeder"] = 100.0 * out["count"] / totals

    meters = df.groupby(FEEDER, observed=True)["meter_id"].nunique()
    out["per_meter"] = out["count"] / out[FEEDER].map(meters)

    return out.sort_values([FEEDER, "count"], ascending=[True, False]).reset_index(drop=True)


def _matrix(df: pd.DataFrame, index: str) -> pd.DataFrame:
    """Rows = event code (or family), columns = feeder, values = count."""
    m = pd.crosstab(df[index], df[FEEDER])
    m["TOTAL"] = m.sum(axis=1)
    m["feeders_seen"] = (m.drop(columns="TOTAL") > 0).sum(axis=1)
    return m.sort_values("TOTAL", ascending=False).reset_index()


def family_rollup(df: pd.DataFrame) -> pd.DataFrame:
    """
    Family x feeder, split by polarity.

    `set` is the count of condition STARTS -- the number to read for "how often
    did this happen". total counts SET and CLEAR lines both.
    """
    out = (
        df.groupby([FEEDER, "family", "polarity"], observed=True)
        .size()
        .unstack("polarity", fill_value=0)
        .reset_index()
    )
    value_cols = [c for c in out.columns if c not in (FEEDER, "family")]
    out["total"] = out[value_cols].sum(axis=1)
    return out.sort_values([FEEDER, "total"], ascending=[True, False]).reset_index(drop=True)


def event_spread(df: pd.DataFrame) -> pd.DataFrame:
    """
    Per event code: is it everywhere, or is it one feeder's problem?

    `concentration` is the largest single feeder's share of that code. Near 1.0
    on a code with a meaningful count means it is localised, which is the thing
    worth chasing -- not the codes every feeder logs equally.
    """
    per = df.groupby([CODE, FEEDER], observed=True).size().rename("count").reset_index()
    tot = per.groupby(CODE, observed=True)["count"].sum().rename("total")
    top = per.loc[per.groupby(CODE, observed=True)["count"].idxmax()].set_index(CODE)

    out = pd.DataFrame(
        {
            "total": tot,
            "feeders_seen": per.groupby(CODE, observed=True)[FEEDER].nunique(),
            "top_feeder": top[FEEDER],
            "top_feeder_count": top["count"],
            "family": df.groupby(CODE, observed=True)["family"].first(),
        }
    )
    out["concentration"] = out["top_feeder_count"] / out["total"]
    out["unique_to_one_feeder"] = out["feeders_seen"] == 1
    return out.sort_values("total", ascending=False).reset_index()


# --------------------------------------------------------------------------- #
# integrity: say what was read before saying what it means
# --------------------------------------------------------------------------- #
def integrity_report(df: pd.DataFrame, expect_feeders: int | None) -> list[str]:
    notes: list[str] = []
    n_feeders = df[FEEDER].nunique()
    notes.append(f"rows parsed            : {len(df):,}")
    notes.append(f"distinct feeders       : {n_feeders}")
    notes.append(f"distinct event codes   : {df[CODE].nunique()}")
    notes.append(f"distinct meters        : {df['meter_id'].nunique():,}")

    if expect_feeders is not None and n_feeders != expect_feeders:
        notes.append(
            f"!! expected {expect_feeders} feeders, found {n_feeders}. Check the feeder "
            f"field for whitespace or case variants before trusting any table below: "
            f"{sorted(df[FEEDER].dropna().unique().tolist())}"
        )

    unknown = df[df["family"] == "unknown"][CODE].value_counts()
    if len(unknown):
        notes.append(
            f"!! {len(unknown)} event code(s) not in event_loader's code families, "
            f"{int(unknown.sum()):,} rows. They are COUNTED but unclassified -- add them "
            f"to the right set in ml/scripts/event_loader.py:\n    "
            + ", ".join(f"{c} ({n:,})" for c, n in unknown.items())
        )

    bad_time = int(df["event_time"].isna().sum())
    if bad_time:
        notes.append(f"!! {bad_time:,} row(s) have an unparseable timestamp (counts still valid)")

    blank = int(df[FEEDER].isna().sum() + (df[FEEDER].astype("string").str.strip() == "").sum())
    if blank:
        notes.append(f"!! {blank:,} row(s) have no feeder name and are grouped as-is")
    return notes


def _synthetic(n_feeders: int, cfg: EventConfig) -> list[str]:
    """
    Fake log across several feeders, so the tables can be seen before data access.

    synthesize_event_log() hardcodes one feeder, so each feeder is generated
    with its own seed and the leading field rewritten. Deliberately uneven:
    feeder sizes differ, which is what makes the per-meter columns matter.
    NO FINDING FROM THIS IS REAL.
    """
    lines: list[str] = []
    for i in range(n_feeders):
        raw = synthesize_event_log(
            n_meters=3 + 2 * i,
            n_episodes=20 + 15 * i,
            seed=11 + i,
            config=cfg,
        )
        name = f"FEEDER {i + 1}"
        for line in raw:
            head, _, rest = line.partition(cfg.delimiter)
            lines.append(f"{name}{cfg.delimiter}{rest}" if rest else head)
    return lines


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--csv", type=Path, help="the meter_events-*.csv event log")
    src.add_argument(
        "--synthetic",
        action="store_true",
        help="run on a generated multi-feeder log (plumbing only, findings are not real)",
    )
    ap.add_argument("--feeders", type=int, default=6, help="how many feeders you expect (default 6)")
    ap.add_argument("--top", type=int, default=40, help="rows to print per table (CSVs are full)")
    ap.add_argument("--out", type=Path, help="directory to write the CSVs into")
    ap.add_argument("--delimiter", default="|", help="field separator (default '|')")
    ap.add_argument("--has-header", action="store_true", help="the file has a header row")
    args = ap.parse_args(argv)

    # drop_housekeeping=False: a census counts every code. See note 1 above.
    cfg = EventConfig(
        delimiter=args.delimiter,
        has_header=args.has_header,
        drop_housekeeping=False,
    )

    if args.synthetic:
        tmp = Path(ROOT_DIR) / ".event_frequency_synthetic.log"
        tmp.write_text("\n".join(_synthetic(args.feeders, cfg)), encoding="utf-8")
        try:
            df = read_event_log(tmp, config=cfg)
        finally:
            tmp.unlink(missing_ok=True)
        print("# Event frequency by feeder - SYNTHETIC")
        print("\n> Generated data. The shape is real, the numbers are not.")
    else:
        df = read_event_log(args.csv, config=cfg)
        print(f"# Event frequency by feeder - {args.csv.name}")

    if df.empty:
        print("\nNo rows parsed. Check --delimiter and --has-header against the file.")
        return 1

    _h("Integrity")
    print("```")
    print("\n".join(integrity_report(df, args.feeders)))
    print("```")

    summary = feeder_summary(df)
    by_feeder = events_by_feeder(df)
    matrix = _matrix(df, CODE)
    fam_matrix = _matrix(df, "family")
    families = family_rollup(df)
    spread = event_spread(df)

    _h("Feeders")
    print(_md_table(summary))

    _h("Event codes x feeder (counts)")
    print("Rows are event codes, columns feeders. `feeders_seen` is how many feeders log it at all.\n")
    print(_md_table(matrix, args.top))

    _h("Families x feeder")
    print(_md_table(fam_matrix))

    _h("Family by polarity, per feeder")
    print("Read `set` for how many times a condition STARTED; `total` counts SET and CLEAR both.\n")
    print(_md_table(families, args.top))

    _h("Spread - everywhere, or one feeder's problem?")
    print(
        "`concentration` is the biggest feeder's share of that code. Near 1.00 with a "
        "real count = localised.\n"
    )
    print(_md_table(spread, args.top))

    _h("Every event, per feeder")
    for feeder, chunk in by_feeder.groupby(FEEDER, observed=True):
        print(f"\n### {feeder}  ({int(chunk['count'].sum()):,} events, {len(chunk)} codes)\n")
        print(_md_table(chunk.drop(columns=[FEEDER]), args.top))

    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        for name, frame in [
            ("feeder_summary", summary),
            ("events_by_feeder", by_feeder),
            ("event_matrix", matrix),
            ("family_matrix", fam_matrix),
            ("family_by_polarity", families),
            ("event_spread", spread),
        ]:
            frame.to_csv(args.out / f"{name}.csv", index=False)
        print(f"\n\nWrote 6 CSVs to {args.out.resolve()}")
        if not args.synthetic:
            print(
                "NOTE: these are derived from the Power Lab delivery. Keep them out of git "
                "(*.csv is already ignored repo-wide)."
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
