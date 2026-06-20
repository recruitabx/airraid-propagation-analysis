"""Telegram bot that serves the frozen air-raid propagation artifacts.

It does NO analysis. It loads artifacts/propagation.json + oblast_index.json once
at startup and answers queries against them. All the statistics were computed
offline by analyze.py and committed. Polling, designed for VPS + systemd.

Commands:
  /top [n]      strongest LOCAL propagation links (survive the nationwide-wave
                control), ranked by isolated-event effect size  [default set]
  /all [n]      strongest raw links incl. nationwide-wave co-movement
  /from <ob>    where alerts in <ob> tend to precede alerts (ob as leader)
  /to <ob>      where alerts reaching <ob> tend to come from (ob as target)
  /pair <a> <b> directional lead-lag between two oblasts
  /map          the propagation heatmap (all events vs isolated)
  /about        data provenance and the honest caveats
"""

from __future__ import annotations

import json
import logging
import os

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

HERE = os.path.dirname(os.path.abspath(__file__))
ART = os.path.join(HERE, "artifacts")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("airraid-bot")

with open(os.path.join(ART, "propagation.json"), encoding="utf-8") as fh:
    DATA = json.load(fh)
with open(os.path.join(ART, "oblast_index.json"), encoding="utf-8") as fh:
    INDEX = json.load(fh)

META = DATA["meta"]
LINKS = DATA["links"]
NAMES = list(INDEX["onsets"].keys())

# Below this isolated lead, a "link" is near-simultaneous co-activation, not
# travel. /top foregrounds genuine-travel links; co-triggers stay accessible below.
MIN_TRAVEL_LAG_MIN = 1.0

# Common spellings -> canonical oblast name in the data.
ALIASES = {
    "kharkiv": "Kharkivska oblast", "kyiv city": "Kyiv City", "kyiv (city)": "Kyiv City",
    "kyiv": "Kyivska oblast", "kyivska": "Kyivska oblast", "kyiv oblast": "Kyivska oblast",
    "dnipro": "Dnipropetrovska oblast", "dnipropetrovsk": "Dnipropetrovska oblast",
    "zaporizhzhia": "Zaporizka oblast", "zaporizhia": "Zaporizka oblast",
    "odesa": "Odeska oblast", "odessa": "Odeska oblast",
    "mykolaiv": "Mykolaivska oblast", "nikolaev": "Mykolaivska oblast",
    "chernihiv": "Chernihivska oblast", "chernivtsi": "Chernivetska oblast",
    "lviv": "Lvivska oblast", "ivano-frankivsk": "Ivano-Frankivska oblast",
    "frankivsk": "Ivano-Frankivska oblast", "khmelnytskyi": "Khmelnytska oblast",
    "khmelnytsky": "Khmelnytska oblast", "vinnytsia": "Vinnytska oblast",
    "zhytomyr": "Zhytomyrska oblast", "rivne": "Rivnenska oblast",
    "ternopil": "Ternopilska oblast", "volyn": "Volynska oblast", "lutsk": "Volynska oblast",
    "zakarpattia": "Zakarpatska oblast", "transcarpathia": "Zakarpatska oblast",
    "uzhhorod": "Zakarpatska oblast", "kherson": "Khersonska oblast",
    "donetsk": "Donetska oblast", "luhansk": "Luhanska oblast", "sumy": "Sumska oblast",
    "poltava": "Poltavska oblast", "cherkasy": "Cherkaska oblast",
    "kropyvnytskyi": "Kirovohradska oblast", "kirovohrad": "Kirovohradska oblast",
}


def short(name: str) -> str:
    return name.replace(" oblast", "")


def resolve(q: str):
    """Return canonical oblast, a list of candidates, or None."""
    q = " ".join(q.lower().split())
    if q in ALIASES:
        return ALIASES[q]
    norm = lambda s: s.lower().replace(" oblast", "")
    exact = [n for n in NAMES if norm(n) == q]
    if exact:
        return exact[0]
    hits = [n for n in NAMES if norm(n).startswith(q)] or [n for n in NAMES if q in norm(n)]
    if len(hits) == 1:
        return hits[0]
    return hits or None


def is_travel(c) -> bool:
    lag = c["median_lag_min_isolated"]
    return lag is not None and lag >= MIN_TRAVEL_LAG_MIN


