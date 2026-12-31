#!/usr/bin/env python3
"""Generate ptx_averages.json from ALL_DATA embedded in port_charges_inquiry.html.

Output format (v3 — outlier-cleaned, with voyage-level + excluded detail):
{
  "ASHK": {
    "CNNAS": {
      "avg": 6292.68,          // cleaned average (used by Simulator & OPEX)
      "avgRaw": 6292.68,       // raw arithmetic mean before cleaning
      "n": 3,                  // raw sample count
      "nKept": 3,              // clean sample count
      "nExcluded": 0,
      "terminals": ["CNNAST04"],
      "source": "direct",
      "cleanMethod": "terminal>=3 / port-pool + median + MAD k=2.5",
      "low_confidence": false,
      "voyages": [ ... kept samples ... ],
      "excluded": [ ... dropped samples with reason ... ]
    },
    ...
  },
  ...
}

Cleaning logic (confirmed by user 2026-12-31, shared by Simulator & OPEX):
- Group priority: (shipCode, terminalCode) first; terminals with n<3 fall back to
  the (shipCode, portCode) pool so incomplete invoice periods do not dominate.
- Drop voyageUSD <= 0.
- Absolute floor:   lo = max(200, med * 0.35)   (partial / incomplete invoices)
- Absolute ceiling: hi = min(med * 2.5, P90 * 1.5)  (duplicate / merged billing)
- Robust MAD (n>=3): med +/- 2.5 * 1.4826 * MAD; when MAD=0 tolerance falls back
  to max(med * 0.15, 200).
- Value = median of kept samples (weighted by kept count across terminals).
- If all samples are dropped, fall back to raw median and flag low_confidence.
- Terminal-name mapping is NOT here (see port_charges_inquiry.html ALL_DATA).
"""

import json
import re
import sys
import statistics as st
from datetime import datetime, timedelta
from collections import defaultdict

HTML_PATH = r'c:\Users\leahliu\WorkBuddy\20260325092900\port_charges_inquiry.html'
OUTPUT_PATH = r'c:\Users\leahliu\WorkBuddy\20260325092900\shipping_data\ptx_averages.json'


def pct(sorted_vals, p):
    if not sorted_vals:
        return 0.0
    return sorted_vals[min(len(sorted_vals) - 1, int(len(sorted_vals) * p))]


def clean_records(records):
    """Return (kept_records, excluded_records, clean_note)."""
    pos = [r for r in records if (r.get('voyageUSD') or 0) > 0]
    zero = [r for r in records if (r.get('voyageUSD') or 0) <= 0]
    excluded = [dict(r, excludeReason='non_positive') for r in zero]
    if not pos:
        return [], excluded, 'no_positive'

    vals = sorted(r['voyageUSD'] for r in pos)
    med = st.median(vals)
    lo = max(200.0, med * 0.35)
    hi = min(med * 2.5, pct(vals, 0.90) * 1.5)
    mad = st.median([abs(x - med) for x in vals])
    sig = 1.4826 * mad
    tol = max(2.5 * sig, max(med * 0.15, 200.0))
    use_mad = len(vals) >= 3
    eff_lo = max(lo, med - tol) if use_mad else lo
    eff_hi = min(hi, med + tol) if use_mad else hi

    kept = []
    for r in pos:
        v = r['voyageUSD']
        if v < eff_lo:
            excluded.append(dict(r, excludeReason='too_low'))
        elif v > eff_hi:
            excluded.append(dict(r, excludeReason='too_high'))
        else:
            kept.append(r)

    if not kept:
        # Everything excluded -> keep raw median, flag low confidence
        med_rec = min(pos, key=lambda r: abs(r['voyageUSD'] - med))
        kept = [med_rec]
        excluded = [dict(r, excludeReason='all_excluded_fallback') for r in pos if r is not med_rec]
        note = 'all_excluded_raw_median'
    else:
        note = 'MAD' if use_mad else 'abs_bounds'

    return kept, excluded, note


def voyage_brief(r):
    return {
        'vesselVoyage': r.get('vesselVoyage', ''),
        'voyageUSD': r.get('voyageUSD', 0),
        'dateMin': r.get('dateMin', ''),
        'dateMax': r.get('dateMax', ''),
        'terminalCode': r.get('terminalCode', '')
    }


def excluded_brief(r):
    d = voyage_brief(r)
    d['reason'] = r.get('excludeReason', '')
    return d


with open(HTML_PATH, 'r', encoding='utf-8') as f:
    content = f.read()

match = re.search(r'const ALL_DATA = (\[.*?\]);', content, re.DOTALL)
if not match:
    print('ERROR: Could not find ALL_DATA in HTML')
    sys.exit(1)

