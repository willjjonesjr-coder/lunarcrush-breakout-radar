"""Independent volume research; does not change production scores or send alerts."""
import argparse
import csv
import json
import math
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

CALIBRATION = "EXPERIMENTAL RESEARCH DEFAULTS; not a validated trading signal"
SNAPSHOT_THRESHOLDS = (2, 3, 4)
DAILY_THRESHOLDS = (2, 5, 10, 20)
MIN_REFERENCE_VOLUME = 5_000_000
MIN_REFERENCE_BASE = 100_000
IDENTITY_TOLERANCE = 0.02
EXCLUDED = {"BTC", "ETH"}

def number(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError, OverflowError):
        return None

def positive(value):
    n = number(value)
    return n if n is not None and n > 0 else None

def nonnegative(value):
    n = number(value)
    return n if n is not None and n >= 0 else None

def stamp(value):
    t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("UTC offset required")
    return t.astimezone(timezone.utc)

def day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None

def cutoff_for(observed):
    return observed.date() - timedelta(days=1)

def eligible(row):
    return (str(row.get("ranking_eligible", "")).lower() == "true"
            and str(row.get("symbol", "")).upper() not in EXCLUDED)

def unique_rows(rows):
    rows = list(rows)
    counts = Counter(str(r.get("id", "")) for r in rows)
    duplicate_ids = sorted(k for k,v in counts.items() if k and v > 1)
    return {str(r["id"]): r for r in rows if r.get("id") and counts[str(r["id"])] == 1}, duplicate_ids

def read_csv(path):
    with Path(path).open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))

def comparable(current, previous):
    if previous is None:
        return False
    hours = (current - previous).total_seconds()/3600
    return cutoff_for(current) - cutoff_for(previous) == timedelta(days=1) and 12 <= hours <= 36

def fresh_close(row, cutoff):
    if not row or day(row.get("latest_price_day")) != cutoff or day(row.get("expected_complete_day")) != cutoff:
        return None
    return positive(row.get("last_price"))

def daily_multiple(row, cutoff):
    if fresh_close(row, cutoff) is None or row.get("volume_spike_status") != "VALID":
        return None
    v, base = nonnegative(row.get("volume_day_value")), positive(row.get("volume_prior_7d_avg"))
    reported = nonnegative(row.get("volume_spike_multiple"))
    if v is None or base is None or reported is None or not math.isclose(v/base, reported, rel_tol=1e-6, abs_tol=1e-8):
        return None
    return v/base

def same_identity(row, previous):
    return all(str(row.get(k,"")).strip().casefold() and
               str(row.get(k,"")).strip().casefold() == str(previous.get(k,"")).strip().casefold()
               for k in ("symbol","name"))

def extract_features(row, previous, observed, previous_observed):
    """Use only observations available at scan time; never derive direction from activity."""
    cutoff = cutoff_for(observed)
    prev_cutoff = cutoff - timedelta(days=1)
    paired = bool(previous and eligible(previous) and comparable(observed, previous_observed)
                  and same_identity(row, previous))
    cur_vol = positive(row.get("volume_24h_snapshot"))
    prev_vol = positive(previous.get("volume_24h_snapshot")) if paired else None
    growth = cur_vol/prev_vol if cur_vol is not None and prev_vol is not None else None
    current = daily_multiple(row, cutoff)
    prior = daily_multiple(previous, prev_cutoff) if paired else None
    px = fresh_close(row, cutoff)
    pp = fresh_close(previous, prev_cutoff) if paired else None
    ret = px/pp-1 if px is not None and pp is not None else None
    weekly = number(row.get("price_change_7d")) if px is not None else None
    quiet = prior is not None and prior <= 1 and current is not None and 1.25 <= current < 2
    return {
        "snapshot_paired": paired, "snapshot_volume_usd": cur_vol,
        "prior_snapshot_volume_usd": prev_vol, "snapshot_growth": growth,
        "snapshot_delta_usd": cur_vol-prev_vol if growth is not None else None,
        "daily_volume_usd": nonnegative(row.get("volume_day_value")) if current is not None else None,
        "daily_baseline_usd": positive(row.get("volume_prior_7d_avg")) if current is not None else None,
        "daily_multiple": current, "previous_daily_multiple": prior,
        "daily_multiple_change": current-prior if current is not None and prior is not None else None,
        "quiet_expansion": quiet,
        "acu_like": bool(quiet and growth is not None and growth >= 3 and ret is not None and ret <= 0
                         and weekly is not None and weekly <= 0),
        "completed_close": px, "archived_close_change": ret, "weekly_change": weekly,
        "snapshot_tier": sum(growth is not None and growth >= t for t in SNAPSHOT_THRESHOLDS),
        "daily_tier": sum(current is not None and current >= t for t in DAILY_THRESHOLDS),
    }

