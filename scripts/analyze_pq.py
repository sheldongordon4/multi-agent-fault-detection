"""
analyze_pq.py — the feature study for the Power Lab power-quality export.

THE QUESTION THIS ANSWERS
    Of the 98 delivered columns plus the ~30 this repo derives from them, which
    ones actually carry information about a fault or an adverse condition? That
    decides what a model on this data should be trained on, and it is not
    answerable by reading the header: it needs the data.

    So this script is written to be RUN, not read. Point it at the export and it
    writes a set of CSVs and a report.md you can act on.

WHAT IT DOES, IN ORDER
    1. PROFILE       rows, meters, span, missingness, constant and near-constant
                     columns. Catches a column that is always zero on this
                     feeder before you spend a week on it.
    2. CONVENTIONS   the PQConfig assumptions, checked against the data itself
                     (ml/scripts/pq_loader.check_angle_convention / validate_ranges /
                     interval_report). READ THIS SECTION FIRST — if the angle
                     convention is wrong, every sequence feature below it is
                     meaningless, and nothing else in the report will say so.
    3. COLLINEARITY  Spearman, not Pearson: PQ data is skewed and its
                     relationships are monotone but not linear. Reports pairs
                     above --collinear and greedily prunes to an independent set.
                     Expect this to be brutal — the 15 fund_only/fund_harmonics
                     pairs are near-duplicates by construction, and apparent kVA
                     is nearly kW whenever the power factor is steady.
    4. ASSOCIATION   per diag flag, each feature ranked by single-feature AUC
                     (how well that column alone separates the flag) and by
                     mutual information (which also catches non-monotone
                     relationships that AUC misses).
    5. IMPORTANCE    a RandomForest per flag with permutation importance, run
                     TWICE: once with every feature, once with the
                     definitionally-related columns removed. See the warning
                     below — this is the heart of the script.
    6. UNSUPERVISED  IsolationForest on the pruned features, then crossed
                     against the meter's own flags. The interesting cell is
                     "anomalous but no flag raised": that is what a model buys
                     you over the meter's fixed thresholds, and if it is empty
                     the model is not earning its place.

THE WARNING, BECAUSE IT DECIDES HOW TO READ EVERYTHING BELOW STAGE 4
    The only labels in this export are the meter's own diag flags, and those
    flags are THRESHOLD FUNCTIONS of other columns in the same row. THD is high,
    so diag5 is raised. Predicting diag5 from THD therefore looks like a
    spectacular result and teaches you nothing about faults — it recovers the
    meter's configured threshold, which you could have read off a spec sheet.

    That is not useless, but it is a different thing, so this script separates
    the two:
      - WITH definitional columns -> you learn the meter's thresholds.
        A near-perfect AUC here is expected, not a discovery.
      - WITHOUT them -> you learn whether anything ELSE anticipates the
        condition: load, demand pattern, imbalance, time of day, a neighbouring
        phase. THAT is a real predictive signal and the only honest basis for
        training a fault model on this data.
    Read the "without" table first. It is the shorter and more useful one.

    And remember what these labels are NOT: none of the eight is a short-circuit
    fault. Nothing here learns to classify SLG/LL/LLG/LLL, because this export
    cannot see them (docs/Power_Lab_PQ_Data.md). It learns adverse CONDITIONS.

USAGE
    .venv/Scripts/python.exe scripts/analyze_pq.py --synthetic 4000     # today
    .venv/Scripts/python.exe scripts/analyze_pq.py --csv path/to.csv    # with data
"""

from __future__ import annotations

import argparse
import json
import sys
import textwrap
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

ROOT_DIR = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from ml.scripts.pq_loader import (  # noqa: E402
    DIAG_CONDITIONS,
    DIAG_DEFINITIONAL_COLUMNS,
    DIAG_FLAG_COLUMNS,
    PQConfig,
    active_diags,
    check_angle_convention,
    derive_harmonics,
    derive_sequence,
    diag_increments,
    interval_report,
    load_pq,
    pq_feature_columns,
    synthesize_pq_frame,
    validate_ranges,
)

# A flag needs at least this many examples of BOTH classes before a model on it
# means anything. Below it, a 0.99 AUC is one lucky split.
MIN_MINORITY = 30


