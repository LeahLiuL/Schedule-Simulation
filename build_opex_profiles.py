#!/usr/bin/env python3
"""Build cleaned OPEX supporting profiles from existing local data (no PII, no secrets).

Outputs:
  shipping_data/actual_speed_profile.json  — cleaned per-vessel actual speed range
  shipping_data/port_stay_profile.json     — cleaned per-ship/terminal & per-port stay/wait

Speed cleaning (2026-12-31, user: "速度你也去掉过小和过大不合理的值"):
  L1 physical bounds: 8 <= speed <= 20 kn (container vessel realistic range)
  L2 short-leg / same-port exclusion: dist >= 100 nm and from != to
     (short 19 nm legs like CNNAS->CNSHK inflate speed to 63 kn because berth
      manoeuvring / waiting time is divided into the sailing leg)
  L3 per-vessel robust MAD: median +/- 2.5 * 1.4826 * MAD
     (MAD=0 -> tolerance max(med * 0.15, 1.0))
  Then P10 / P50 / P90 of kept records; default = min(P90, TCD max tier).

Port stay / wait cleaning:
  stayHrs in [2, 72], waitHrs in [0, 72]; median (robust to outliers).
"""

import csv
import json
import os
import statistics as st
from collections import defaultdict
from datetime import datetime

ROOT = r'c:\Users\leahliu\WorkBuddy\20260325092900'
FLEET = os.path.join(ROOT, 'shipping_data', 'fleet_schedule.json')
VESSELS = os.path.join(ROOT, 'shipping_data', 'vessels.csv')
DEPARTURE = os.path.join(ROOT, 'shipping_data', 'bi_vessel_departure.csv')
OUT_SPEED = os.path.join(ROOT, 'shipping_data', 'actual_speed_profile.json')
OUT_STAY = os.path.join(ROOT, 'shipping_data', 'port_stay_profile.json')


def pct(sorted_vals, p):
    if not sorted_vals:
        return 0.0
    return sorted_vals[min(len(sorted_vals) - 1, int(len(sorted_vals) * p))]


def r1(x):
    return round(float(x), 1)


# ---------- 1. Actual speed profile ----------
fleet = json.load(open(FLEET, encoding='utf-8'))

vessel_tcd_max = defaultdict(float)
vessel_tcd_min = defaultdict(float)
with open(VESSELS, encoding='utf-8-sig', newline='') as f:
    for r in csv.DictReader(f):
        sp = float(r.get('speed_knots') or 0)
        if sp > 0:
            code = r['vessel_code']
            vessel_tcd_max[code] = max(vessel_tcd_max[code], sp)
            vessel_tcd_min[code] = min(vessel_tcd_min[code], sp)

raw = []
for v in fleet['vessels']:
    code = v['code']
    for voy in v['voyages']:
        ps = voy.get('ports', [])
        for i, p in enumerate(ps):
            s = p.get('speed')
            if s is None:
                continue
            raw.append({
                'code': code,
                'from': p.get('code', ''),
                'to': ps[i + 1].get('code', '') if i + 1 < len(ps) else '',
                'dist': float(p.get('dist') or 0),
                'speed': float(s)
            })

l1 = [r for r in raw if 8.0 <= r['speed'] <= 20.0]
l2 = [r for r in l1 if r['dist'] >= 100.0 and r['from'] != r['to']]

by_code = defaultdict(list)
for r in l2:
    by_code[r['code']].append(r['speed'])

l3 = []
dropped_mad = 0
for code, vals in by_code.items():
    med = st.median(vals)
    mad = st.median([abs(x - med) for x in vals])
    tol = max(2.5 * 1.4826 * mad, max(med * 0.15, 1.0))
    for r in l2:
        if r['code'] == code:
            if abs(r['speed'] - med) <= tol:
                l3.append(r)
            else:
                dropped_mad += 1

kept_by_code = defaultdict(list)
for r in l3:
    kept_by_code[r['code']].append(r['speed'])

global_vals = sorted(r['speed'] for r in l3)
g10, g50, g90 = pct(global_vals, 0.10), pct(global_vals, 0.50), pct(global_vals, 0.90)

profiles = {}
for code, vals in sorted(kept_by_code.items()):
    sv = sorted(vals)
    p10, p50, p90 = pct(sv, 0.10), pct(sv, 0.50), pct(sv, 0.90)
    tcd_max = vessel_tcd_max.get(code, 0)
    # Default = "actual reachable max", capped by TCD highest tier
    default = min(p90, tcd_max) if tcd_max > 0 else p90
    default = max(default, p10)
    profiles[code] = {
        'n': len(vals),
        'p10': r1(p10),
        'p50': r1(p50),
        'p90': r1(p90),
        'tcdMin': r1(vessel_tcd_min.get(code, 0)),
        'tcdMax': r1(tcd_max),
        'defaultSpeed': r1(default),
        'source': 'actual' if len(vals) >= 5 else 'low_sample'
    }