def range_evidence(history, cutoff, expected_close):
    """Seven preceding calendar-day closes; exclude incomplete day and duplicate dates."""
    if expected_close is None:
        return None
    window = [cutoff-timedelta(days=n) for n in range(7,-1,-1)]
    counts = Counter()
    prices = {}
    for row in history:
        d = day(row.get("time"))
        if d in window:
            counts[d] += 1
            prices[d] = positive(row.get("close"))
    if any(counts[d] != 1 or prices.get(d) is None for d in window):
        return None
    current = prices[cutoff]
    if not math.isclose(current, expected_close, rel_tol=1e-6):
        return None
    prior = [prices[d] for d in window[:-1]]
    hi, lo = max(prior), min(prior)
    ret = current/prior[-1]-1
    side = "BULLISH" if current > hi and ret > 0 else "BEARISH" if current < lo and ret < 0 else "UNRESOLVED"
    level = hi if side == "BULLISH" else lo if side == "BEARISH" else None
    return {"range_high":hi, "range_low":lo, "range_side":side, "daily_return":ret,
            "range_width":hi/lo-1, "range_extension":current/level-1 if level else None}

def rank(root, observed, previous_observed, current_rows, prior_rows, exchange_rows=()):
    cutoff = cutoff_for(observed)
    current, duplicates = unique_rows(current_rows)
    previous, previous_duplicates = unique_rows(prior_rows)
    exchange, _ = unique_rows(exchange_rows)
    symbols = Counter(str(r.get("symbol","")).upper() for r in current.values() if eligible(r))
    rows = []
    for cid,row in current.items():
        if not eligible(row):
            continue
        f = extract_features(row,previous.get(cid),observed,previous_observed)
        activity = max(f["snapshot_tier"], f["daily_tier"])
        watch = activity > 0 or f["quiet_expansion"]
        cautions, support, conflict = [], [], []
        if not f["snapshot_paired"] or f["snapshot_growth"] is None:
            cautions.append("missing comparable prior snapshot or identity mismatch")
        if symbols[str(row.get("symbol","")).upper()] > 1:
            cautions.append("shared ticker; identity review required")
        if f["prior_snapshot_volume_usd"] is not None and f["prior_snapshot_volume_usd"] < MIN_REFERENCE_BASE:
            cautions.append("small snapshot denominator")
        if f["snapshot_volume_usd"] is None or f["snapshot_volume_usd"] < MIN_REFERENCE_VOLUME:
            cautions.append("reported liquidity proxy missing or below reference")
        if f["daily_multiple"] is None:
            cautions.append("completed daily volume unavailable")
        if row.get("data_status") != "COMPLETE":
            cautions.append("incomplete historical/social data")
        spam, sentiment = number(row.get("spam_penalty")), number(row.get("sentiment_change"))
        if spam is None or spam > 5:
            cautions.append("spam missing or elevated")
        if sentiment is None or f["completed_close"] is None:
            cautions.append("current sentiment unavailable")
        technical = None
        # Only use stored current-scan history; no additional LunarCrush API calls.
        # Numeric IDs only for file paths.
        if watch and cid.isdecimal() and f["completed_close"] is not None:
            p = Path(root)/"data"/("history_"+cid+".csv")
            if p.is_file():
                technical = range_evidence(read_csv(p),cutoff,f["completed_close"])
        side = technical["range_side"] if technical else "UNRESOLVED"
        direction = side
        verified = exchange.get(cid,{})
        ex_price = positive(verified.get("directional_price"))
        ex_multiple = nonnegative(verified.get("directional_exchange_volume_multiple"))
        exchange_ok = (verified.get("directional_ema_status") == "VERIFIED EXCHANGE RESEARCH"
                       and day(verified.get("directional_cutoff")) == cutoff
                       and ex_price is not None and f["completed_close"] is not None
                       and abs(ex_price/f["completed_close"]-1) <= IDENTITY_TOLERANCE)
        if not exchange_ok:
            cautions.append("verified current exchange price corroboration unavailable")
            ex_multiple = None
        if technical is None:
            cautions.append("seven-day closing range unavailable")
        if side != "UNRESOLVED":
            sign = 1 if side == "BULLISH" else -1
            if f["daily_multiple"] is not None and f["daily_multiple"] >= 2:
                support.append("completed-day reported volume >=2x")
            if sentiment is not None and sign*sentiment > 0:
                support.append("sentiment trend agrees")
            elif sentiment is not None and sign*sentiment < 0:
                conflict.append("sentiment trend opposes")
            if ex_multiple is not None and ex_multiple >= 2:
                support.append("same-cutoff exchange volume >=2x; price corroborated")
            if not support:
                direction = "UNRESOLVED"
                cautions.append("range break lacks distinct corroboration")
            if abs(technical["range_extension"]) > .10:
                cautions.append("extended beyond prior closing range (research flag)")
        stage = ("EXCEPTIONAL_ACTIVITY" if f["snapshot_tier"] >= 3 or f["daily_tier"] >= 3 else
                 "EARLY_VOLUME_WATCH" if f["quiet_expansion"] else
                 "ELEVATED_ACTIVITY" if watch else
                 "UNAVAILABLE" if f["snapshot_growth"] is None and f["daily_multiple"] is None else "NO_WATCH")
        # Priority is ordinal, not a calibrated score. Missing metrics remain None.
        rows.append({"id":cid,"symbol":row.get("symbol"),"name":row.get("name"),
                     "cutoff":cutoff.isoformat(),"observed_at_utc":observed.isoformat(),
                     "market_cap":positive(row.get("market_cap")),
                     "history_selection":row.get("history_selection"),"data_status":row.get("data_status"),
                     "legacy_breakout_score":number(row.get("breakout_score")),
                     **f,**(technical or {}),"activity_tier":activity,"activity_stage":stage,
                     "direction":direction,"exchange_price_corroborated":exchange_ok,
                     "exchange_volume_multiple":ex_multiple,
                     "ema_status":verified.get("directional_ema_status") if exchange_ok else "UNAVAILABLE",
                     "spam_penalty":spam,"sentiment_change":sentiment,
                     "engagement_multiple":nonnegative(row.get("engagement_spike_multiple")) if f["completed_close"] is not None and row.get("engagement_spike_status") == "VALID" else None,
                     "support":"; ".join(support),"conflict":"; ".join(conflict),
                     "cautions":"; ".join(cautions),
                     "review":"PROVISIONAL DIRECTIONAL RESEARCH" if direction != "UNRESOLVED" else "RESEARCH ONLY"})
    rows.sort(key=lambda r:(-r["activity_tier"], -int(r["quiet_expansion"]),
                            -max(r["snapshot_growth"] or 0,r["daily_multiple"] or 0),
                            -(r["snapshot_delta_usd"] or 0),r["id"]))
    for direction in ("BULLISH","BEARISH","UNRESOLVED"):
        selected = [r for r in rows if r["direction"] == direction and r["activity_stage"] not in ("NO_WATCH","UNAVAILABLE")]
        for n,r in enumerate(selected,1):
            r["research_rank"] = n
    meta = {"status":"AVAILABLE","cutoff":cutoff.isoformat(),"observed_at_utc":observed.isoformat(),
            "previous_observed_at_utc":previous_observed.isoformat() if previous_observed else None,
            "comparable_scans":comparable(observed,previous_observed),"calibration":CALIBRATION,
            "eligible_rows":len(rows),"duplicate_ids_excluded":duplicates,"prior_duplicate_ids_excluded":previous_duplicates,
            "paired_volume_rows":sum(r["snapshot_growth"] is not None for r in rows),
            "daily_volume_rows":sum(r["daily_multiple"] is not None for r in rows),
            "stage_counts":dict(Counter(r["activity_stage"] for r in rows)),
            "direction_counts":dict(Counter(r["direction"] for r in rows)),
            "legacy_scores_unchanged":True,"alert_policy":"Research only; no alerts or automatic trade decisions."}
    return rows,meta