# --------------------------------------------------------------------------
# 1. profile
# --------------------------------------------------------------------------


def profile(df: pd.DataFrame, feature_cols: list[str]) -> pd.DataFrame:
    """Per-column completeness, spread and distinctness."""
    rows = []
    for c in feature_cols:
        s = pd.to_numeric(df[c], errors="coerce")
        nonnull = s.notna().sum()
        rows.append(
            {
                "column": c,
                "missing_pct": 100.0 * (1 - nonnull / max(len(df), 1)),
                "n_unique": int(s.nunique(dropna=True)),
                "min": float(s.min()) if nonnull else np.nan,
                "median": float(s.median()) if nonnull else np.nan,
                "max": float(s.max()) if nonnull else np.nan,
                "std": float(s.std()) if nonnull > 1 else np.nan,
                # Coefficient of variation: flags a column that is technically
                # varying but carries no usable spread.
                "cv": (
                    float(s.std() / abs(s.mean()))
                    if nonnull > 1 and s.mean() not in (0, np.nan) and abs(s.mean()) > 1e-12
                    else np.nan
                ),
            }
        )
    out = pd.DataFrame(rows)
    out["verdict"] = np.where(
        out["n_unique"] <= 1,
        "CONSTANT — drop",
        np.where(out["missing_pct"] > 50, "mostly missing", ""),
    )
    return out.sort_values(["verdict", "column"], ascending=[False, True])


# --------------------------------------------------------------------------
# 3. collinearity
# --------------------------------------------------------------------------


def collinearity(
    df: pd.DataFrame, feature_cols: list[str], threshold: float = 0.95
) -> tuple[pd.DataFrame, pd.DataFrame, list[str]]:
    """
    Spearman correlation, the redundant pairs, and a pruned feature set.

    Spearman rather than Pearson because these quantities are skewed and related
    monotonically rather than linearly — a Pearson matrix on raw PQ data
    understates exactly the relationships that matter.

    The prune is greedy and deterministic: walk the pairs from most to least
    correlated and drop the member of each pair that is itself correlated with
    more of the remaining columns. That keeps the more independent of two
    near-duplicates instead of whichever happened to be alphabetically first.
    """
    usable = [c for c in feature_cols if df[c].nunique(dropna=True) > 1]
    X = df[usable].apply(pd.to_numeric, errors="coerce")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        corr = X.corr(method="spearman")

    pairs = []
    cols = list(corr.columns)
    for i, a in enumerate(cols):
        for b in cols[i + 1 :]:
            r = corr.loc[a, b]
            if pd.notna(r) and abs(r) >= threshold:
                pairs.append({"a": a, "b": b, "spearman": float(r)})
    pair_df = pd.DataFrame(pairs).sort_values("spearman", key=abs, ascending=False)

    degree = {c: 0 for c in cols}
    for p in pairs:
        degree[p["a"]] += 1
        degree[p["b"]] += 1
    dropped: set[str] = set()
    for p in pair_df.to_dict("records"):
        a, b = p["a"], p["b"]
        if a in dropped or b in dropped:
            continue
        dropped.add(a if degree[a] >= degree[b] else b)
    kept = [c for c in usable if c not in dropped]
    return corr, pair_df, kept


# --------------------------------------------------------------------------
# 4. association
# --------------------------------------------------------------------------


