"""Offline analysis pipeline for air-raid alert geographic propagation.

What this computes
------------------
For every ordered pair of oblasts (A, B) and a set of time windows W, the
*forward lead probability* P(A->B) = the fraction of B alert onsets that were
preceded by an A alert onset within W minutes. The directional signal for a
pair is the asymmetry D(A,B) = P(A->B) - P(B->A): a positive D means alerts
tend to appear in A *before* B, i.e. "the alert spreads from A to B".

Two things would fake this signal, and both are controlled for:

1. Base rate + no-direction common-cause. Eastern oblasts alert constantly and
   nationwide strikes light up many oblasts at once. Every candidate link is
   tested against a circular-shift null (rotate the leader's onset series by a
   random offset, preserving its rate and clustering but destroying alignment).
   Reported strength is z = (D_obs - mean(D_null)) / std(D_null). z is only a
   significance GATE; links are ranked by the effect size D, because a tiny but
   rock-solid effect should not outrank a large one.

2. The wave artifact. Western oblasts always lag simply because a nationwide
   wave reaches them later -- that is the wave's geography, not neighbour-to-
   neighbour propagation. So every onset is classified by how many oblasts are
   co-active in the preceding WAVE_WINDOW; the analysis is then re-run on
   ISOLATED target onsets only (few oblasts active). A link that survives there
   is directional even outside nationwide waves -- real local propagation. Links
   that vanish were wave artifacts. survives_isolated carries this verdict.

This is empirical lead-lag structure, not a causal claim.

Data
----
Primary source: Vadimkin air-raid-sirens archive, pinned to a commit. The
archive is air-raid sirens by construction (alert_type constant "air_raid").
The two official APIs (alerts.in.ua, api.ukrainealarm.com) are stubbed adapters
for the validation layer; both expose only a shallow recent window, which is why
long history comes from the archive.

Output (frozen artifacts in artifacts/, committed; the bot only reads these):
  - propagation.json          ranked links: all-events + isolated-events stats
  - oblast_index.json         node list + per-oblast onset / isolated counts
  - propagation_heatmap.png   two panels: all events vs isolated, E->W order
"""

from __future__ import annotations

import csv
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

import numpy as np
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #
HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
ART_DIR = os.path.join(HERE, "artifacts")

DATA_REPO = "Vadimkin/ukrainian-air-raid-sirens-dataset"
DATA_COMMIT = "dac507f80fe59ef62d67e80be1e6b9558f126b33"  # pinned 2026-06-20
DATA_FILE = "datasets/volunteer_data_en.csv"
RAW_URL = f"https://raw.githubusercontent.com/{DATA_REPO}/{DATA_COMMIT}/{DATA_FILE}"

WINDOWS_MIN = [5, 15, 30]      # lead-lag windows swept
NULL_SHUFFLES = 200            # circular-shift replicates per candidate
TOP_CANDIDATES = 120           # strongest raw links sent to the null test
Z_KEEP = 4.0                   # keep links with z >= this (significance gate)
MIN_EVENTS = 100               # ignore oblasts with too few onsets to be stable

WAVE_WINDOW_MIN = 30           # window for counting co-active oblasts
K_LOCAL = 4                    # isolated onset: <= this many oblasts active (incl self)

HEATMAP_WINDOW_MIN = 15        # window rendered in the figure

# Oblasts ordered roughly east -> west, so genuine inland propagation reads as
# structure above the diagonal in the heatmap. Display only.
ORDER = [
    "Luhanska oblast", "Donetska oblast", "Kharkivska oblast", "Zaporizka oblast",
    "Sumska oblast", "Dnipropetrovska oblast", "Khersonska oblast", "Poltavska oblast",
    "Chernihivska oblast", "Mykolaivska oblast", "Kirovohradska oblast", "Cherkaska oblast",
    "Kyiv City", "Kyivska oblast", "Odeska oblast", "Zhytomyrska oblast", "Vinnytska oblast",
    "Khmelnytska oblast", "Rivnenska oblast", "Ternopilska oblast", "Chernivetska oblast",
    "Volynska oblast", "Ivano-Frankivska oblast", "Lvivska oblast", "Zakarpatska oblast",
]

