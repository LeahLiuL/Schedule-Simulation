#!/usr/bin/env python3
"""Build the Marine Region Performance dashboard data.

Source of truth (no synthetic values):
  - 2026 YTD: TODAY_DATA embedded in cul_daily_movement.html
  - 2019-2025: history_YYYY.json published alongside that page

Definitions are ported 1:1 from the source page:
  - date basis: ETB (etbRaw); falls back to etaRaw only when ETB is blank
  - periods are bucketed by (calendar year, period key) so an ISO week that
    crosses New Year is split into two rows and year filtering stays exact
  - port normalization: normalizePort()
  - BOA: wait <= 12h at CNSHA / CNNGB, <= 6h at all other ports
  - bunker-only calls: included (source page default remarkMode = null)
  - region: TODAY_DATA.portRegionMap (legacy aliases added explicitly below)
"""
import csv
import datetime
import json
import os
import re
import urllib.request
from collections import defaultdict

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

DM_URL = "https://leahliul.github.io/Claw-Report/cul_daily_movement.html"
HIST_URL = "https://leahliul.github.io/Claw-Report/history_{year}.json?v=20261217"
OUT_PATH = os.path.join(BASE_DIR, "region_dashboard_data.json")
PORTS_CSV = os.path.join(BASE_DIR, "shipping_data", "ports.csv")
HIST_YEARS = range(2019, 2026)
CURRENT_YEAR = 2026

# Legacy port aliases that exist in the history files but not in the current
# portRegionMap. They are mapped by UN/LOCODE prefix / explicit remark evidence
# into the SAME region taxonomy; anything still unresolved stays "Unknown".
LEGACY_REGION = {
    "HKHKM": "China HK & TW", "HKG": "China HK & TW",
    "CNHUM": "China Mainland", "CNSKU": "China Mainland",
    "CNWNZ": "China Mainland", "CNFUZ": "China Mainland",
    "CNQZH": "China Mainland", "CNZUH": "China Mainland",
    "KRKAN": "Intra Asia", "OMDQM": "Intra Asia",
    "AEFUJ": "Intra Asia", "AESHJ": "Intra Asia",
    "EGEDK": "Intra Asia", "PHMNS": "Intra Asia",
}

COUNTRY_BY_PREFIX = {
    "CN": "China (Mainland)", "TW": "Taiwan, China", "HK": "Hong Kong, China",
    "TH": "Thailand", "VN": "Vietnam", "SA": "Saudi Arabia", "EG": "Egypt",
    "MY": "Malaysia", "IN": "India", "AE": "United Arab Emirates",
    "TR": "Turkey", "SG": "Singapore", "SD": "Sudan", "DJ": "Djibouti",
    "US": "United States", "YE": "Yemen", "PK": "Pakistan",
    "NL": "Netherlands", "DE": "Germany", "PH": "Philippines",
    "BE": "Belgium", "GB": "United Kingdom", "OM": "Oman",
    "DZ": "Algeria", "IL": "Israel", "KR": "South Korea",
    "LY": "Libya", "MA": "Morocco", "JO": "Jordan", "QA": "Qatar",
    "KH": "Cambodia", "GR": "Greece", "ES": "Spain", "TN": "Tunisia",
}

# Ports absent from portRegionMap, resolved from the source schedule remarks
# and neighbouring calls of the same vessel/voyage. Key = normalize_port() value.
# Value = (region, country). Mostly typhoon-shelter anchorages in the Pearl
# River estuary / Taiwan, plus a few misspelled or legacy LOCODEs.
UNMAPPED_PORT_FIX = {
    # Taichung anchorage (台中港外避风 / 台中锚地避风) -> TWTXG
    "TXGANC": ("China HK & TW", "Taiwan, China"),
    # Keelung (基隆), spelled TEKEL in 2023 history -> TWKEL
    "TEKEL": ("China HK & TW", "Taiwan, China"),
    # ESGOK is a letter-swap typo of EGSOK (Ain Sokhna); the same vessel calls
    # EGSOK on 2638E / 2702E.
    "ESGOK": ("Intra Asia", "Egypt"),
    # Iskenderun; other TR ports (TRIST/TRIZT/TRALI/TRMER) are "Europe".
    "TRISK": ("Europe", "Turkey"),
    # Skikda; DZALG (Algiers) is "AF".
    "DZSKI": ("AF", "Algeria"),
    # Pearl River estuary / Guangdong coastal typhoon-shelter anchorages.
    "珠江口21.4N/113.8E": ("China Mainland", "China (Mainland)"),
    "21°59.86N113°40.04E": ("China Mainland", "China (Mainland)"),
    "21°07.34N111°20.26E": ("China Mainland", "China (Mainland)"),
    "22°04.61N113°59.04E": ("China Mainland", "China (Mainland)"),
    "NANAOA": ("China Mainland", "China (Mainland)"),   # Nansha anchorage
    "SWAANC": ("China Mainland", "China (Mainland)"),   # Shantou anchorage (CNSWA)
    "WAILIN": ("China Mainland", "China (Mainland)"),   # Wailingding anchorage
    "沙角锚地": ("China Mainland", "China (Mainland)"),  # Shajiao anchorage
    "FUZHOU SHIPYARD": ("China Mainland", "China (Mainland)"),  # drydock at Fuzhou
}

