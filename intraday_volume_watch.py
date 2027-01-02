"""Experimental hourly exchange volume watch and causal early-warning study."""
import argparse
import csv
import json
import math
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

HOUR = 3_600_000
DAY = 24 * HOUR
LOOKBACK = 7
WARMUP = 8 * 24
MIN_DAY_BASE = 100_000
MIN_HOUR = 25_000
MIN_3H = 50_000
EARLY_HOUR = 2.5
EARLY_3H = 1.5
SPIKE_24H = 2.0
COOLDOWN = 6
HORIZON = 6


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat()


def validate_hourly(raw, end_ms):
    bars = []
    for r in raw:
        if len(r) < 6 or not all(isinstance(x, (int, float)) and math.isfinite(x) for x in r[:6]):
            raise ValueError("invalid OHLCV")
        t, o, h, l, c, v = r[:6]
        if t + HOUR > end_ms:
            continue
        if t % HOUR or min(o, h, l, c) <= 0 or h < max(o, l, c) or l > min(o, c) or v < 0:
            raise ValueError("invalid hourly candle")
        bars.append((int(t), o, h, l, c, v))
    bars.sort()
    if len(bars) < WARMUP + HORIZON + 2 or any(b[0] - a[0] != HOUR for a, b in zip(bars, bars[1:])):
        raise ValueError("short, duplicate or gapped hourly archive")
    if bars[-1][0] + HOUR != end_ms:
        raise ValueError("latest completed hourly candle missing")
    return bars


def corroborate_daily(bars, daily):
    grouped = {}
    for r in bars:
        d = datetime.fromtimestamp(r[0]/1000, timezone.utc).date()
        grouped.setdefault(d, []).append(r)
    closes = {t.date(): float(v) for t, v in daily.close.items()}
    checks = [abs(rs[-1][4]/closes[d]-1) <= .02 for d, rs in grouped.items()
              if d in closes and len(rs) == 24 and rs[0][0] % DAY == 0]
    if len(checks) < 3 or sum(checks)/len(checks) < .95:
        raise ValueError("hourly/daily close corroboration failed")
    return {"aligned_days": len(checks), "within_2pct": sum(checks)}


def features(bars):
    """Same-UTC-hour comparisons; use only candles ending at or before each signal."""
    volumes = [r[4]*r[5] for r in bars]  # USD turnover proxy, not exact trade notional.
    prefix = [0.0]
    for v in volumes:
        prefix.append(prefix[-1]+v)
    def total(i, n):
        return prefix[i+1]-prefix[i+1-n]
    rows = []
    for i in range(WARMUP-1, len(bars)):
        cur1 = total(i, 1)
        cur3 = total(i, 3)
        cur24 = total(i, 24)
        base1 = median(total(i-24*d, 1) for d in range(1, 8))
        base3 = median(total(i-24*d, 3) for d in range(1, 8))
        base24 = total(i-24, 168)/7
        prior3 = total(i-3, 3)
        valid = min(base1, base3, base24, prior3) > 0
        ratios = (cur1/base1, cur3/base3, cur24/base24, cur3/prior3) if valid else (None,)*4
        p = bars[i][4]
        hi = max(r[2] for r in bars[i-6:i])
        lo = min(r[3] for r in bars[i-6:i])
        r1, r3 = p/bars[i-1][4]-1, p/bars[i-3][4]-1
        side = ("BULLISH_PRICE_BREAK" if p > hi and r3 > 0 else
                "BEARISH_PRICE_BREAK" if p < lo and r3 < 0 else "UNRESOLVED")
        row = {"index": i, "signal_close_utc": iso(bars[i][0]+HOUR),
               "turnover_1h_usd_proxy": cur1, "turnover_3h_usd_proxy": cur3,
               "turnover_24h_usd_proxy": cur24, "baseline_1h_median_usd_proxy": base1,
               "baseline_3h_median_usd_proxy": base3, "baseline_24h_mean_usd_proxy": base24,
               "hour_multiple": ratios[0], "three_hour_multiple": ratios[1],
               "rolling_24h_multiple": ratios[2], "three_hour_growth": ratios[3],
               "close": p, "return_1h": r1, "return_3h": r3,
               "prior_6h_high": hi, "prior_6h_low": lo, "price_direction": side}
        row["liquidity_screen"] = base24 >= MIN_DAY_BASE and cur1 >= MIN_HOUR and cur3 >= MIN_3H
        row["valid_volume"] = valid
        prev = rows[-1] if rows else {}
        row["previous_24h_multiple"] = prev.get("rolling_24h_multiple")
        row["early_watch"] = bool(valid and row["liquidity_screen"] and ratios[2] < SPIKE_24H
                                  and ratios[0] >= EARLY_HOUR and ratios[1] >= EARLY_3H
                                  and ratios[3] > 1)
        row["new_spike"] = bool(valid and row["liquidity_screen"] and ratios[2] >= SPIKE_24H
                                and prev.get("rolling_24h_multiple") is not None
                                and prev["rolling_24h_multiple"] < SPIKE_24H)
        row["activity"] = "EARLY_ACCELERATION" if row["early_watch"] else "NEW_24H_SPIKE" if row["new_spike"] else "NO_WATCH"
        rows.append(row)
    return rows