def association(df: pd.DataFrame, feature_cols: list[str], flag: str) -> pd.DataFrame:
    """
    Rank features by how well each ALONE separates this flag.

    Two measures, because they fail differently:
      - AUC: how well the raw column ranks flagged rows above unflagged ones.
        Directional and very interpretable ("THD alone separates diag5 at 0.94")
        but blind to a U-shaped relationship, where both extremes are bad.
      - Mutual information: catches that U-shape, but gives no direction and is
        harder to read.
    A feature that scores high on MI and ~0.5 on AUC is non-monotone and worth
    looking at directly — that combination is the main thing this table is for.
    """
    from sklearn.feature_selection import mutual_info_classif
    from sklearn.metrics import roc_auc_score

    y = pd.to_numeric(df[flag], errors="coerce").fillna(0).astype(int).to_numpy()
    usable = [c for c in feature_cols if df[c].nunique(dropna=True) > 1]
    X = df[usable].apply(pd.to_numeric, errors="coerce")
    X = X.fillna(X.median(numeric_only=True))

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        mi = mutual_info_classif(X.to_numpy(), y, discrete_features=False, random_state=0)

    rows = []
    for col, mi_val in zip(usable, mi, strict=True):
        v = X[col].to_numpy()
        try:
            auc = float(roc_auc_score(y, v))
        except ValueError:
            auc = np.nan
        pos = v[y == 1]
        neg = v[y == 0]
        rows.append(
            {
                "feature": col,
                # 0.5 = useless either way; 1.0 = perfectly separating in one
                # direction or the other.
                "auc_separation": abs(auc - 0.5) * 2 + 0.5 if pd.notna(auc) else np.nan,
                "auc_raw": auc,
                "direction": ("higher when flagged" if auc > 0.5 else "lower when flagged")
                if pd.notna(auc)
                else "",
                "mutual_info": float(mi_val),
                "median_flagged": float(np.median(pos)) if pos.size else np.nan,
                "median_clear": float(np.median(neg)) if neg.size else np.nan,
                "definitional": col in set(DIAG_DEFINITIONAL_COLUMNS.get(flag, [])),
            }
        )
    return pd.DataFrame(rows).sort_values("auc_separation", ascending=False)


# --------------------------------------------------------------------------
# 5. multivariate importance
# --------------------------------------------------------------------------


def _split(df: pd.DataFrame, y: np.ndarray, how: str):
    """
    Train/test indices that do not leak.

    A random split leaks badly here: consecutive intervals from one meter are
    nearly identical, so the model can memorize a meter rather than learn a
    condition and still score well. 'group' holds whole meters out; 'time'
    trains on the earlier span and tests on the later one, which is the honest
    test if you intend to deploy this. 'random' is offered only for comparison.
    """
    from sklearn.model_selection import GroupShuffleSplit, train_test_split

    n = len(df)
    if how == "group" and "meternumber" in df.columns and df["meternumber"].nunique() >= 4:
        groups = df["meternumber"].to_numpy()
        gss = GroupShuffleSplit(n_splits=1, test_size=0.3, random_state=0)
        tr, te = next(gss.split(np.zeros(n), y, groups))
        if y[tr].sum() >= 5 and y[te].sum() >= 5:
            return tr, te, "group (whole meters held out)"
    if how in ("group", "time") and "gateway_time" in df.columns:
        order = np.argsort(df["gateway_time"].to_numpy())
        cut = int(0.7 * n)
        tr, te = order[:cut], order[cut:]
        if y[tr].sum() >= 5 and y[te].sum() >= 5:
            return tr, te, "time (earlier 70% train, later 30% test)"
    tr, te = train_test_split(np.arange(n), test_size=0.3, random_state=0, stratify=y)
    return tr, te, "random stratified (LEAKY — interpret with care)"


def _permute_columns(
    clf, X: np.ndarray, y: np.ndarray, indices: list[int], n_repeats: int, seed: int = 0
) -> tuple[dict[int, float], dict[int, float]]:
    """
    AUC drop from shuffling one column at a time, for a SUBSET of columns.

    sklearn's permutation_importance cannot do a subset: it hands the estimator
    whatever matrix you give it, and a fitted forest rejects a matrix with fewer
    columns than it was trained on ("X has 25 features, but
    RandomForestClassifier is expecting 107"). So the permutation is done here —
    shuffle column j of the full held-out matrix in place, re-score, restore.

    Same definition as sklearn's, just restricted to the columns worth paying
    for. X must be a private copy; fancy indexing (X[te]) already gives one.
    """
    from sklearn.metrics import roc_auc_score

    rng = np.random.default_rng(seed)
    try:
        base = float(roc_auc_score(y, clf.predict_proba(X)[:, 1]))
    except ValueError:
        return {}, {}

    means: dict[int, float] = {}
    stds: dict[int, float] = {}
    for j in indices:
        original = X[:, j].copy()
        drops = []
        for _ in range(n_repeats):
            X[:, j] = rng.permutation(original)
            drops.append(base - float(roc_auc_score(y, clf.predict_proba(X)[:, 1])))
        X[:, j] = original
        means[j] = float(np.mean(drops))
        stds[j] = float(np.std(drops))
    return means, stds