all_data = json.loads(match.group(1))
print(f'Total records: {len(all_data)}')

all_dates = [r['dateMax'] for r in all_data if r.get('dateMax')]
most_recent = max(all_dates) if all_dates else '2025-07'
cutoff_dt = datetime.strptime(most_recent, '%Y-%m') - timedelta(days=365)
cutoff_str = cutoff_dt.strftime('%Y-%m')
print(f"Most recent data: {most_recent}, cutoff for 'recent': {cutoff_str}")

# Group by (ship, port) and (ship, port, terminal)
recent_records = defaultdict(list)
all_records = defaultdict(list)
recent_by_term = defaultdict(list)
all_by_term = defaultdict(list)

for r in all_data:
    ship = r['shipCode']
    terminal = r['terminalCode']
    port = terminal[:5]
    date_max = r.get('dateMax', '')
    all_records[(ship, port)].append(r)
    all_by_term[(ship, port, terminal)].append(r)
    if date_max >= cutoff_str:
        recent_records[(ship, port)].append(r)
        recent_by_term[(ship, port, terminal)].append(r)

ptx_averages = {}
stats = {'combos': 0, 'raw_samples': 0, 'kept': 0, 'excluded': 0, 'triggered': 0, 'low_confidence': 0}

for (ship, port) in sorted(set(list(recent_records.keys()) + list(all_records.keys()))):
    recent = recent_records.get((ship, port), [])
    all_r = all_records.get((ship, port), [])
    if recent:
        used_records, source = recent, 'direct'
        term_map = recent_by_term
    elif all_r:
        used_records, source = all_r, 'fallback_all'
        term_map = all_by_term
    else:
        continue

    raw_vals = [r.get('voyageUSD', 0) or 0 for r in used_records]
    avg_raw = sum(raw_vals) / len(raw_vals) if raw_vals else 0

    # Step 1: terminal-level groups with >=3 samples are cleaned independently
    term_groups = defaultdict(list)
    for r in used_records:
        term_groups[r['terminalCode']].append(r)

    groups = []  # (weight, kept_list, excluded_list, note)
    pool = []
    for term, recs in sorted(term_groups.items()):
        if len(recs) >= 3:
            k, x, note = clean_records(recs)
            groups.append((len(k), k, x, note))
        else:
            pool.extend(recs)

    # Step 2: remaining terminal samples (<3) cleaned together at port level
    if pool:
        k, x, note = clean_records(pool)
        groups.append((len(k), k, x, note))

    kept_all = [r for _, k, _, _ in groups for r in k]
    excluded_all = [r for _, _, x, _ in groups for r in x]
    notes = sorted(set(note for _, _, _, note in groups if note))

    weighted_sum = sum(weight * st.median([r['voyageUSD'] for r in k]) for weight, k, _, _ in groups if k)
    weight_total = sum(weight for weight, k, _, _ in groups if k)
    avg = weighted_sum / weight_total if weight_total else st.median(raw_vals) if raw_vals else 0
    low_conf = not kept_all or any(n == 'all_excluded_raw_median' for n in notes)

    terminals_for_port = sorted(set(r['terminalCode'] for r in all_records[(ship, port)]))
    entry = {
        'avg': round(avg, 2),
        'avgRaw': round(avg_raw, 2),
        'n': len(used_records),
        'nKept': len(kept_all),
        'nExcluded': len(excluded_all),
        'terminals': terminals_for_port,
        'source': source,
        'cleanMethod': '+'.join(notes) if notes else 'none',
        'low_confidence': low_conf,
        'voyages': [voyage_brief(r) for r in kept_all],
        'excluded': [excluded_brief(r) for r in excluded_all]
    }
    ptx_averages.setdefault(ship, {})[port] = entry

    stats['combos'] += 1
    stats['raw_samples'] += len(used_records)
    stats['kept'] += len(kept_all)
    stats['excluded'] += len(excluded_all)
    if excluded_all:
        stats['triggered'] += 1
    if low_conf:
        stats['low_confidence'] += 1

with open(OUTPUT_PATH, 'w', encoding='utf-8', newline='\n') as f:
    json.dump(ptx_averages, f, indent=2, ensure_ascii=False)

import os
print(f"PTX averages: {len(ptx_averages)} ships, {stats['combos']} combos")
print(f"Samples: {stats['raw_samples']} raw -> {stats['kept']} kept, {stats['excluded']} excluded "
      f"({100*stats['excluded']/max(1,stats['raw_samples']):.1f}%)")
print(f"Combos with outliers dropped: {stats['triggered']}, low_confidence: {stats['low_confidence']}")
print(f"Written to {OUTPUT_PATH} ({os.path.getsize(OUTPUT_PATH)/1024:.1f} KB)")