def study(bars, rows):
    """A target is the first rolling 24h >=2x crossing in the next six completed hours."""
    by_index = {r["index"]: r for r in rows}
    evaluated = []
    onsets = []
    for r in rows:
        i = r["index"]
        multiple = r["rolling_24h_multiple"]
        previous = r["previous_24h_multiple"]
        if (multiple is not None and previous is not None and previous < SPIKE_24H <= multiple
                and r["baseline_24h_mean_usd_proxy"] >= MIN_DAY_BASE):
            onsets.append(i)
        if (not r["valid_volume"] or multiple >= SPIKE_24H or
                r["baseline_24h_mean_usd_proxy"] < MIN_DAY_BASE or i+HORIZON >= len(bars)):
            continue
        future = [by_index.get(j) for j in range(i+1, i+HORIZON+1)]
        if any(x is None or not x["valid_volume"] for x in future):
            continue
        hits = [x["index"] for x in future if x["rolling_24h_multiple"] >= SPIKE_24H]
        evaluated.append({"index": i, "hit": bool(hits),
                          "lead_hours": hits[0]-i if hits else None,
                          "early": r["early_watch"], "eligible_liquidity": r["liquidity_screen"],
                          "price_direction": r["price_direction"],
                          # Prospective descriptive return after the next hourly close.
                          "post_6h_return": bars[i+7][4]/bars[i+1][4]-1 if i+7 < len(bars) else None})
    def summarize(group):
        hits = [r for r in group if r["hit"]]
        returns = [r["post_6h_return"] for r in group if r["post_6h_return"] is not None]
        return {"observations": len(group), "hits": len(hits),
                "hit_rate": len(hits)/len(group) if group else None,
                "median_lead_hours": median(r["lead_hours"] for r in hits) if hits else None,
                "median_post_6h_return": median(returns) if returns else None,
                "abs_5pct_post_6h": sum(abs(r)>=.05 for r in returns),
                "post_6h_evaluable": len(returns)}
    eligible = [r for r in evaluated if r["eligible_liquidity"]]
    early = []
    for r in eligible:
        if r["early"] and (not early or r["index"]-early[-1]["index"] >= COOLDOWN):
            early.append(r)
    # Restrict onset recall to crossings with a full six-hour eligible observation window.
    ids = {r["index"] for r in evaluated}
    target = [i for i in onsets if all(j in ids for j in range(i-HORIZON, i))]
    detected = sum(any(i-HORIZON <= e["index"] < i for e in early) for i in target)
    return {"all_pre_spike_hours": summarize(evaluated), "matched_liquidity_hours": summarize(eligible),
            "early_watches_after_6h_cooldown": summarize(early),
            "eligible_onsets": len(target), "onsets_with_early_watch": detected,
            "onset_recall": detected/len(target) if target else None,
            "early_by_price_direction": {d:summarize([r for r in early if r["price_direction"] == d])
                                         for d in ("BULLISH_PRICE_BREAK","BEARISH_PRICE_BREAK","UNRESOLVED")}}


