"""Artifact-only expansion audit. Never mutates verified maps or live alerts."""
import argparse
import csv
import json
import math
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from intraday_volume_watch import DAY, HOUR, features, iso, validate_hourly

VENUES = ("coinbase", "kraken", "binance", "okx", "bybit", "bitget", "gate", "mexc", "kucoin")
QUOTES = ("USD", "USDT", "USDC")
PINNED = {"164180"}  # Acurast: requested exemplar; still must pass all checks


def read_csv(path):
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def number(value):
    try:
        v = float(value)
        return v if math.isfinite(v) else 0
    except (ValueError, TypeError):
        return 0


def key(row):
    return str(row.get("symbol", "")).strip().upper(), " ".join(str(row.get("name", "")).casefold().split())


def select_targets(candidates, universe, mapped, conflicts, limit):
    # Never join ID by ticker. A unique ticker across the full LC snapshot is
    # only a discovery gate, not proof of canonical exchange identity.
    counts = Counter(str(r.get("id")) for r in universe)
    symbols = Counter(key(r)[0] for r in universe)
    uc = {str(r.get("id")): r for r in universe}
    cc = Counter(str(r.get("id")) for r in candidates)
    result, rejected = [], {}
    for row in candidates:
        cid = str(row.get("id", ""))
        sym, name = key(row)
        if cid in mapped or cid in ("1", "2") or str(row.get("ranking_eligible")).lower() != "true":
            continue
        if row.get("history_selection") != "ANALYZED" and cid not in PINNED:
            continue
        if (not re.fullmatch(r"[0-9]+", cid) or not sym or not name or counts[cid] != 1
                or cc[cid] != 1 or key(uc[cid]) != (sym, name) or symbols[sym] != 1):
            rejected[cid] = "AMBIGUOUS_LUNARCRUSH_ID_OR_SYMBOL"
        elif cid in conflicts:
            rejected[cid] = "KNOWN_IDENTITY_OR_PRICE_CONFLICT"
        else:
            result.append(row)
    result.sort(key=lambda r: (str(r["id"]) not in PINNED,
                               -number(r.get("volume_spike_multiple")) if r.get("volume_spike_status") == "VALID" else 0,
                               -number(r.get("breakout_score")), str(r["id"])))
    return result[:limit], rejected, len(result)


def reference_prices(path, cid, cutoff):
    refs = {}
    for r in read_csv(path):
        if str(r.get("coin_id", "")) != cid:
            raise ValueError("reference ID mismatch")
        try:
            stamp = datetime.fromisoformat(r["time"].replace("Z", "+00:00"))
        except (ValueError, KeyError):
            raise ValueError("invalid reference timestamp")
        if stamp.tzinfo is None or stamp.utcoffset() != timedelta(0) or any(
                (stamp.hour, stamp.minute, stamp.second, stamp.microsecond)):
            raise ValueError("reference not UTC daily candle")
        d = stamp.date()
        if not cutoff - timedelta(days=4) <= d <= cutoff:
            continue
        v = number(r.get("close"))
        if v <= 0:
            continue
        if d in refs:
            raise ValueError("duplicate reference day")
        refs[d] = v
    suffix = {}
    for i in range(5):
        d = cutoff - timedelta(days=i)
        if d not in refs:
            break
        suffix[d] = refs[d]
    if len(suffix) < 3:
        raise ValueError("fewer than 3 consecutive reference closes through cutoff")
    if max(suffix.values()) / min(suffix.values()) - 1 < .0002:
        raise ValueError("reference series nearly flat; identity evidence weak")
    return suffix


def compare(bars, refs):
    groups = {}
    for b in bars:
        date = datetime.fromtimestamp(b[0] / 1000, timezone.utc).date()
        groups.setdefault(date, []).append(b)
    checks = []
    for date, ref in sorted(refs.items()):
        rs = groups.get(date, [])
        if len(rs) != 24 or rs[0][0] % DAY:
            continue
        pct = 100 * abs(rs[-1][4] / ref - 1)
        checks.append({"day": date.isoformat(), "reference": ref, "exchange_close": rs[-1][4],
                       "difference_pct": pct})
    if len(checks) != len(refs):
        return "INSUFFICIENT_ALIGNED_DATA", checks
    return ("PRICE_CORROBORATED" if all(x["difference_pct"] <= 2 for x in checks)
            else "PRICE_MISMATCH"), checks


def market_pair(client, sym):
    if not client.has.get("fetchOHLCV") or "1h" not in (client.timeframes or {}):
        return None
    for quote in QUOTES:
        pair = sym + "/" + quote
        m = client.markets.get(pair, {})
        if (m.get("active") is True and m.get("spot") is True
                and m.get("base") == sym and m.get("quote") == quote):
            return pair
    return None