def resolve_two(args):
    """Resolve two oblasts from free-form args. Supports a '|' separator and
    multi-word names (e.g. 'Kyiv City Lviv') by trying every split point."""
    joined = " ".join(args)
    if "|" in joined:
        parts = [p.strip() for p in joined.split("|")]
        if len(parts) == 2:
            a, b = resolve(parts[0]), resolve(parts[1])
            if isinstance(a, str) and isinstance(b, str):
                return a, b
        return None
    for k in range(1, len(args)):
        a, b = resolve(" ".join(args[:k])), resolve(" ".join(args[k:]))
        if isinstance(a, str) and isinstance(b, str):
            return a, b
    return None


def best_per_pair(links, key):
    """One entry per directed (from,to), keeping the best `key`, sorted desc."""
    best = {}
    for c in links:
        k = (c["from"], c["to"])
        if k not in best or c[key] > best[k][key]:
            best[k] = c
    return sorted(best.values(), key=lambda c: c[key], reverse=True)


def fmt_local(c) -> str:
    lag = c["median_lag_min_isolated"]
    lag_s = f"~{lag} min lead" if lag is not None else "near-simultaneous"
    adj = " (neighbours)" if c["adjacent"] else ""
    return (f"• {short(c['from'])} -> {short(c['to'])}: {lag_s}, before "
            f"{round(100*c['p_forward_isolated'])}% of {short(c['to'])}'s quiet-time alerts{adj}")


def fmt_all(c) -> str:
    lag = c["median_lag_min"]
    lag_s = f"~{lag} min" if lag is not None else "<1 min"
    tag = " [survives wave control]" if c["survives_isolated"] else ""
    return (f"• {short(c['from'])} -> {short(c['to'])}: lead {lag_s}, "
            f"before {round(100*c['p_forward'])}% of {short(c['to'])}'s alerts{tag}")


def parse_n(args, default=10) -> int:
    for a in args:
        if a.isdigit():
            return max(1, min(25, int(a)))
    return default


async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Air-raid propagation explorer.\n\n"
        "It answers: when an air-raid alert starts in one oblast, where does an "
        "alert tend to follow, and how soon? Built from "
        f"{META['n_events']:,} alert onsets across {len(INDEX['analysed'])} oblasts "
        f"({META['date_range_utc'][0][:10]} to {META['date_range_utc'][1][:10]}).\n\n"
        "/top - strongest local links (nationwide waves removed)\n"
        "/all - strongest raw links (includes wave co-movement)\n"
        "/from <oblast> - what an alert there tends to precede\n"
        "/to <oblast> - where an alert there tends to follow from\n"
        "/pair <a> <b> - one specific pair\n"
        "/map - the heatmap\n"
        "/about - data and caveats")