def read_unique(path, id_field="id"):
    with path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    counts = Counter(str(r.get(id_field, "")) for r in rows)
    return {str(r[id_field]):r for r in rows if r.get(id_field) and counts[str(r[id_field])] == 1}


def scan(root, end_ms, max_assets=47):
    import ccxt
    from datetime import date
    from directional_ema import verified_histories
    root = Path(root)
    reports = root/"reports"
    daily_cutoff = date.fromisoformat(json.loads((reports/"ema_refresh_latest.json").read_text())["required_completed_day"])
    current_day = datetime.fromtimestamp(end_ms/1000, timezone.utc).date()
    age = (current_day-daily_cutoff).days
    if not 1 <= age <= 2:
        raise ValueError("daily verification cutoff stale or in future")
    radar_stamp = datetime.fromisoformat(json.loads((reports/"radar_coverage.json").read_text())["as_of"].replace("Z", "+00:00"))
    if radar_stamp.tzinfo is None or not timedelta(0) <= datetime.now(timezone.utc)-radar_stamp <= timedelta(hours=48):
        raise ValueError("stale or invalid underlying radar identity/eligibility snapshot")
    histories, blockers = verified_histories(root, daily_cutoff)
    mapping = json.loads((root/"config/symbol_map.json").read_text())
    candidates = read_unique(reports/"radar_candidates.csv")
    ema = read_unique(reports/"directional_ema_radar.csv") if (reports/"directional_ema_radar.csv").exists() else {}
    clients, results, studies, coverage = {}, [], {}, {}
    ids = [cid for cid in sorted(histories) if cid not in ("1","2") and cid in candidates
           and str(candidates[cid].get("ranking_eligible", "")).lower() == "true"
           and candidates[cid].get("symbol") and candidates[cid].get("name")]
    for cid in ids[:max_assets]:
        m = mapping[cid]
        try:
            exchange = m["exchange"]
            if exchange not in clients:
                clients[exchange] = getattr(ccxt, exchange)({"enableRateLimit":True,"timeout":20000})
                clients[exchange].load_markets()
            client = clients[exchange]
            pair = m["pair"]
            if pair not in client.markets or not client.has.get("fetchOHLCV") or "1h" not in (client.timeframes or {}):
                raise ValueError("verified exchange hourly pair unavailable")
            if client.markets[pair].get("quote") != "USD":
                raise ValueError("USD quote required for comparable turnover proxy")
            bars = validate_hourly(client.fetch_ohlcv(pair, timeframe="1h", limit=720), end_ms)
            checks = corroborate_daily(bars, histories[cid])
            rows = features(bars)
            current = rows[-1].copy()
            current.pop("index")
            candidate = candidates[cid]
            daily = ema.get(cid, {})
            ema_valid = daily.get("directional_ema_status") == "VERIFIED EXCHANGE RESEARCH" and daily.get("directional_cutoff") == daily_cutoff.isoformat()
            early_ema = bool(ema_valid and daily.get("directional_stage") in ("FRESH_CROSS", "APPROACHING_CONVERGENCE"))
            results.append({"id":cid, "symbol":candidate.get("symbol"), "name":candidate.get("name"),
                            "exchange":exchange, "pair":pair, **current,
                            "daily_ema_cutoff":daily_cutoff.isoformat() if ema_valid else None,
                            "daily_ema_stage":daily.get("directional_stage") if ema_valid else "UNAVAILABLE",
                            "daily_ema_side":daily.get("directional_side") if ema_valid else "UNKNOWN",
                            "early_ema_priority":early_ema,
                            "spam_penalty":candidate.get("spam_penalty"),
                            "radar_data_status":candidate.get("data_status")})
            studies[cid] = study(bars, rows)
            coverage[cid] = {"exchange":exchange,"pair":pair,"bars":len(bars), "first":iso(bars[0][0]), **checks}
        except Exception as exc:
            blockers[cid] = str(exc)[:400]
    results.sort(key=lambda r:(r["activity"] == "NO_WATCH", not r["early_ema_priority"],
                               -(r["hour_multiple"] or 0), r["id"]))
    return {"status":"AVAILABLE" if results else "NO_VALIDATED_HOUR_DATA",
            "signal_close_utc":iso(end_ms), "daily_verification_cutoff":daily_cutoff.isoformat(),
            "generated_at_utc":datetime.now(timezone.utc).isoformat(),
            "radar_identity_as_of":radar_stamp.isoformat(),
            "mapped_assets":len(mapping), "eligible_mapped_alts":len(ids), "attempted":min(len(ids), max_assets),
            "validated_assets":len(results), "coverage":coverage,"blockers":blockers,
            "candidates":[r for r in results if r["activity"] != "NO_WATCH"],
            "all_assets":results,
            "thresholds":{"hour_multiple":EARLY_HOUR,"three_hour_multiple":EARLY_3H,
                          "rolling_spike":SPIKE_24H,"min_daily_baseline_usd_proxy":MIN_DAY_BASE,
                          "min_hour_usd_proxy":MIN_HOUR,"min_3h_usd_proxy":MIN_3H},
            "policy":"Experimental activity only, not a trade signal; direction from price range only.",
            "studies":studies}