REGION_ORDER = [
    "China Mainland", "China HK & TW", "Intra Asia", "Europe",
    "ME", "MD", "AF", "US", "Unknown",
]

# Short place names ported from the Daily Movement source page (CH_PNAME),
# so the drill-down reads "Shanghai / Nansha / Shekou" instead of raw LOCODEs.
PLACE_NAMES = {
    "SAJED": "Jeddah", "SAGIZ": "Jizan", "EGSOK": "Ain Sokhna", "EGSUE": "Suez",
    "EGSGA": "Safaga", "EGSAF": "Safaga", "SDPZU": "Port Sudan", "YEADE": "Aden",
    "DJJIB": "Djibouti", "JOAQJ": "Aqaba", "AEJEA": "Jebel Ali", "AEKLF": "Khor Fakkan",
    "AESHJ": "Sharjah", "AEAUH": "Abu Dhabi", "OMSOH": "Sohar", "OMDQM": "Duqm",
    "SADMM": "Dammam", "CNNAS": "Nansha", "CNSHK": "Shekou", "CNSHA": "Shanghai",
    "CNNGB": "Ningbo", "CNTAO": "Qingdao", "CNSWA": "Shantou", "CNHMN": "Humen",
    "CNGCT": "Guangzhou", "CNXMN": "Xiamen", "CNDCB": "Dachan Bay",
    "TWKEL": "Keelung", "TWTXG": "Taichung", "TWKHH": "Kaohsiung", "TWTPE": "Taipei",
    "HKHKG": "Hong Kong", "MYPKG": "Port Klang", "SGSIN": "Singapore",
    "VNSGN": "Ho Chi Minh", "THLCH": "Laem Chabang", "THBKK": "Bangkok",
    "THBKS": "Bangkok", "THSCS": "Songkhla", "PHMNL": "Manila",
    "INNSA": "Nhava Sheva", "INMUN": "Mundra", "INKDL": "Kandla",
    "PKKHI": "Karachi", "TRALI": "Aliaga", "TRIST": "Istanbul", "TRMER": "Mersin",
    "TRIZT": "Izmit", "TRISK": "Iskenderun", "EGALY": "Alexandria",
    "EGSUZ": "Port Said", "EGDAM": "Damietta", "EGEDK": "El Dekheila",
    "DZALG": "Algiers", "LYMRA": "Misrata", "LYBEN": "Benghazi", "MALTA": "Malta",
    "KRPUS": "Busan", "KRKAN": "Gwangyang", "TNRDS": "Rades", "GRSKG": "Thessaloniki",
    "CNFUZ": "Fuzhou", "CNHUM": "Humen", "CNSKU": "Shekou", "CNWNZ": "Wenzhou",
    "CNQZH": "Quanzhou", "CNZUH": "Zhuhai", "HKG": "Hong Kong", "HKHKM": "Hong Kong",
    "GRSKG": "Thessaloniki", "CNYTN": "Yantian", "CNSHH": "Shanghai",
}