def importance(
    df: pd.DataFrame,
    feature_cols: list[str],
    flag: str,
    how: str,
    exclude_definitional: bool,
    *,
    n_estimators: int = 200,
    n_repeats: int = 3,
    perm_top_k: int = 25,
    proxy_corr: pd.DataFrame | None = None,
    proxy_threshold: float = 0.95,
) -> tuple[pd.DataFrame, dict]:
    """
    Permutation importance from a RandomForest, with held-out AUC.

    EXCLUDING A COLUMN BY NAME IS NOT ENOUGH, which is why `proxy_corr` exists.
    Nearly every measurement in this export appears two to four times — as
    `_fund_only`, as `_fund_harmonics`, as the harmonic difference derived from
    those two, as a line-to-line combination, as a per-unit version. Dropping
    `phase_c_current` and leaving `phase_c_current_fund_harmonics` excludes a
    name and keeps the measurement, and the "without definitional" model then
    scores a perfect AUC and reports a triumphant discovery of... the same
    column. Observed, on the first run of this script.

    So when given the Spearman matrix from stage 3, the exclusion set is expanded
    to every column correlated above `proxy_threshold` with a definitional one.
    The returned metadata lists the proxies separately from the named columns, so
    the report shows what was removed and why rather than asserting a number.

    Permutation importance rather than the tree's own impurity importance: the
    latter inflates high-cardinality continuous columns, which is most of this
    file, and is measured on the training data.

    It is also expensive — one model refit-free scoring pass per feature per
    repeat, times two runs, times every flag. On the full column set that is
    thousands of passes and the script stops being something you re-run while
    thinking. So the permutation is restricted to the `perm_top_k` features the
    forest already ranks highest by impurity: impurity is a poor FINAL answer
    but a perfectly good SHORTLIST, and a feature the forest gives no impurity
    weight will not win on permutation either. Columns outside the shortlist are
    reported with a null importance rather than dropped, so the table still
    accounts for every feature the model saw.
    """
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.metrics import roc_auc_score

    named = set(DIAG_DEFINITIONAL_COLUMNS.get(flag, []))
    proxies: set[str] = set()
    if exclude_definitional and proxy_corr is not None:
        in_matrix = [c for c in named if c in proxy_corr.columns]
        if in_matrix:
            block = proxy_corr.loc[:, in_matrix].abs()
            proxies = {
                str(c)
                for c in block.index[(block >= proxy_threshold).any(axis=1)]
                if c not in named
            }
    definitional = named | proxies
    cols = [c for c in feature_cols if not (exclude_definitional and c in definitional)]
    cols = [c for c in cols if df[c].nunique(dropna=True) > 1]
    if not cols:
        return pd.DataFrame(), {"status": "no usable features"}

    y = pd.to_numeric(df[flag], errors="coerce").fillna(0).astype(int).to_numpy()
    X = df[cols].apply(pd.to_numeric, errors="coerce")
    X = X.fillna(X.median(numeric_only=True)).to_numpy()

    tr, te, split_desc = _split(df, y, how)
    clf = RandomForestClassifier(
        n_estimators=n_estimators,
        min_samples_leaf=2,
        class_weight="balanced",
        random_state=0,
        n_jobs=-1,
    )
    clf.fit(X[tr], y[tr])
    try:
        auc = float(roc_auc_score(y[te], clf.predict_proba(X[te])[:, 1]))
    except ValueError:
        auc = float("nan")

    # Shortlist by impurity, then permute only those — see the docstring.
    order = np.argsort(clf.feature_importances_)[::-1]
    shortlist = sorted(order[: min(perm_top_k, len(cols))].tolist())
    perm_mean, perm_std = _permute_columns(clf, X[te], y[te], shortlist, n_repeats)
    imp = (
        pd.DataFrame(
            {
                "feature": cols,
                "perm_importance": [perm_mean.get(i, np.nan) for i in range(len(cols))],
                "perm_std": [perm_std.get(i, np.nan) for i in range(len(cols))],
                "impurity_importance": clf.feature_importances_,
                "permuted": [i in perm_mean for i in range(len(cols))],
            }
        )
        .sort_values(["perm_importance", "impurity_importance"], ascending=False)
        .reset_index(drop=True)
    )
    meta = {
        "flag": flag,
        "holdout_auc": auc,
        "split": split_desc,
        "n_features": len(cols),
        "n_permuted": len(shortlist),
        "definitional_excluded": sorted(definitional & set(feature_cols))
        if exclude_definitional
        else [],
        "definitional_named": sorted(named & set(feature_cols)) if exclude_definitional else [],
        "definitional_proxies": sorted(proxies & set(feature_cols)) if exclude_definitional else [],
        "prevalence": float(y.mean()),
        "n_positive": int(y.sum()),
    }
    return imp, meta


