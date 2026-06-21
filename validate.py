"""Validation layer: does the archive's headline propagation reproduce on an
independent official source?

Pulls the alerts.in.ua recent month via the throttled + cached adapter in
analyze.py, runs the identical lead-lag + isolated-event logic, and checks
whether the genuine local-propagation links from the frozen archive still hold.

One month is thin for the sparse western pairs, so a low target count is reported
as "inconclusive (sparse)", not as a failure to reproduce. The `calculated`
(predicted finished_at) flag does not affect onset-based lead-lag. Run after the
adapter cache is populated (analyze.fetch_alertsinua reads cache instantly).
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone

import numpy as np

import analyze as A

MIN_N = 15           # official target episodes needed before we judge a link
Z_OK = 2.0           # relaxed significance gate for one month of data
MERGE_GAP_MIN = 30   # roll sub-oblast alerts into oblast episodes (live API is raion-level)
WINDOW_DAYS = 33     # month_ago is ~1 month; clip stale stragglers so the null span is real
HERE = os.path.dirname(os.path.abspath(__file__))


def load_env_token():
    p = os.path.join(HERE, ".env")
    if os.path.exists(p):
        for line in open(p, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())
    return os.environ.get("ALERTSINUA_TOKEN")


def headline_links():
    """Travel-tier surviving links from the frozen archive, one per directed pair."""
    with open(os.path.join(A.ART_DIR, "propagation.json"), encoding="utf-8") as fh:
        links = json.load(fh)["links"]
    best = {}
    for c in links:
        lag = c["median_lag_min_isolated"]
        if not c["survives_isolated"] or lag is None or lag < 1.0:
            continue  # survivors only, and skip sub-minute co-triggers
        k = (c["from"], c["to"])
        if k not in best or c["asymmetry_isolated"] > best[k]["asymmetry_isolated"]:
            best[k] = c
    return sorted(best.values(), key=lambda c: c["asymmetry_isolated"], reverse=True)


def _date(t):
    return datetime.fromtimestamp(t, timezone.utc).date().isoformat()


def main():
    token = load_env_token()
    print("token loaded:", "yes" if token else "no")

    events = A.fetch_alertsinua(token)            # reads cache if populated
    if not events:
        print("no official data available; nothing to validate.")
        return
    # month_ago is a ~1-month window; clip stale stragglers (e.g. a lone 2022
    # occupied-oblast record) so the null's circular shift spans the real window.
    max_ts = max(ts for _, ts, _ in events)
    cutoff = max_ts - WINDOW_DAYS * 86400.0
    events = [e for e in events if e[1] >= cutoff]
    off = A.merge_series(A.build_series(events), MERGE_GAP_MIN * 60.0)  # sub-oblast -> episodes
    names = [n for n in off if len(off[n]) > 0]
    if not names:
        print("no official data available; nothing to validate.")
        return

    all_ts = np.concatenate([off[n] for n in names])
    t0, t1 = float(all_ts.min()), float(all_ts.max())
    span = max(t1 - t0, 1.0)
    days = span / 86400.0
    n_merged = sum(len(off[n]) for n in names)
    wsz = A.wave_sizes(off, names, A.WAVE_WINDOW_MIN * 60.0)
    iso = {n: (wsz[n] <= A.K_LOCAL) for n in names}
    rng = np.random.default_rng(42)

    print(f"\nofficial window: {len(events)} raw air_raid onsets -> {n_merged} oblast "
          f"episodes (merged at {MERGE_GAP_MIN}min), {len(names)} oblasts, "
          f"~{days:.0f} days ({_date(t0)} -> {_date(t1)})\n")
    print(f"{'archive link (survives, travel-tier)':>44} {'win':>4} {'offD':>6} "
          f"{'z':>5} {'nB':>5}  verdict")

    rows = []
    for c in headline_links():
        A_, B_, w = c["from"], c["to"], c["window_min"]
        ws = w * 60.0
        a_ser, b_ser = off.get(A_), off.get(B_)
        D_all = z_all = D_iso = None
        nB = 0 if b_ser is None else int(len(b_ser))
        if a_ser is None or b_ser is None or nB == 0:
            verdict = "no official data"
        else:
            p_fwd, _ = A.lead_full(a_ser, b_ser, ws)
            D_all = p_fwd - A.lead_p(b_ser, a_ser, ws)
            z_all, _ = A.null_D(a_ser, b_ser, ws, D_all, t0, span, rng)
            D_iso = (A.lead_p(a_ser, b_ser, ws, iso.get(B_))
                     - A.lead_p(b_ser, a_ser, ws, iso.get(A_)))
            if nB < MIN_N:
                verdict = "inconclusive (sparse)"
            elif D_all > 0 and z_all >= Z_OK:
                verdict = "reproduces"
            else:
                verdict = "not reproduced"

        label = f"{A_.replace(' oblast','')} -> {B_.replace(' oblast','')}"
        d_s = f"{D_all:+.2f}" if D_all is not None else "-"
        z_s = f"{z_all:.1f}" if z_all is not None else "-"
        print(f"{label:>44} {w:>3}m {d_s:>6} {z_s:>5} {nB:>5}  {verdict}")
        rows.append({
            "from": A_, "to": B_, "window_min": w, "adjacent": c["adjacent"],
            "archive_isolated_D": c["asymmetry_isolated"],
            "archive_isolated_lag_min": c["median_lag_min_isolated"],
            "official_D_all": round(D_all, 4) if D_all is not None else None,
            "official_z_all": round(z_all, 2) if z_all is not None else None,
            "official_D_isolated": round(D_iso, 4) if D_iso is not None else None,
            "official_n_target": nB, "verdict": verdict,
        })

    repro = sum(r["verdict"] == "reproduces" for r in rows)
    sparse = sum("sparse" in r["verdict"] for r in rows)
    notrepro = sum(r["verdict"] == "not reproduced" for r in rows)
    nodata = sum(r["verdict"] == "no official data" for r in rows)
    summary = (f"{repro}/{len(rows)} headline links reproduce on official data; "
               f"{sparse} inconclusive (sparse), {notrepro} not reproduced, {nodata} no data")
    meta = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": "alerts.in.ua", "period": "month_ago",
        "official_onsets": len(events), "official_oblasts": len(names),
        "official_days": round(days, 1), "date_range_utc": [_date(t0), _date(t1)],
        "min_target_n": MIN_N, "z_gate": Z_OK, "merge_gap_min": MERGE_GAP_MIN,
        "summary": summary,
        "note": f"live official data is raion/hromada-level; air_raid alerts rolled up to "
                f"oblast episodes (merged at {MERGE_GAP_MIN}min). One month is thin for "
                f"sparse western oblasts, so sparse != failure. Predicted (calculated) "
                f"end-times do not affect onset-based lead-lag.",
    }
    with open(os.path.join(A.ART_DIR, "validation_alertsinua.json"), "w", encoding="utf-8") as fh:
        json.dump({"meta": meta, "links": rows}, fh, indent=2, ensure_ascii=False)
    print(f"\n{summary}")
    print("wrote artifacts/validation_alertsinua.json")


if __name__ == "__main__":
    main()