async def cmd_top(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    n = parse_n(ctx.args)
    surv = best_per_pair([c for c in LINKS if c["survives_isolated"]], "asymmetry_isolated")
    if not surv:
        await update.message.reply_text("No links survive the wave control.")
        return
    travel = [c for c in surv if is_travel(c)]
    cotrig = [c for c in surv if not is_travel(c)]
    body = "\n".join(fmt_local(c) for c in travel[:n]) or "(none above the ~1 min travel floor)"
    msg = ("Strongest local propagation (survives the wave control, lead >= ~1 min):\n\n"
           + body)
    if cotrig:
        msg += ("\n\nNear-simultaneous co-activation (sub-1 min, not travel):\n"
                + "\n".join(fmt_local(c) for c in cotrig[:5]))
    msg += ("\n\nThese hold even outside mass attacks, so they are not just the wave "
            "geography. /about for method.")
    await update.message.reply_text(msg)


async def cmd_all(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    n = parse_n(ctx.args)
    top = best_per_pair(LINKS, "asymmetry")[:n]
    body = "\n".join(fmt_all(c) for c in top)
    await update.message.reply_text(
        f"Strongest raw links (all events, includes nationwide-wave co-movement):\n\n{body}\n\n"
        "Most of these are the wave reaching the west last, not local propagation. "
        "Use /top for the links that survive the wave control.")


async def _directional(update, ctx, field: str, label: str):
    if not ctx.args:
        await update.message.reply_text(f"Usage: /{label} <oblast>   e.g. /{label} Kharkiv")
        return
    r = resolve(" ".join(ctx.args))
    if r is None:
        await update.message.reply_text("Oblast not recognised. Try e.g. Kharkiv, Kyiv, Lviv, Dnipro.")
        return
    if isinstance(r, list):
        await update.message.reply_text("Did you mean: " + ", ".join(short(x) for x in r) + "?")
        return
    surv = best_per_pair([c for c in LINKS if c["survives_isolated"] and c[field] == r],
                         "asymmetry_isolated")
    surv.sort(key=lambda c: (is_travel(c), c["asymmetry_isolated"]), reverse=True)  # travel first
    if not surv:
        await update.message.reply_text(
            f"No local links survive the wave control for {short(r)}. "
            f"It may only co-move during nationwide waves (see /all).")
        return
    body = "\n".join(fmt_local(c) for c in surv[:12])
    head = (f"After an alert in {short(r)}, an alert tends to follow in:"
            if field == "from" else
            f"An alert in {short(r)} tends to be preceded by one in:")
    await update.message.reply_text(f"{head}\n\n{body}")


async def cmd_from(update, ctx):
    await _directional(update, ctx, "from", "from")


async def cmd_to(update, ctx):
    await _directional(update, ctx, "to", "to")


async def cmd_pair(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if len(ctx.args) < 2:
        await update.message.reply_text("Usage: /pair <a> <b>   e.g. /pair Khmelnytskyi Chernivtsi")
        return
    pair = resolve_two(ctx.args)
    if pair is None:
        await update.message.reply_text(
            "Could not resolve both oblasts. Try /pair Kharkiv Poltava, "
            "or use a pipe for multi-word names: /pair Kyiv City | Lviv.")
        return
    a, b = pair
    found = [c for c in LINKS if {c["from"], c["to"]} == {a, b}]
    if not found:
        await update.message.reply_text(
            f"No significant directional signal between {short(a)} and {short(b)}.")
        return
    c = max(found, key=lambda x: x["asymmetry"])
    lines = [f"{short(c['from'])} -> {short(c['to'])}  (window {c['window_min']} min)",
             f"  all events:  leads {round(100*c['p_forward'])}% of "
             f"{short(c['to'])}'s alerts, median lag "
             f"{c['median_lag_min'] if c['median_lag_min'] is not None else '<1'} min",
             f"  isolated:    {'SURVIVES' if c['survives_isolated'] else 'collapses'} the wave "
             f"control (isolated effect {c['asymmetry_isolated']:+.2f})"]
    if c["survives_isolated"]:
        lines.append("  -> genuine local propagation, not just the nationwide wave.")
    else:
        lines.append("  -> the apparent link is mostly nationwide-wave co-movement.")
    await update.message.reply_text("\n".join(lines))


async def cmd_map(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    path = os.path.join(ART, "propagation_heatmap.png")
    with open(path, "rb") as fh:
        await update.message.reply_photo(
            fh, caption="Directional lead excess. Left: all events (the nationwide-wave "
                        "gradient). Right: isolated events only (what survives once waves "
                        "are removed). Oblasts ordered east to west.")


async def cmd_about(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"Source: {META['source']} (commit {META['commit'][:10]}), air-raid sirens, "
        f"{META['n_events']:,} onsets, {META['date_range_utc'][0][:10]} to "
        f"{META['date_range_utc'][1][:10]}, UTC.\n\n"
        "Method: for each oblast pair the directional lead excess D = P(A leads B) - "
        "P(B leads A) on alert onsets, tested against a circular-shift null. Ranked by "
        "effect size; significance is only a gate.\n\n"
        "Wave control: a single nationwide attack lights up many oblasts at once, which "
        "fakes propagation toward the west. Links are re-tested on isolated onsets (few "
        "oblasts co-active); only those that survive are shown by /top.\n\n"
        "This is empirical lead-lag co-occurrence, not a causal claim, and not an "
        "operational warning system. Occupied areas (Luhansk, Crimea) are absent.")


def main() -> None:
    token = os.environ.get("AIRRAID_BOT_TOKEN")
    if not token:
        raise SystemExit("set AIRRAID_BOT_TOKEN")
    app = Application.builder().token(token).build()
    app.add_handler(CommandHandler(["start", "help"], cmd_start))
    app.add_handler(CommandHandler("top", cmd_top))
    app.add_handler(CommandHandler("all", cmd_all))
    app.add_handler(CommandHandler("from", cmd_from))
    app.add_handler(CommandHandler("to", cmd_to))
    app.add_handler(CommandHandler("pair", cmd_pair))
    app.add_handler(CommandHandler("map", cmd_map))
    app.add_handler(CommandHandler("about", cmd_about))
    log.info("serving %d links over %d oblasts", len(LINKS), len(INDEX["analysed"]))
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