# --------------------------------------------------------------------------
# 6. unsupervised
# --------------------------------------------------------------------------


def unsupervised(df: pd.DataFrame, feature_cols: list[str], contamination: float = 0.01) -> dict:
    """
    IsolationForest on the pruned features, crossed against the meter's flags.

    The point is NOT the anomaly count. It is the 2x2: how often the model and
    the meter agree, and in particular how many rows the model calls anomalous
    that no flag caught. Those rows are the entire argument for putting a model
    on this data instead of reading the flags — so if that cell is near zero,
    the honest conclusion is to use the flags and skip the model.

    Also reports PCA variance, which says how many genuinely independent
    directions the 98 columns actually span. On a file with 15 near-duplicate
    pairs, expect far fewer than you would guess.
    """
    from sklearn.decomposition import PCA
    from sklearn.ensemble import IsolationForest
    from sklearn.preprocessing import StandardScaler

    cols = [c for c in feature_cols if df[c].nunique(dropna=True) > 1]
    X = df[cols].apply(pd.to_numeric, errors="coerce")
    X = X.fillna(X.median(numeric_only=True)).to_numpy()
    Xs = StandardScaler().fit_transform(X)

    iso = IsolationForest(n_estimators=200, contamination=contamination, random_state=42)
    pred = iso.fit_predict(Xs)
    scores = iso.score_samples(Xs)
    anomalous = pred == -1

    flags_present = [c for c in DIAG_FLAG_COLUMNS if c in df.columns]
    any_flag = (
        df[flags_present].fillna(0).astype("float64").gt(0).any(axis=1).to_numpy()
        if flags_present
        else np.zeros(len(df), dtype=bool)
    )

    pca = PCA(n_components=min(10, Xs.shape[1])).fit(Xs)
    cum = np.cumsum(pca.explained_variance_ratio_)

    return {
        "n_features_used": len(cols),
        "anomaly_rate": float(anomalous.mean()),
        "score_percentiles": {
            p: float(np.percentile(scores, p)) for p in (1, 5, 25, 50, 75, 95, 99)
        },
        "crosstab": {
            "anomalous_and_flagged": int((anomalous & any_flag).sum()),
            "anomalous_no_flag": int((anomalous & ~any_flag).sum()),
            "flagged_not_anomalous": int((~anomalous & any_flag).sum()),
            "clean": int((~anomalous & ~any_flag).sum()),
        },
        "pca_components_for_90pct_variance": int(np.searchsorted(cum, 0.90) + 1),
        "pca_cumulative_variance": [round(float(v), 4) for v in cum],
    }


# --------------------------------------------------------------------------
# report
# --------------------------------------------------------------------------


def _fmt(v) -> str:
    """Compact cell text: 4 significant figures for floats, str otherwise."""
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return ""
    if isinstance(v, (float, np.floating)):
        return f"{float(v):.4g}"
    if isinstance(v, (bool, np.bool_)):
        return "yes" if v else ""
    return str(v)


def _md_table(df: pd.DataFrame, n: int = 15) -> str:
    """
    Render a markdown table without pandas.to_markdown.

    to_markdown needs `tabulate`, which is not a declared dependency of this
    project — and a table formatter is not worth adding one for, especially
    since pipelines/ installs a deliberately minimal subset (see pyproject's
    'lake' group). Fourteen lines here beats a new entry in uv.lock.
    """
    if df.empty:
        return "_(nothing to report)_\n"
    view = df.head(n)
    cols = [str(c) for c in view.columns]
    rows = [[_fmt(v) for v in rec] for rec in view.to_numpy()]
    widths = [
        max(len(cols[i]), *(len(r[i]) for r in rows)) if rows else len(cols[i])
        for i in range(len(cols))
    ]
    head = "| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(cols)) + " |"
    rule = "|" + "|".join("-" * (w + 2) for w in widths) + "|"
    body = [
        "| " + " | ".join(cell.ljust(widths[i]) for i, cell in enumerate(r)) + " |" for r in rows
    ]
    return "\n".join([head, rule, *body]) + "\n"