def write_reports(root,rows,meta):
    reports=Path(root)/"reports"
    reports.mkdir(exist_ok=True)
    fields=list(dict.fromkeys(k for r in rows for k in r)) or ["id"]
    with (reports/"volume_acceleration_radar.csv").open("w",newline="",encoding="utf-8") as f:
        writer=csv.DictWriter(f,fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    shortlist={d:[r for r in rows if r["direction"]==d and "research_rank" in r][:50]
               for d in ("BULLISH","BEARISH","UNRESOLVED")}
    (reports/"volume_acceleration_radar.json").write_text(json.dumps(shortlist,indent=2,allow_nan=False)+"\n")
    (reports/"volume_acceleration_coverage.json").write_text(json.dumps(meta,indent=2,allow_nan=False)+"\n")

def live(root):
    reports=Path(root)/"reports"
    observed=stamp(json.loads((reports/"radar_coverage.json").read_text())["as_of"])
    archive=reports/"archive"
    previous_day=(observed.date()-timedelta(days=1)).isoformat()
    pc=archive/(previous_day+"_radar_coverage.json")
    pr=archive/(previous_day+"_radar_candidates.csv")
    previous_observed=stamp(json.loads(pc.read_text())["as_of"]) if pc.exists() and pr.exists() else None
    previous_rows=read_csv(pr) if previous_observed else []
    ex=reports/"directional_ema_radar.csv"
    rows,meta=rank(root,observed,previous_observed,read_csv(reports/"radar_candidates.csv"),previous_rows,
                   read_csv(ex) if ex.exists() else [])
    write_reports(root,rows,meta)
    print(json.dumps(meta,indent=2))
    return meta

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,default=Path("."))
    args=parser.parse_args()
    live(args.root)
