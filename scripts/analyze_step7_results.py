"""Summarize the step 7 faithfulness runs: Hit@2, CP/CR, class-level SDs and ticket fault-type accuracy.

usage: python scripts/analyze_step7_results.py [--out results/step7_analysis.json] results/faithfulness_evaluation*.json

Paper Section 5.8 (IEEE Access numbering V-H), Table 6, and the fault-type accuracy paragraph.
Ticket fault types are free text; normalize() maps each to one class. The first class named wins, and an
open-conductor label without the number of open phases gets no class, so it counts as incorrect.
"""
import argparse, json, re, sys, statistics as st, collections

PRIMARY = {'SLG': 'SOP-SLG-005', 'LL': 'SOP-LL-006', 'LLG': 'SOP-LLG-007', 'LLL': 'SOP-3PH-008',
           'LLLG': 'SOP-3PH-008', 'OPEN_1PH': 'SOP-OPEN-009', 'OPEN_2PH': 'SOP-OPEN-009',
           'OPEN_3PH': 'SOP-OPEN-009', 'OVERLOAD': 'SOP-OVLD-001'}
CATEGORY = {'SLG': 'short', 'LL': 'short', 'LLG': 'short', 'LLL': 'short', 'LLLG': 'short',
            'OPEN_1PH': 'open', 'OPEN_2PH': 'open', 'OPEN_3PH': 'open', 'OVERLOAD': 'overload'}

def normalize(label):
    """Map a free-text ticket fault type to one class; returns (class or None, category or None).
    The first class named wins. Ambiguous or unspecified open-conductor labels get no class."""
    t = (label or '').lower()
    hits = []
    pats = [('OPEN_1PH', r'open_1ph|1-?phase open|single-phase open|1ph'), ('OPEN_2PH', r'open_2ph|2ph|two-phase'),
            ('OPEN_3PH', r'open_3ph|3ph open'), ('LLLG', r'\blllg\b|three-phase-to-ground'),
            ('LLL', r'\blll\b|balanced three-phase'), ('LLG', r'\bllg\b|double line-to-ground|line-to-line-to-ground'),
            ('LL', r'\bll\b|phase-to-phase|line-to-line'), ('SLG', r'\bslg\b|single line-to-ground'),
            ('OVERLOAD', r'overload|theft')]
    for cls, p in pats:
        m = re.search(p, t)
        if m: hits.append((m.start(), cls))
    if hits:
        first = min(hits)[1]
        return first, CATEGORY[first]
    if 'open' in t or 'single-phasing' in t:
        return None, 'open'
    return None, None

def main(paths, out=None):
    runs = [json.load(open(p)) for p in paths]
    by_sc = collections.defaultdict(list)
    for r in runs:
        for s in r['scenarios']:
            by_sc[s['scenario_id']].append(s)
    first = {k: v[0] for k, v in by_sc.items()}
    n = len(first)
    hit = sum(PRIMARY[s['fault_type']] in s['retrieved_sops'] for s in first.values())
    print(f'Scenarios: {n}, runs: {len(runs)}')
    print(f"Hit@2 (primary fault-type SOP retrieved): {hit}/{n} = {hit / n:.4f}")
    print(f"Mean CP {st.mean(s['context_precision'] for s in first.values()):.4f}  "
          f"mean CR {st.mean(s['context_recall'] for s in first.values()):.4f}")
    run_means = [r['aggregate']['mean_faithfulness_score'] for r in runs]
    print('Run means:', run_means, f' mean {st.mean(run_means):.4f}  SD of run means {st.stdev(run_means):.4f}')
    print('\nClass | n | CP | CR | faithfulness mean | mean within-scenario SD across runs')
    cls = collections.defaultdict(list)
    for sid, lst in sorted(by_sc.items()):
        cls[lst[0]['fault_type']].append(lst)
    all_sd = []
    summary = {'n_scenarios': n, 'n_runs': len(runs), 'hit_at_2': hit / n,
               'run_means': run_means, 'faithfulness_mean': round(st.mean(run_means), 4),
               'faithfulness_sd_between_runs': round(st.stdev(run_means), 4), 'classes': {}}
    for c in sorted(cls):
        scs = cls[c]
        fm = st.mean(st.mean(x['faithfulness_score'] for x in l) for l in scs)
        sds = [st.stdev([x['faithfulness_score'] for x in l]) for l in scs]
        all_sd += sds
        summary['classes'][c] = {'n': len(scs), 'faithfulness_mean': round(fm, 4), 'faithfulness_sd': round(st.mean(sds), 4)}
        print(f"{c} | {len(scs)} | {st.mean(l[0]['context_precision'] for l in scs):.4f} | "
              f"{st.mean(l[0]['context_recall'] for l in scs):.4f} | {fm:.4f} | {st.mean(sds):.4f}")
    print(f'All scenarios: mean within-scenario SD {st.mean(all_sd):.4f}')
    print('\nTicket fault-type accuracy per run (exact class; category)')
    exact_all = cat_all = 0
    wrong = []
    for k, r in enumerate(runs):
        ex = ca = 0
        for s in r['scenarios']:
            lab = (s.get('generated_ticket') or {}).get('fault_type')
            c, g = normalize(lab)
            ex += c == s['fault_type']; ca += g == CATEGORY[s['fault_type']]
            if c != s['fault_type']: wrong.append((k + 1, s['scenario_id'], s['fault_type'], lab, s['faithfulness_score']))
        exact_all += ex; cat_all += ca
        print(f'run {k + 1} ({paths[k]}): exact {ex}/{n} = {ex / n:.4f}; category {ca}/{n} = {ca / n:.4f}')
    tot = n * len(runs)
    print(f'all runs: exact {exact_all}/{tot} = {exact_all / tot:.4f}; category {cat_all}/{tot} = {cat_all / tot:.4f}')
    summary.update(mean_within_scenario_sd=round(st.mean(all_sd), 4), fault_type_exact=exact_all, fault_type_category=cat_all,
                   n_tickets=tot, misclassified=[dict(zip(('run', 'scenario', 'true', 'ticket', 'faithfulness'), w)) for w in wrong])
    print('\nTickets not matching the scenario class (run, scenario, true, ticket label, faithfulness):')
    for w in wrong: print(' ', w)
    if out:
        json.dump(summary, open(out, 'w'), indent=2)
        print(f'\nwrote {out}')

if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('runs', nargs='+')
    ap.add_argument('--out', default='results/step7_analysis.json')
    a = ap.parse_args()
    main(a.runs, a.out)