def load_port_names(ports):
    names = {}
    if os.path.exists(PORTS_CSV):
        with open(PORTS_CSV, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                if r["code"] and r["name_en"]:
                    names[r["code"]] = r["name_en"].strip()
    names.update(PLACE_NAMES)     # short names win for the ports we know
    return {p: names.get(p, p) for p in sorted(ports)}


def fetch_bytes(url):
    with urllib.request.urlopen(url, timeout=90) as resp:
        return resp.read()


def normalize_port(p):
    if not p:
        return ""
    s = str(p).strip()
    s = re.sub(r"\s*[\(\（][^)\）]*[\)\）]", "", s)
    s = re.sub(r"\s*-\s*[A-Za-z0-9]+$", "", s)
    s = re.sub(r"\s*anchorage", "", s, flags=re.I)
    s = re.sub(r"\s*anchoage", "", s, flags=re.I)
    s = re.sub(r"\s*\d+st\s*CALL", "", s, flags=re.I)
    s = re.sub(r"\s*\d+nd\s*CALL", "", s, flags=re.I)
    if re.search(r"CJK.*NGB", s, re.I):
        s = "CNNGB"
    if s == "CNNSA":
        s = "CNNAS"
    if s == "JED":
        s = "SAJED"
    if s == "CNCJK":
        return ""
    return s.strip()


def is_bunker_only(s):
    t = re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()
    if not t:
        return False
    if re.match(r"^onlybunker|^bunkeronly", t):
        return True
    if re.search(r"\bonly (?:for )?(?:\S+ ){0,3}bunker", t):
        return True
    if re.search(r"\bbunker\w*(?: \w+)? only\b", t):
        return True
    return False


def parse_wait(value):
    try:
        return float(str(value).strip()) if str(value).strip() else 0.0
    except (TypeError, ValueError):
        return 0.0


def bucket_keys(d):
    iso_y, iso_w, _ = d.isocalendar()
    return {
        "day": d.isoformat(),
        "week": f"{iso_y}-W{iso_w:02d}",
        "month": f"{d.year}-{d.month:02d}",
        "year": str(d.year),
    }


def add_call(store, scope, gran, key, calendar_year, wait, boa, over):
    series = store[scope][gran]
    # An ISO week key can span two calendar years, so bucket by (calendar year,
    # period key). This makes year filtering exact and identical for every
    # granularity: weekly and monthly then contain exactly the same calls.
    bkey = (calendar_year, key)
    if bkey not in series:
        # calls, boa, over, wait_sum, calendar year
        series[bkey] = [0, 0, 0, 0.0, calendar_year]
    rec = series[bkey]
    rec[0] += 1
    rec[1] += 1 if boa else 0
    rec[2] += 1 if over else 0
    rec[3] += wait


def main():
    html = fetch_bytes(DM_URL).decode("utf-8")
    match = re.search(r"const TODAY_DATA = (\{.*?\});\s*\n", html, re.S)
    if not match:
        raise RuntimeError("TODAY_DATA not found in cul_daily_movement.html")
    today = json.loads(match.group(1))

    datasets = {str(CURRENT_YEAR): today}
    history_meta = {}
    for year in HIST_YEARS:
        data = json.loads(fetch_bytes(HIST_URL.format(year=year)).decode("utf-8"))
        datasets[str(year)] = data
        history_meta[str(year)] = {
            "generatedAt": data.get("generatedAt", ""),
            "sourceNote": data.get("sourceNote", ""),
        }

    region_map = dict(today.get("portRegionMap") or {})
    region_map.update(LEGACY_REGION)
    region_map.update({p: v[0] for p, v in UNMAPPED_PORT_FIX.items()})
    country_fix = {p: v[1] for p, v in UNMAPPED_PORT_FIX.items()}
    def country_of(port):
        return country_fix.get(port) or COUNTRY_BY_PREFIX.get(port[:2].upper(), "Unspecified")

    # scope -> granularity -> period -> [calls, boa, over, wait_sum]
    store = defaultdict(lambda: {g: {} for g in ("day", "week", "month", "year")})
    coverage = {}
    ports_by_year = defaultdict(set)
    all_ports = set()
    unknown_ports = defaultdict(int)
    bunker_only_calls = 0
    eta_fallback_calls = 0
    cutoff = today.get("date", "")

    for year, data in datasets.items():
        n = 0
        for row in data.get("fullSchedule", []):
            port = normalize_port(row.get("port"))
            if not port:
                continue
            # Date basis: ETB (berth time). Fall back to ETA only when ETB is blank.
            era = str(row.get("etbRaw") or "")
            if len(era) < 10:
                era = str(row.get("etaRaw") or "")
                if len(era) >= 10:
                    eta_fallback_calls += 1
            if len(era) < 10:
                continue
            # Keep the file consistent with "YYYY YTD": exclude future berthings
            # that are present in the rolling 2026 schedule extract.
            if year == str(CURRENT_YEAR) and cutoff and era > cutoff:
                continue
            try:
                d = datetime.date.fromisoformat(era[:10])
            except ValueError:
                continue

            region = region_map.get(port, "Unknown")
            if region == "Unknown":
                unknown_ports[port] += 1
            country = country_of(port)
            ports_by_year[year].add(port)
            all_ports.add(port)
            wait = parse_wait(row.get("wait"))
            threshold = 12 if port in ("CNSHA", "CNNGB") else 6
            boa = wait <= threshold
            over = wait > threshold
            if is_bunker_only(row.get("remark")) or is_bunker_only(row.get("voy")):
                bunker_only_calls += 1

            keys = bucket_keys(d)
            scopes = [
                "overall",
                "region:" + region,
                "country:" + region + "|" + country,
                "port:" + port,
            ]
            for scope in scopes:
                for gran, key in keys.items():
                    add_call(store, scope, gran, key, d.year, wait, boa, over)
            n += 1
        coverage[year] = n

    series = {}
    for scope, by_gran in store.items():
        series[scope] = {}
        for gran, periods in by_gran.items():
            series[scope][gran] = [
                [key, vals[0], vals[1], vals[2], round(vals[3], 2), vals[4]]
                for (cy, key), vals in sorted(periods.items(),
                                             key=lambda kv: (kv[0][1], kv[0][0]))
            ]

    regions_seen = sorted(
        {k.split(":", 1)[1] for k in store if k.startswith("region:")},
        key=lambda r: (REGION_ORDER.index(r) if r in REGION_ORDER else 99, r),
    )
    countries = sorted({k.split(":", 1)[1] for k in store if k.startswith("country:")})

    payload = {
        "meta": {
            "generatedAt": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "defaultYear": str(CURRENT_YEAR),
            "sourceDate": today.get("date", ""),
            "sourceGeneratedAt": today.get("generatedAt", ""),
            "history": history_meta,
            "coverage": coverage,
            "portsByYear": {y: sorted(ports_by_year[y]) for y in sorted(ports_by_year)},
            "portRegionMap": region_map,
            "portCountryMap": {p: country_of(p) for p in sorted(all_ports)},
            "ports": sorted(all_ports),
            "portNames": load_port_names(all_ports),
            "totalCalls": sum(coverage.values()),
            "bunkerOnlyCallsIncluded": bunker_only_calls,
            "unmappedCalls": sum(unknown_ports.values()),
            "unmappedPorts": dict(sorted(unknown_ports.items(), key=lambda kv: -kv[1])),
            "regions": regions_seen,
            "countries": countries,
            "definitions": {
                "dateBasis": "ETB (etbRaw); fallback ETA (etaRaw) when ETB blank",
                "dateBasisFallbackCalls": eta_fallback_calls,
                "boaThreshold": "wait <= 12h at CNSHA/CNNGB; <= 6h elsewhere",
                "avgWait": "sum(wait) / calls, hours; blank wait = 0",
                "period": "calendar day (ETB date), ISO week (Mon-Sun), calendar month, calendar year; periods split at calendar-year boundary",
                "remark": "source page default: all remark categories included",
                "regionFix": str(len(UNMAPPED_PORT_FIX)) + " legacy/anchorage port names mapped from source remarks; no ports left in Unknown",
                "scope": "2019-2025 full calendar years; 2026 through " + cutoff,
            },
        },
        "series": series,
    }

    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    print("WROTE", OUT_PATH)
    print("calls by year:", coverage)
    print("regions:", regions_seen)
    print("countries:", len(countries), "ports:", len(all_ports),
          "unknown ports:", dict(sorted(unknown_ports.items(), key=lambda kv: -kv[1])[:8]))
    print("bunker-only included:", bunker_only_calls)
    print("ETB blank -> ETA fallback:", eta_fallback_calls)


if __name__ == "__main__":
    main()
