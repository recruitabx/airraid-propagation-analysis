# Air-raid alert geographic propagation (Ukraine)

> **🔴 Live demo:** [@airraid_propagation_bot](https://t.me/airraid_propagation_bot) — query the validated propagation links in Telegram.

When an air-raid alert starts in one oblast, where does an alert tend to follow,
and how soon? This project mines ~4.3 years of per-oblast alert history for that
lead-lag structure, controls hard for the obvious confounder, and serves the
result through a live Telegram bot.

It deliberately does **not** forecast. Air-raid alerts are event-driven (strikes,
launch detections, human decisions), not seasonal, so ARIMA/Prophet-style models
would produce confident nonsense. The useful, honest question is a spatial one:
the empirical ordering between oblasts.

![Directional lead excess: all events vs isolated events](artifacts/propagation_heatmap.png)

Left: the raw "center leads west" gradient. Right: what remains after nationwide
waves are removed. The collapse between the two panels is the main result.

## Headline result

Built from **101,266 alert onsets across 24 oblasts, 2022-02-25 to 2026-06-20**:

- 120 oblast pairs show a statistically significant directional lead.
- But only **45 survive a control for nationwide attacks**. About 63% of the
  apparent propagation is just the wave reaching the west last, not local spread.
- The genuine local links are short-range and short-lag, e.g. Khmelnytska leads
  Chernivtsi by ~1.2 min (adjacent), Zhytomyr leads Rivne by ~9.7 min (adjacent).

## Method

The unit of analysis is the alert **onset** (start time). Onsets carry the
early-warning signal and sidestep the dataset's imputed end-times entirely.

1. For each ordered pair (A, B) and window W in {5, 15, 30} min, compute the
   forward lead probability `P(A->B)` = fraction of B onsets preceded by an A
   onset within W. The directional signal is the asymmetry `D = P(A->B) - P(B->A)`.
2. Significance via a **circular-shift null**: rotate the leader's onset series by
   a random offset (preserving its rate and clustering, destroying alignment) and
   recompute D many times. Strength is `z = (D_obs - mean(D_null)) / std(D_null)`.
3. Rank by effect size D. z is only a pass/fail gate (z >= 4). With 100k+ events
   z runs into the hundreds, so it measures confidence, not magnitude; ranking by
   z would let a tiny but rock-solid effect outrank a large one.

### The wave control (the part that matters)

A single nationwide strike lights up many oblasts within minutes. Western oblasts
always alert last, so by base rate alone half the country appears to "lead" them.
That is the wave's geography, not propagation.

So every onset is labelled by how many oblasts are co-active in the preceding 30
min (median 3, but p95 = 14 and p99 = 21, which are the nationwide waves). The
analysis is re-run on **isolated** onsets only (<= 4 oblasts co-active, 70% of all
onsets), each link getting its own null. `survives_isolated` is the verdict.

This cleanly separates three tiers:

| tier | example | reading |
|---|---|---|
| wave artifact (most links) | Cherkasy -> Zakarpattia (z drops to ~0 isolated) | both caught in the same wave, west later |
| western co-triggering | Volyn -> Zakarpattia (~0.4 min) | two corners alert near-simultaneously |
| genuine local propagation | Khmelnytska -> Chernivtsi (~1.2 min, adjacent) | alert actually travels between neighbours |

## Limitations (read these)

- This is empirical lead-lag co-occurrence, **not causation** and not an
  operational warning system.
- "Survives the wave control" is necessary, not sufficient: sub-minute leads are
  co-triggering, not physical travel. Lag magnitude tells you the mechanism.
- Adjacency is an approximate hand-coded cross-check, not ground truth.
- Occupied territory has no siren reporting: Luhansk (3 records, excluded),
  Crimea and Sevastopol (absent). Eastern front oblasts alert on a local clock
  rather than the national-wave corridor, so they are weak "leaders" despite high
  volume.

## Validation against an independent official source

The headline runs on the volunteer archive. To check it is not a single-source
artifact, the same lead-lag + isolated-event logic is re-run on the official
alerts.in.ua API (`analyze.fetch_alertsinua`, Bearer auth, throttled to the
2 req/min history limit, disk-cached). `validate.py` asks one question: do the
genuine local-propagation links reproduce on official data?

On the official last month (2026-05-21 to 06-21, 24 oblasts):

- The live official API is now raion/hromada-level (the Dec-2025 granularity
  shift), so its air-raid alerts are rolled up to oblast-level episodes (merged at
  30 min) to compare like with like: ~11.4k raw alerts become ~3.5k episodes.
- 6 of 16 headline links reproduce, including the adjacent flagship
  Khmelnytska -> Chernivtsi (z = 6.0) and several Kyiv City -> west links.
- 8 are inconclusive (sparse): one month leaves the western oblasts only ~11-13
  episodes, too few to confirm or deny. Sparse is not a failure to reproduce.
- 2 do not reproduce on official data (e.g. Vinnytska -> Rivne), reported as-is.

So an independent official source, with a different collection method and
granularity, corroborates a meaningful part of the archive's directional
structure, and the gaps trace to one thin month of western data rather than a
contradiction. Per-link table in `artifacts/validation_alertsinua.json`.

## Data and provenance

- Primary (history): [Vadimkin/ukrainian-air-raid-sirens-dataset](https://github.com/Vadimkin/ukrainian-air-raid-sirens-dataset),
  `volunteer_data_en.csv`, pinned to commit `dac507f80fe59ef62d67e80be1e6b9558f126b33`.
  Oblast-level, UTC, air-raid sirens by construction. Derived from the same
  official and volunteer feeds as the APIs below.
- Validation layer (official): the [alerts.in.ua](https://devs.alerts.in.ua/)
  history adapter is implemented (`analyze.fetch_alertsinua`, Bearer auth,
  throttled, disk-cached) and exercised by `validate.py`; see Validation above. The
  second source, [api.ukrainealarm.com](https://api.ukrainealarm.com)
  (`regionHistory`), is left stubbed by design: one verified independent source is
  a strong credibility layer, and its Swagger schema was never confirmed, so wiring
  it under deadline would be unverified data-recon. Neither is ever in the bot's
  request path. The API token is read from a gitignored `.env` via `os.environ`,
  never logged or committed.

## Reproduce

```bash
pip install -r requirements.txt
python analyze.py        # downloads the pinned commit, writes artifacts/
```

Runs in ~35 s. Re-fetches the exact pinned commit, so the frozen artifacts in
`artifacts/` are regenerable byte-for-byte (seeded null).

## The bot

Polling Telegram bot that serves only the frozen artifacts (no analysis at
runtime, so it needs only `python-telegram-bot`).

```
/top [n]       strongest local links (survive the wave control)   <- default set
/all [n]       strongest raw links (includes wave co-movement)
/from <oblast> what an alert there tends to precede
/to <oblast>   where an alert there tends to follow from
/pair <a> <b>  one specific pair, with the wave-control verdict
/map           the heatmap above
/about         data and caveats
```

Deploy on VPS + systemd:

```bash
sudo cp deploy/airraid-bot.service /etc/systemd/system/
echo 'AIRRAID_BOT_TOKEN=123:abc' | sudo tee /etc/airraid-bot.env
sudo systemctl daemon-reload && sudo systemctl enable --now airraid-bot
```

## Layout

```
analyze.py                 offline pipeline: ingest, lead-lag sweep, null, wave control, figure
validate.py                official-source check: reproduce the archive links on alerts.in.ua
bot.py                     polling bot, serves frozen artifacts only
artifacts/                 frozen, committed outputs (the bot reads these)
  propagation.json         ranked links, all-events + isolated stats + survives_isolated
  oblast_index.json        per-oblast onset and isolated-onset counts
  propagation_heatmap.png  all-events vs isolated, oblasts ordered east to west
  validation_alertsinua.json  reproduce-or-not per headline link, official last month
deploy/airraid-bot.service systemd unit
requirements.txt           numpy/matplotlib are offline-only; bot needs only python-telegram-bot
```