def audit(root, end_ms, limit=75, factory=None):
    root = Path(root)
    report = root / "reports"
    cutoff = datetime.fromisoformat(json.loads((report / "ema_refresh_latest.json").read_text())
                                    ["required_completed_day"]).date()
    now = datetime.now(timezone.utc)
    if not 1 <= (datetime.fromtimestamp(end_ms/1000, timezone.utc).date() - cutoff).days <= 2:
        raise ValueError("daily reference cutoff stale or future")
    stamp = datetime.fromisoformat(json.loads((report / "radar_coverage.json").read_text())["as_of"].replace("Z", "+00:00"))
    if stamp.tzinfo is None or not timedelta(0) <= now - stamp <= timedelta(hours=48):
        raise ValueError("stale radar snapshot")
    mapped = json.loads((root / "config/symbol_map.json").read_text())
    conflicts = json.loads((root / "config/price_corroboration_conflicts.json").read_text())
    registry = json.loads((root / "config/asset_identity_registry.json").read_text())
    # A registration needs explicit canonical/exchange reconciliation rather than
    # silently treating a price-only match as an approval.
    conflicts.update({cid: "registered identity requires explicit reconciliation" for cid in registry})
    targets, rejected, eligible = select_targets(read_csv(report / "radar_candidates.csv"),
                                               read_csv(root / "data/universe_latest.csv"),
                                               mapped, conflicts, limit)
    if factory is None:
        import ccxt
        factory = lambda venue: getattr(ccxt, venue)({"enableRateLimit": True, "timeout": 12000})
    clients, unavailable, assets = {}, {}, []
    for row in targets:
        cid, sym = str(row["id"]), key(row)[0]
        item = {"id": cid, "symbol": sym, "name": row["name"], "status": "REVIEW_REQUIRED",
                "identity_status": "UNVERIFIED", "alert_eligible": False,
                "daily_ema_stage": "UNAVAILABLE", "daily_ema_side": "UNKNOWN",
                "spam_penalty": row.get("spam_penalty"), "radar_data_status": row.get("data_status"),
                "attempts": [], "activity": None}
        assets.append(item)
        try:
            refs = reference_prices(root / "data" / ("history_" + cid + ".csv"), cid, cutoff)
        except (OSError, ValueError) as exc:
            item["reason"] = str(exc)
            continue
        matches = []
        for venue in VENUES:
            if venue not in clients and venue not in unavailable:
                try:
                    client = factory(venue)
                    client.load_markets()
                    clients[venue] = client
                except Exception as exc:
                    unavailable[venue] = str(exc)[:200]
            if venue not in clients:
                continue
            client = clients[venue]
            pair = market_pair(client, sym)
            if not pair:
                continue
            attempt = {"exchange": venue, "pair": pair}
            item["attempts"].append(attempt)
            try:
                # 300 completed hours is sufficient for the existing 7-day baseline;
                # fetch an explicit start to avoid endpoints returning old history.
                raw = client.fetch_ohlcv(pair, "1h", since=end_ms-300*HOUR, limit=300)
                bars = validate_hourly(raw, end_ms)
                status, checks = compare(bars, refs)
                attempt.update(status=status, checks=checks, bars=len(bars))
                if status == "PRICE_CORROBORATED":
                    matches.append((venue, pair, bars))
            except Exception as exc:
                attempt.update(status="DATA_UNAVAILABLE", reason=str(exc)[:200])
            if len(matches) == 2:
                break
            # Bound work for the pilot: at most five listed venue attempts per asset.
            if len(item["attempts"]) >= 5:
                break
        if len(matches) < 2:
            item["reason"] = "Fewer than two independent venue price matches; no research watch"
            continue
        # Preserve preferred venue order. Do not combine volumes across venues.
        venue, pair, bars = matches[0]
        current = features(bars)[-1].copy()
        current.pop("index")
        item.update(status="PROVISIONAL_HOURLY_READY", identity_status="TWO_VENUE_PRICE_CORROBORATED_NOT_CANONICAL",
                    exchange=venue, pair=pair, corroborating_venue=matches[1][0],
                    quote=pair.split("/")[1], quote_caution="USDT/USDC parity assumed; proxy denominated in quote units" if not pair.endswith("/USD") else "USD quote turnover proxy",
                    price_mismatch_seen=any(a.get("status")=="PRICE_MISMATCH" for a in item["attempts"]),
                    activity=current)
        print(cid, sym, item["status"], flush=True)
    ready = [x for x in assets if x["status"] == "PROVISIONAL_HOURLY_READY"]
    return {"status": "AUDIT_COMPLETE", "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "signal_close_utc": iso(end_ms), "daily_reference_cutoff": cutoff.isoformat(),
            "existing_mapping_count_including_benchmarks": len(mapped),
            "eligible_unmapped": eligible, "attempted": len(assets), "provisional_ready": len(ready),
            "candidate_watches": sum(x["activity"]["activity"] != "NO_WATCH" for x in ready),
            "rejected_identity": rejected, "exchange_unavailable": unavailable, "assets": assets,
            "policy": "Audit only; no production import, EMA claim or automatic alert. Exact base discovery plus two-venue USD/stablecoin price corroboration is not canonical identity proof."}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, default=Path("."))
    p.add_argument("--max-candidates", type=int, default=75)
    p.add_argument("--output", type=Path, default=Path("intraday_expansion_output/audit.json"))
    a = p.parse_args()
    if not 1 <= a.max_candidates <= 150:
        p.error("max-candidates must be 1-150")
    a.output.parent.mkdir(parents=True, exist_ok=True)
    end = int(datetime.now(timezone.utc).timestamp()*1000)//HOUR*HOUR
    try:
        result = audit(a.root, end, a.max_candidates)
    except Exception as exc:
        result = {"status": "FAILED", "error": str(exc), "signal_close_utc": iso(end)}
    a.output.write_text(json.dumps(result, indent=2, allow_nan=False)+"\n")
    print({k:v for k,v in result.items() if k != "assets" and k != "rejected_identity"})
    if result["status"] == "FAILED":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