def write_report(out_dir: Path, sections: list[str]) -> Path:
    path = out_dir / "report.md"
    path.write_text("\n".join(sections), encoding="utf-8")
    return path


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Feature study for the Power Lab power-quality export.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent(
            """
            Read the CONVENTIONS section of the report first: if the angle
            convention is wrong, every sequence feature in the rest of it is
            meaningless and nothing else will tell you.
            """
        ),
    )
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--csv", help="Path to a Power Lab power-quality export")
    src.add_argument(
        "--synthetic",
        type=int,
        metavar="N",
        help="Run on N synthetic rows (plumbing check only — findings are circular)",
    )
    ap.add_argument("--out", default="data/power_lab/analysis", help="Output directory")
    ap.add_argument("--collinear", type=float, default=0.95, help="|Spearman| to call redundant")
    ap.add_argument("--contamination", type=float, default=0.01, help="IsolationForest rate")
    ap.add_argument(
        "--split",
        choices=("group", "time", "random"),
        default="group",
        help="Hold-out strategy; group (whole meters) is the honest default",
    )
    ap.add_argument("--top", type=int, default=15, help="Rows per table in report.md")
    ap.add_argument("--trees", type=int, default=200, help="RandomForest size per flag")
    ap.add_argument("--repeats", type=int, default=3, help="Permutation-importance repeats")
    ap.add_argument(
        "--perm-top-k",
        type=int,
        default=25,
        help="Permute only the top-K features by impurity (cost control; see importance())",
    )
    ap.add_argument(
        "--flags",
        nargs="*",
        default=None,
        metavar="FLAG",
        help="Only study these diag flags (default: all 8). Useful for a quick re-run.",
    )
    args = ap.parse_args()

    cfg = PQConfig()
    out_dir = ROOT_DIR / args.out if not Path(args.out).is_absolute() else Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    synthetic = bool(args.synthetic)
    if args.csv:
        df, feature_cols = load_pq(args.csv, cfg)
        source = args.csv
    else:
        raw = synthesize_pq_frame(args.synthetic, config=cfg)
        df = diag_increments(derive_harmonics(derive_sequence(raw, cfg)), cfg)
        feature_cols = pq_feature_columns(df, cfg)
        source = f"synthetic ({args.synthetic} rows)"

    sections: list[str] = [
        "# Power Lab power-quality feature study\n",
        f"Source: `{source}`  ",
        f"Rows: {len(df)}  ",
        f"Candidate features: {len(feature_cols)}\n",
    ]
    if synthetic:
        sections.append(
            "> **This run used SYNTHETIC rows.** It proves the pipeline executes; every\n"
            "> number below is a property of the generator, not of a feeder. Re-run with\n"
            "> `--csv` before drawing a single conclusion.\n"
        )

    # --- 2. conventions, first because everything else depends on it ---
    angle = check_angle_convention(df, cfg)
    ranges = validate_ranges(df, cfg)
    intervals = interval_report(df, cfg)
    sections += [
        "\n## 1. Conventions — read this first\n",
        "If the angle convention is wrong, every sequence feature below is wrong too,\n"
        "and it will still look plausible. Fix `PQConfig` in `ml/scripts/pq_loader.py` before\n"
        "trusting anything else here.\n",
        f"\n**Angle convention:** {angle.get('recommendation', angle.get('status'))}\n",
        f"\n```json\n{json.dumps(angle.get('scores', {}), indent=2)}\n```\n",
        f"\nSign decided by: {angle.get('decided_sign_by', 'n/a')}. A flipped sign leaves the\n"
        "neutral residual untouched but swaps I1 and I2, so the tiebreak is the median\n"
        "i2_i1 — on a mostly-balanced feeder it must be small.\n",
        f"\n**Cadence:**\n\n```json\n{json.dumps(intervals, indent=2, default=str)}\n```\n",
        "\n**Range checks:**\n",
    ]
    sections += [f"- {r}\n" for r in ranges] or ["- none triggered\n"]

    # --- 1. profile ---
    prof = profile(df, feature_cols)
    prof.to_csv(out_dir / "profile.csv", index=False)
    constants = prof[prof["verdict"].str.startswith("CONSTANT")]["column"].tolist()
    sections += [
        "\n## 2. Profile\n",
        f"\n{len(constants)} constant column(s) carrying no information: "
        f"{constants if constants else 'none'}\n",
        f"\nFull table: `{(out_dir / 'profile.csv').name}`\n\n",
        _md_table(prof.drop(columns=["verdict"]), args.top),
    ]

    # --- 3. collinearity ---
    corr, pairs, kept = collinearity(df, feature_cols, args.collinear)
    corr.to_csv(out_dir / "correlation_spearman.csv")
    pairs.to_csv(out_dir / "collinear_pairs.csv", index=False)
    pd.Series(kept, name="feature").to_csv(out_dir / "pruned_features.csv", index=False)
    sections += [
        "\n## 3. Collinearity\n",
        f"\n{len(pairs)} pair(s) at |Spearman| >= {args.collinear}. Greedy pruning takes "
        f"{len(feature_cols)} candidate features down to **{len(kept)}** independent ones "
        f"(`pruned_features.csv`).\n",
        "\nThat ratio is the useful number: it is how much of this file is duplication.\n\n",
        _md_table(pairs, args.top),
    ]

    # --- 4 + 5. per-flag association and importance ---
    sections.append("\n## 4. Per-condition signal\n")
    sections.append(
        "\nFor each flag: which single features separate it (association), then what a\n"
        "model finds **with** and **without** the columns that define it. The second\n"
        "table is the one that tells you something you did not already know.\n"
    )
    summary_rows = []
    wanted = set(args.flags) if args.flags else set(DIAG_FLAG_COLUMNS)
    for flag in [c for c in DIAG_FLAG_COLUMNS if c in df.columns and c in wanted]:
        y = pd.to_numeric(df[flag], errors="coerce").fillna(0).astype(int)
        n_pos, n_neg = int(y.sum()), int((y == 0).sum())
        condition = DIAG_CONDITIONS.get(flag, flag)
        sections.append(f"\n### {flag}\n\n_{condition}_\n")
        sections.append(f"\nPositives: {n_pos} / {len(y)} ({100 * y.mean():.2f}%)\n")
        if min(n_pos, n_neg) < MIN_MINORITY:
            sections.append(
                f"\n**Skipped** — needs at least {MIN_MINORITY} of each class to say anything.\n"
            )
            summary_rows.append({"flag": flag, "n_positive": n_pos, "status": "too few examples"})
            continue

        assoc = association(df, feature_cols, flag)
        assoc.to_csv(out_dir / f"association_{flag}.csv", index=False)
        sections += ["\n**Single-feature association**\n\n", _md_table(assoc, args.top)]

        kw = {
            "n_estimators": args.trees,
            "n_repeats": args.repeats,
            "perm_top_k": args.perm_top_k,
            # Stage 3's matrix, so the exclusion catches re-encodings of an
            # excluded measurement and not just its name.
            "proxy_corr": corr,
            "proxy_threshold": args.collinear,
        }
        with_def, meta_with = importance(df, feature_cols, flag, args.split, False, **kw)
        without_def, meta_without = importance(df, feature_cols, flag, args.split, True, **kw)
        with_def.to_csv(out_dir / f"importance_{flag}_with_definitional.csv", index=False)
        without_def.to_csv(out_dir / f"importance_{flag}_without_definitional.csv", index=False)

        sections += [
            f"\n**Model with every feature** — held-out AUC "
            f"{meta_with.get('holdout_auc', float('nan')):.3f}, split: "
            f"{meta_with.get('split')}\n\n",
            _md_table(with_def, 8),
            "\nA high AUC here mostly recovers the meter's own threshold. Useful for "
            "documenting how the meter is configured; not a fault signature.\n",
            f"\n**Model without the threshold inputs** — held-out AUC "
            f"{meta_without.get('holdout_auc', float('nan')):.3f}. Excluded "
            f"{len(meta_without.get('definitional_named', []))} named column(s) plus "
            f"{len(meta_without.get('definitional_proxies', []))} proxy column(s) "
            f"correlated above {args.collinear} with them "
            f"(proxies: {meta_without.get('definitional_proxies', [])[:6]}"
            f"{' ...' if len(meta_without.get('definitional_proxies', [])) > 6 else ''}).\n\n",
            _md_table(without_def, 8),
        ]
        drop = meta_with.get("holdout_auc", np.nan) - meta_without.get("holdout_auc", np.nan)
        auc_wo = meta_without.get("holdout_auc", float("nan"))
        # An AUC this high on held-out meters is almost never a discovery. Say so
        # rather than congratulating the run: on real data it means a proxy for
        # the threshold input survived the exclusion, and on synthetic data it
        # means the generator moved several columns together.
        if not np.isfinite(auc_wo):
            verdict = "could not be scored"
        elif auc_wo > 0.995:
            verdict = (
                "SUSPICIOUSLY PERFECT — treat as leakage, not signal: inspect the top feature "
                "and add it to DIAG_DEFINITIONAL_COLUMNS if it re-encodes the threshold input"
            )
        elif auc_wo < 0.6:
            verdict = "nothing but the threshold inputs predicts this — read the flag, no model"
        elif auc_wo < 0.8:
            verdict = "weak but real independent signal"
        else:
            verdict = "strong independent signal; worth modelling"
        sections.append(f"\n**Verdict:** {verdict} (AUC drops {drop:.3f} without them).\n")
        summary_rows.append(
            {
                "flag": flag,
                "n_positive": n_pos,
                "prevalence": round(float(y.mean()), 4),
                "auc_with_definitional": round(meta_with.get("holdout_auc", np.nan), 4),
                "auc_without_definitional": round(meta_without.get("holdout_auc", np.nan), 4),
                "top_independent_feature": (
                    without_def.iloc[0]["feature"] if not without_def.empty else ""
                ),
                "status": verdict,
            }
        )

    summary = pd.DataFrame(summary_rows)
    summary.to_csv(out_dir / "summary.csv", index=False)

    # --- 6. unsupervised ---
    uns = unsupervised(df, kept, args.contamination)
    (out_dir / "unsupervised.json").write_text(json.dumps(uns, indent=2), encoding="utf-8")
    ct = uns["crosstab"]
    sections += [
        "\n## 5. Unsupervised structure\n",
        f"\n```json\n{json.dumps(uns, indent=2)}\n```\n",
        f"\nThe {ct['anomalous_no_flag']} rows that are anomalous with **no flag raised** are "
        "the case for a model here. The "
        f"{ct['flagged_not_anomalous']} flagged-but-not-anomalous rows are conditions the "
        "meter catches that an unsupervised model would miss — those stay with the flags.\n",
        f"\nThe {len(kept)} pruned features span only "
        f"{uns['pca_components_for_90pct_variance']} directions at 90% variance, which caps "
        "how much any model can extract from this file.\n",
    ]

    # --- closing summary ---
    sections += [
        "\n## 6. What to train on\n\n",
        _md_table(summary, 20),
        "\nTaking the above together, a model on this export should use the pruned feature "
        "set (`pruned_features.csv`) minus the definitional columns for whichever condition "
        "it targets, and should be evaluated on a held-out-meter split. Conditions whose "
        "without-definitional AUC is near 0.5 do not need a model: read the flag.\n",
    ]
    if synthetic:
        sections.append(
            "\n> Reminder: this run was synthetic. The verdicts above describe the "
            "generator in `ml/scripts/pq_loader.synthesize_pq_frame`, nothing more.\n"
        )

    report = write_report(out_dir, sections)
    diags = active_diags(df)
    print(f"\n[analyze_pq] wrote {report}")
    print(f"[analyze_pq] {len(list(out_dir.glob('*.csv')))} CSVs in {out_dir}")
    print(f"[analyze_pq] features: {len(feature_cols)} candidate -> {len(kept)} independent")
    print(f"[analyze_pq] rows with at least one diag flag: {int((diags.map(len) > 0).sum())}")
    print(f"[analyze_pq] angle convention: {angle.get('recommendation', angle.get('status'))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