# Approximate land-border adjacency, symmetrized below. A heuristic cross-check:
# real local propagation should concentrate among neighbours. Verify before quoting.
_ADJ = {
    "Volynska oblast": ["Lvivska oblast", "Rivnenska oblast"],
    "Rivnenska oblast": ["Volynska oblast", "Lvivska oblast", "Ternopilska oblast", "Khmelnytska oblast", "Zhytomyrska oblast"],
    "Lvivska oblast": ["Volynska oblast", "Rivnenska oblast", "Ternopilska oblast", "Ivano-Frankivska oblast", "Zakarpatska oblast"],
    "Zakarpatska oblast": ["Lvivska oblast", "Ivano-Frankivska oblast"],
    "Ivano-Frankivska oblast": ["Lvivska oblast", "Zakarpatska oblast", "Chernivetska oblast", "Ternopilska oblast"],
    "Chernivetska oblast": ["Ivano-Frankivska oblast", "Ternopilska oblast", "Khmelnytska oblast", "Vinnytska oblast"],
    "Ternopilska oblast": ["Lvivska oblast", "Rivnenska oblast", "Khmelnytska oblast", "Chernivetska oblast", "Ivano-Frankivska oblast"],
    "Khmelnytska oblast": ["Rivnenska oblast", "Ternopilska oblast", "Chernivetska oblast", "Vinnytska oblast", "Zhytomyrska oblast"],
    "Zhytomyrska oblast": ["Rivnenska oblast", "Khmelnytska oblast", "Vinnytska oblast", "Kyivska oblast"],
    "Vinnytska oblast": ["Khmelnytska oblast", "Chernivetska oblast", "Zhytomyrska oblast", "Kyivska oblast", "Cherkaska oblast", "Kirovohradska oblast", "Odeska oblast"],
    "Kyivska oblast": ["Zhytomyrska oblast", "Vinnytska oblast", "Cherkaska oblast", "Poltavska oblast", "Chernihivska oblast", "Kyiv City"],
    "Kyiv City": ["Kyivska oblast"],
    "Chernihivska oblast": ["Kyivska oblast", "Poltavska oblast", "Sumska oblast"],
    "Sumska oblast": ["Chernihivska oblast", "Poltavska oblast", "Kharkivska oblast"],
    "Poltavska oblast": ["Kyivska oblast", "Cherkaska oblast", "Kirovohradska oblast", "Dnipropetrovska oblast", "Kharkivska oblast", "Sumska oblast", "Chernihivska oblast"],
    "Cherkaska oblast": ["Kyivska oblast", "Vinnytska oblast", "Kirovohradska oblast", "Poltavska oblast"],
    "Kirovohradska oblast": ["Cherkaska oblast", "Vinnytska oblast", "Odeska oblast", "Mykolaivska oblast", "Dnipropetrovska oblast", "Poltavska oblast"],
    "Dnipropetrovska oblast": ["Poltavska oblast", "Kharkivska oblast", "Donetska oblast", "Zaporizka oblast", "Khersonska oblast", "Mykolaivska oblast", "Kirovohradska oblast"],
    "Kharkivska oblast": ["Sumska oblast", "Poltavska oblast", "Dnipropetrovska oblast", "Donetska oblast", "Luhanska oblast"],
    "Luhanska oblast": ["Kharkivska oblast", "Donetska oblast"],
    "Donetska oblast": ["Luhanska oblast", "Kharkivska oblast", "Dnipropetrovska oblast", "Zaporizka oblast"],
    "Zaporizka oblast": ["Donetska oblast", "Dnipropetrovska oblast", "Khersonska oblast"],
    "Khersonska oblast": ["Mykolaivska oblast", "Dnipropetrovska oblast", "Zaporizka oblast"],
    "Mykolaivska oblast": ["Odeska oblast", "Kirovohradska oblast", "Dnipropetrovska oblast", "Khersonska oblast"],
    "Odeska oblast": ["Mykolaivska oblast", "Kirovohradska oblast", "Vinnytska oblast"],
}