speed_out = {
    'generated': datetime.now().strftime('%Y-%m-%d'),
    'source': 'fleet_schedule.json ports[].speed (Daily Movement)',
    'cleanRules': {
        'physicalKn': [8, 20],
        'minLegNm': 100,
        'excludeSamePort': True,
        'madK': 2.5,
        'note': 'Short legs and cross-port date misalignment inflate/deflate calculated speed; trimmed with physical bounds + MAD.'
    },
    'stats': {
        'raw': len(raw),
        'afterPhysical': len(l1),
        'afterShortLeg': len(l2),
        'afterMad': len(l3),
        'droppedMad': dropped_mad,
        'ships': len(profiles),
        'shipsWithGe5': sum(1 for v in profiles.values() if v['n'] >= 5)
    },
    'fallback': {
        'p10': r1(g10),
        'p50': r1(g50),
        'p90': r1(g90),
        'defaultSpeed': r1(min(g90, 16.0))
    },
    'vessels': profiles
}

with open(OUT_SPEED, 'w', encoding='utf-8', newline='\n') as f:
    json.dump(speed_out, f, indent=2, ensure_ascii=False)

# ---------- 2. Port stay / wait profile (last 2 months) ----------
with open(DEPARTURE, encoding='utf-8-sig', newline='') as f:
    dep = list(csv.DictReader(f))

recent = [r for r in dep if '2026-11-01' <= (r.get('arrived_anchorage') or '') <= '2026-12-31 23:59:59']


def code_from_voy(v):
    return (v or '')[:4].upper()


def safe_float(x, lo, hi):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if lo <= v <= hi else None


by_st = defaultdict(lambda: {'stay': [], 'wait': []})
by_sp = defaultdict(lambda: {'stay': [], 'wait': []})
by_t = defaultdict(lambda: {'stay': [], 'wait': []})
by_p = defaultdict(lambda: {'stay': [], 'wait': []})
fleet_stay, fleet_wait = [], []

for r in recent:
    code = code_from_voy(r.get('vessel_voyage'))
    port = (r.get('port_code') or '')[:5].upper()
    terminal = (r.get('terminal') or '').upper()
    stay = safe_float(r.get('port_stay'), 2, 72)
    wait = safe_float(r.get('wait_time'), 0, 72)
    if not code or (not port and not terminal):
        continue
    for bucket, key in ((by_st, code + '|' + terminal), (by_sp, code + '|' + port),
                        (by_t, terminal), (by_p, port)):
        if not key.strip('|'):
            continue
        if stay is not None:
            bucket[key]['stay'].append(stay)
        if wait is not None:
            bucket[key]['wait'].append(wait)
    if stay is not None:
        fleet_stay.append(stay)
    if wait is not None:
        fleet_wait.append(wait)


def summarize(bucket):
    out = {}
    for k, v in bucket.items():
        if v['stay'] or v['wait']:
            out[k] = {
                'stayHrs': r1(st.median(v['stay'])) if v['stay'] else None,
                'waitHrs': r1(st.median(v['wait'])) if v['wait'] else None,
                'n': max(len(v['stay']), len(v['wait']))
            }
    return dict(sorted(out.items()))


stay_out = {
    'generated': datetime.now().strftime('%Y-%m-%d'),
    'source': 'bi_vessel_departure.csv (2026-11-01..2026-12-31)',
    'cleanRules': {'stayHrs': [2, 72], 'waitHrs': [0, 72], 'agg': 'median'},
    'stats': {
        'rows': len(recent),
        'ships': len(set(code_from_voy(r.get('vessel_voyage')) for r in recent)),
        'terminals': len(set((r.get('terminal') or '') for r in recent if r.get('terminal')))
    },
    'fleet': {
        'stayHrs': r1(st.median(fleet_stay)) if fleet_stay else 24.0,
        'waitHrs': r1(st.median(fleet_wait)) if fleet_wait else 0.0
    },
    'byShipTerminal': summarize(by_st),
    'byShipPort': summarize(by_sp),
    'byTerminal': summarize(by_t),
    'byPort': summarize(by_p)
}

with open(OUT_STAY, 'w', encoding='utf-8', newline='\n') as f:
    json.dump(stay_out, f, indent=2, ensure_ascii=False)

print('SPEED:', json.dumps(speed_out['stats']), 'fallback:', speed_out['fallback'])
print('  top ships:', [(k, v['n'], v['p10'], v['p50'], v['p90'], v['defaultSpeed']) for k, v in
                     sorted(profiles.items(), key=lambda x: -x[1]['n'])[:10]])
print('STAY:', json.dumps(stay_out['stats']), 'fleet:', stay_out['fleet'])
print('  byShipTerminal:', len(stay_out['byShipTerminal']), 'byTerminal:', len(stay_out['byTerminal']))