def aggregate(report):
    studies = list(report.get("studies", {}).values())
    out = {}
    for name in ("all_pre_spike_hours", "matched_liquidity_hours", "early_watches_after_6h_cooldown"):
        n = sum(s[name]["observations"] for s in studies)
        hits = sum(s[name]["hits"] for s in studies)
        out[name] = {"observations":n,"hits":hits,"hit_rate":hits/n if n else None}
    n = sum(s["eligible_onsets"] for s in studies)
    detected = sum(s["onsets_with_early_watch"] for s in studies)
    out.update(eligible_onsets=n, onsets_with_early_watch=detected, onset_recall=detected/n if n else None)
    return {"status":report.get("status"),"signal_close_utc":report.get("signal_close_utc"),
            "validated_assets":report.get("validated_assets",0),
            "summary":out,"by_asset":report.pop("studies",{}),
            "limitations":["Exploratory thresholds, no fitted holdout or trading performance.",
                           "Same exchange approximate USD turnover; current verified mappings only.",
                           "Public hourly retention limits sample; overlapping hours are dependent.",
                           "Comparisons use completed bars only; no exact spike-onset inference."]}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, default=Path("."))
    p.add_argument("--max-assets", type=int, default=47)
    p.add_argument("--output-dir", type=Path, default=Path("intraday_output"))
    args = p.parse_args()
    if not 1 <= args.max_assets <= 47:
        p.error("max-assets must be 1–47")
    end_ms = int(datetime.now(timezone.utc).timestamp()*1000)//HOUR*HOUR
    args.output_dir.mkdir(parents=True, exist_ok=True)
    try:
        report = scan(args.root, end_ms, args.max_assets)
        backtest = aggregate(report)
        report["backtest_summary"] = backtest["summary"]
    except Exception as exc:
        report = {"status":"FAILED","signal_close_utc":iso(end_ms),
                  "generated_at_utc":datetime.now(timezone.utc).isoformat(),"error":str(exc)[:500],
                  "candidates":[]}
        backtest = {"status":"FAILED"}
    (args.output_dir/"intraday_watch_latest.json").write_text(json.dumps(report, indent=2, allow_nan=False)+"\n")
    (args.output_dir/"intraday_backtest_latest.json").write_text(json.dumps(backtest, indent=2, allow_nan=False)+"\n")
    print(report["status"], report.get("validated_assets",0), "validated assets;", len(report["candidates"]), "watches")


if __name__ == "__main__":
    main()