def adjacency() -> dict[str, set[str]]:
    adj: dict[str, set[str]] = {k: set(v) for k, v in _ADJ.items()}
    for a, ns in list(adj.items()):
        for b in ns:
            adj.setdefault(b, set()).add(a)
    return adj


# --------------------------------------------------------------------------- #
# Canonical event model:  (oblast, started_at_epoch_seconds, alert_type)
# --------------------------------------------------------------------------- #
def _to_epoch(s: str) -> float:
    s = s.strip()  # archive "2022-02-25 16:36:22+00:00" or API ISO-8601 with T/Z
    try:
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def load_archive() -> list[tuple[str, float, str]]:
    """Vadimkin volunteer archive -> canonical events. All rows are air_raid."""
    os.makedirs(DATA_DIR, exist_ok=True)
    cache = os.path.join(DATA_DIR, "volunteer_data_en.csv")
    if not os.path.exists(cache):
        print(f"downloading {RAW_URL}")
        urllib.request.urlretrieve(RAW_URL, cache)
    events: list[tuple[str, float, str]] = []
    with open(cache, encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            events.append((row["region"].strip(), _to_epoch(row["started_at"]), "air_raid"))
    return events


# --- Official validation adapter: alerts.in.ua ------------------------------- #
# History endpoint (schema verified from devs.alerts.in.ua):
#   GET /v1/regions/{uid}/alerts/{period}.json   period in {week_ago, month_ago}
#   auth: Authorization: Bearer <token>   HARD limit 2 req/min on history
#   record: started_at, finished_at, alert_type, location_type, location_oblast_uid,
#           calculated (bool: finished_at predicted, not real), ...
#   alert_type: air_raid | artillery_shelling | urban_fights | chemical | nuclear
ALERTSINUA_BASE = "https://api.alerts.in.ua/v1"
ALERTSINUA_UID = {  # archive oblast name -> region uid (Crimea/Sevastopol omitted)
    "Khmelnytska oblast": 3, "Vinnytska oblast": 4, "Rivnenska oblast": 5,
    "Volynska oblast": 8, "Dnipropetrovska oblast": 9, "Zhytomyrska oblast": 10,
    "Zakarpatska oblast": 11, "Zaporizka oblast": 12, "Ivano-Frankivska oblast": 13,
    "Kyivska oblast": 14, "Kirovohradska oblast": 15, "Luhanska oblast": 16,
    "Mykolaivska oblast": 17, "Odeska oblast": 18, "Poltavska oblast": 19,
    "Sumska oblast": 20, "Ternopilska oblast": 21, "Kharkivska oblast": 22,
    "Khersonska oblast": 23, "Cherkaska oblast": 24, "Chernihivska oblast": 25,
    "Chernivetska oblast": 26, "Lvivska oblast": 27, "Donetska oblast": 28,
    "Kyiv City": 31,
}


def _alertsinua_get(url, token, max_retries=3):
    """GET + JSON with 429 backoff. Token rides in the header, never the URL or logs."""
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    for attempt in range(max_retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < max_retries:
                print(f"  429 rate-limited, backing off 60s (try {attempt+1})", flush=True)
                time.sleep(60)
                continue
            raise


def fetch_alertsinua(token, period="month_ago", cache_dir=None, sleep_s=31):
    """alerts.in.ua recent window -> canonical air_raid oblast onsets.

    Throttled under the 2 req/min history limit and cached to disk, so the ~13 min
    pull happens once. Per-oblast failures are skipped (partial result over none).
    Returns [(oblast, onset_epoch, "air_raid"), ...]. Validation layer only; never
    called from the bot path. `calculated` (predicted finished_at) is counted for
    transparency but does not affect onset-based lead-lag.
    """
    cache_dir = cache_dir or os.path.join(DATA_DIR, "alertsinua_cache")
    os.makedirs(cache_dir, exist_ok=True)
    events, n_calc, n_ok = [], 0, 0
    for name, uid in ALERTSINUA_UID.items():
        cache = os.path.join(cache_dir, f"{uid}_{period}.json")
        try:
            if os.path.exists(cache):
                with open(cache, encoding="utf-8") as fh:
                    data = json.load(fh)
            else:
                data = _alertsinua_get(
                    f"{ALERTSINUA_BASE}/regions/{uid}/alerts/{period}.json", token)
                with open(cache, "w", encoding="utf-8") as fh:
                    json.dump(data, fh, ensure_ascii=False)
                recs0 = data["alerts"] if isinstance(data, dict) else data
                print(f"  fetched uid {uid:>2} {name}: {len(recs0)} records", flush=True)
                time.sleep(sleep_s)
        except Exception as e:
            print(f"  WARN uid {uid:>2} {name}: {type(e).__name__}, skipping", flush=True)
            continue
        recs = data["alerts"] if isinstance(data, dict) else data
        n_ok += 1
        for rec in recs:
            # live official data is mostly raion/hromada-level; roll every air_raid
            # alert in this region up to its oblast (episode-merged by the caller)
            if rec.get("alert_type") == "air_raid":
                events.append((name, _to_epoch(rec["started_at"]), "air_raid"))
                n_calc += bool(rec.get("calculated"))
    print(f"alerts.in.ua {period}: {len(events)} air_raid onsets (all sub-levels) across "
          f"{n_ok}/{len(ALERTSINUA_UID)} oblasts ({n_calc} predicted end-time)", flush=True)
    return events


def fetch_gov(api_key: str) -> list[tuple[str, float, str]]:
    """api.ukrainealarm.com regionHistory (last 25 alerts/region) -> canonical.

    GET /api/v3/alerts/regionHistory   header: Authorization: <key>
    Field names NOT yet verified (Swagger gated). Confirm the alert object in the
    official client's docs/Alert.md before mapping started_at/alert_type.
    """
    raise NotImplementedError("confirm field names from Swagger, then map to canonical")


# --------------------------------------------------------------------------- #
# Series, co-activity, lead-lag
# --------------------------------------------------------------------------- #
def build_series(events) -> dict[str, np.ndarray]:
    by: dict[str, list[float]] = {}
    for oblast, ts, atype in events:
        if atype == "air_raid":
            by.setdefault(oblast, []).append(ts)
    return {k: np.sort(np.asarray(v, dtype=float)) for k, v in by.items()}


def merge_series(series, gap_s):
    """Collapse onsets closer than gap_s into one episode onset (keep the first).
    Rolls sub-oblast official alerts up to oblast-level episodes, comparable to the
    archive's oblast sirens. The archive is already oblast-level, so it is unchanged
    in practice only if passed through with a small gap."""
    out = {}
    for n, arr in series.items():
        merged, prev = [], None
        for t in arr:
            if prev is None or t - prev > gap_s:
                merged.append(t)
            prev = t
        out[n] = np.asarray(merged, dtype=float)
    return out


def wave_sizes(series, names, T_s: float) -> dict[str, np.ndarray]:
    """For each oblast onset, how many distinct oblasts are active in [t-T, t]."""
    out = {}
    for b in names:
        tb = series[b]
        cnt = np.zeros(len(tb), dtype=np.int32)
        for a in names:
            ta = series[a]
            hi = np.searchsorted(ta, tb, side="right")        # a-onsets <= t
            lo = np.searchsorted(ta, tb - T_s, side="left")   # a-onsets >= t-T
            cnt += (hi - lo) > 0
        out[b] = cnt
    return out


def lead_p(leader, target, window_s, tmask=None) -> float:
    """Fraction of (masked) target onsets preceded by a leader onset in (0, W]."""
    tt = target if tmask is None else target[tmask]
    if len(leader) == 0 or len(tt) == 0:
        return 0.0
    idx = np.searchsorted(leader, tt, side="right")
    prev = leader[np.clip(idx - 1, 0, len(leader) - 1)]
    lag = tt - prev
    match = (idx > 0) & (lag > 0) & (lag <= window_s)
    return float(match.sum()) / len(tt)


def lead_full(leader, target, window_s, tmask=None):
    tt = target if tmask is None else target[tmask]
    if len(leader) == 0 or len(tt) == 0:
        return 0.0, None
    idx = np.searchsorted(leader, tt, side="right")
    prev = leader[np.clip(idx - 1, 0, len(leader) - 1)]
    lag = tt - prev
    match = (idx > 0) & (lag > 0) & (lag <= window_s)
    n = int(match.sum())
    return n / len(tt), (float(np.median(lag[match])) if n else None)


def cshift(times, t0, span, rng):
    s = (times - t0 + rng.uniform(0.0, span)) % span + t0
    s.sort()
    return s


def null_D(leader, target, window_s, d_obs, t0, span, rng):
    """Null for the all-events directional excess D = P(A->B) - P(B->A)."""
    ds = np.empty(NULL_SHUFFLES)
    for k in range(NULL_SHUFFLES):
        ls = cshift(leader, t0, span, rng)
        ds[k] = lead_p(ls, target, window_s) - lead_p(target, ls, window_s)
    sd = ds.std()
    z = (d_obs - ds.mean()) / sd if sd > 0 else 0.0
    pval = (np.sum(ds >= d_obs) + 1) / (NULL_SHUFFLES + 1)
    return float(z), float(pval)


def null_fwd(leader, target_sub, window_s, p_obs, t0, span, rng):
    """Null for forward lead over a FIXED target subset (used for isolated test)."""
    if len(target_sub) == 0:
        return 0.0, 1.0
    ps = np.empty(NULL_SHUFFLES)
    for k in range(NULL_SHUFFLES):
        ls = cshift(leader, t0, span, rng)
        ps[k] = lead_p(ls, target_sub, window_s)
    sd = ps.std()
    z = (p_obs - ps.mean()) / sd if sd > 0 else 0.0
    pval = (np.sum(ps >= p_obs) + 1) / (NULL_SHUFFLES + 1)
    return float(z), float(pval)


# --------------------------------------------------------------------------- #
# Pipeline
# --------------------------------------------------------------------------- #
def main() -> None:
    rng = np.random.default_rng(42)
    os.makedirs(ART_DIR, exist_ok=True)

    events = load_archive()
    series = build_series(events)
    names = [n for n in series if len(series[n]) >= MIN_EVENTS]
    all_ts = np.concatenate([series[n] for n in names])
    t0, t1 = float(all_ts.min()), float(all_ts.max())
    span = t1 - t0
    adj = adjacency()

    # Co-activity classification: isolated target onsets (outside nationwide waves).
    waves = wave_sizes(series, names, WAVE_WINDOW_MIN * 60.0)
    iso = {n: (waves[n] <= K_LOCAL) for n in names}
    wsz_all = np.concatenate([waves[n] for n in names])
    print(f"{len(events)} events | {len(names)} oblasts >= {MIN_EVENTS} onsets "
          f"| {datetime.fromtimestamp(t0, timezone.utc).date()} -> "
          f"{datetime.fromtimestamp(t1, timezone.utc).date()}")
    pct = np.percentile(wsz_all, [50, 75, 90, 95, 99])
    print(f"co-active oblasts in {WAVE_WINDOW_MIN}min  median/p75/p90/p95/p99 = "
          f"{pct.astype(int).tolist()}  | isolated (<= {K_LOCAL}): "
          f"{100*np.mean(wsz_all <= K_LOCAL):.0f}% of onsets")

    # Observed forward probabilities for every ordered pair and window (all events).
    P = {}
    for w in WINDOWS_MIN:
        ws = w * 60.0
        for a in names:
            for b in names:
                if a != b:
                    P[(w, a, b)] = lead_full(series[a], series[b], ws)

    # Candidate directed links by all-events asymmetry.
    candidates = []
    for w in WINDOWS_MIN:
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                a, b = names[i], names[j]
                d = P[(w, a, b)][0] - P[(w, b, a)][0]
                leader, target = (a, b) if d > 0 else (b, a)
                p_fwd, med = P[(w, leader, target)]
                candidates.append({
                    "from": leader, "to": target, "window_min": w,
                    "asymmetry": abs(d), "p_forward": p_fwd,
                    "p_backward": P[(w, target, leader)][0], "median_lag_s": med,
                    "n_target": int(len(series[target])),
                    "adjacent": target in adj.get(leader, set()),
                })
    candidates.sort(key=lambda c: c["asymmetry"], reverse=True)

    # Significance + isolated-event test on the strongest candidates.
    links = []
    for c in candidates[:TOP_CANDIDATES]:
        A, B, ws = c["from"], c["to"], c["window_min"] * 60.0
        z, pval = null_D(series[A], series[B], ws, c["asymmetry"], t0, span, rng)
        if z < Z_KEEP:
            continue
        # isolated-event re-analysis: target onsets outside nationwide waves
        pf_iso, med_iso = lead_full(series[A], series[B], ws, tmask=iso[B])
        pb_iso = lead_p(series[B], series[A], ws, tmask=iso[A])
        d_iso = pf_iso - pb_iso
        z_iso, pv_iso = null_fwd(series[A], series[B][iso[B]], ws, pf_iso, t0, span, rng)
        survives = bool(z_iso >= Z_KEEP and d_iso > 0)
        links.append({
            "from": A, "to": B, "window_min": c["window_min"],
            "adjacent": c["adjacent"], "n_target": c["n_target"],
            "asymmetry": round(c["asymmetry"], 4), "p_forward": round(c["p_forward"], 4),
            "p_backward": round(c["p_backward"], 4),
            "median_lag_min": round(med / 60, 1) if med else None,
            "z": round(z, 2), "p_value": round(pval, 4),
            "n_target_isolated": int(iso[B].sum()),
            "asymmetry_isolated": round(d_iso, 4), "p_forward_isolated": round(pf_iso, 4),
            "p_backward_isolated": round(pb_iso, 4),
            "median_lag_min_isolated": round(med_iso / 60, 1) if med_iso else None,
            "z_isolated": round(z_iso, 2), "p_value_isolated": round(pv_iso, 4),
            "survives_isolated": survives,
        })
    links.sort(key=lambda c: c["asymmetry"], reverse=True)  # rank by effect size
    surv = [c for c in links if c["survives_isolated"]]

    # --- freeze artifacts --------------------------------------------------- #
    meta = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": DATA_REPO, "commit": DATA_COMMIT, "file": DATA_FILE,
        "alert_type": "air_raid", "n_events": len(events),
        "date_range_utc": [datetime.fromtimestamp(t0, timezone.utc).isoformat(),
                           datetime.fromtimestamp(t1, timezone.utc).isoformat()],
        "windows_min": WINDOWS_MIN, "null_shuffles": NULL_SHUFFLES, "z_keep": Z_KEEP,
        "wave_window_min": WAVE_WINDOW_MIN, "k_local": K_LOCAL,
        "ranking": "effect size D (asymmetry); z is a significance gate",
        "metric": "directional lead excess D = P(A->B) - P(B->A) on alert onsets",
        "isolated": "re-test on target onsets with <= k_local oblasts co-active in "
                    "wave_window; survives_isolated => directional outside nationwide waves",
        "note": "empirical lead-lag co-occurrence, not a causal claim",
    }
    with open(os.path.join(ART_DIR, "propagation.json"), "w", encoding="utf-8") as fh:
        json.dump({"meta": meta, "links": links}, fh, indent=2, ensure_ascii=False)
    with open(os.path.join(ART_DIR, "oblast_index.json"), "w", encoding="utf-8") as fh:
        json.dump({"analysed": names,
                   "onsets": {n: int(len(series[n])) for n in sorted(series)},
                   "isolated_onsets": {n: int(iso[n].sum()) for n in names}}, fh,
                  indent=2, ensure_ascii=False)

    render_heatmap(series, names, iso)

    # --- console summary ---------------------------------------------------- #
    print(f"kept {len(links)} significant links (z >= {Z_KEEP}); "
          f"{len(surv)} survive the isolated-event test")
    print("\ntop 12 links by effect size D (all events):  [* = survives isolation]")
    for c in links[:12]:
        flag = "*" if c["survives_isolated"] else " "
        print(f" {flag} {c['from']:>22} -> {c['to']:<22} {c['window_min']:>2}m "
              f"D={c['asymmetry']:.2f} Pf={c['p_forward']:.2f} "
              f"Diso={c['asymmetry_isolated']:+.2f} ziso={c['z_isolated']:>6.1f} "
              f"{'Y' if c['adjacent'] else 'n'}")
    print("\ntop 12 links that SURVIVE isolation, by isolated effect size:")
    for c in sorted(surv, key=lambda x: -x["asymmetry_isolated"])[:12]:
        print(f"   {c['from']:>22} -> {c['to']:<22} {c['window_min']:>2}m "
              f"Diso={c['asymmetry_isolated']:.2f} Pf_iso={c['p_forward_isolated']:.2f} "
              f"lag={c['median_lag_min_isolated']}m {'Y' if c['adjacent'] else 'n'}")


def render_heatmap(series, names, iso) -> None:
    order = [n for n in ORDER if n in names]
    ws = HEATMAP_WINDOW_MIN * 60.0
    n = len(order)
    D_all = np.zeros((n, n))
    D_iso = np.zeros((n, n))
    for i, a in enumerate(order):
        for j, b in enumerate(order):
            if i != j:
                D_all[i, j] = lead_p(series[a], series[b], ws) - lead_p(series[b], series[a], ws)
                D_iso[i, j] = (lead_p(series[a], series[b], ws, iso[b])
                               - lead_p(series[b], series[a], ws, iso[a]))
    vmax = float(np.abs(D_all).max()) or 1.0
    labels = [s.replace(" oblast", "").replace("Kyiv City", "Kyiv (city)") for s in order]

    fig, axes = plt.subplots(1, 2, figsize=(20, 9))
    for ax, M, title in ((axes[0], D_all, "ALL events"),
                         (axes[1], D_iso, f"ISOLATED events only (<= {K_LOCAL} oblasts co-active)")):
        im = ax.imshow(M, cmap="RdBu_r", vmin=-vmax, vmax=vmax)
        ax.set_xticks(range(n)); ax.set_xticklabels(labels, rotation=90, fontsize=7)
        ax.set_yticks(range(n)); ax.set_yticklabels(labels, fontsize=7)
        ax.set_xlabel("target (alert later)"); ax.set_ylabel("leader (alert first)")
        ax.set_title(title)
        fig.colorbar(im, ax=ax, shrink=0.7, label="red: row leads col")
    fig.suptitle(f"Directional air-raid lead excess  D = P(row->col) - P(col->row)   "
                 f"window {HEATMAP_WINDOW_MIN} min, oblasts ordered east -> west\n"
                 f"left: the nationwide-wave gradient;  right: what survives once waves are removed",
                 fontsize=12)
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    fig.savefig(os.path.join(ART_DIR, "propagation_heatmap.png"), dpi=120)
    plt.close(fig)


if __name__ == "__main__":
    main()
