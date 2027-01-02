"""Build a point-in-time news research queue. Does not search or score news."""
import argparse
import csv
import json
from collections import Counter
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

from volume_acceleration import cutoff_for, day, number, stamp

DIRECTIONS = ("BULLISH", "BEARISH", "UNRESOLVED")
WATCH_STAGES = {"EXCEPTIONAL_ACTIVITY", "ELEVATED_ACTIVITY", "EARLY_VOLUME_WATCH"}
JSON_PATH = "catalyst_research_queue.json"
CSV_PATH = "catalyst_research_queue.csv"
COVERAGE_PATH = "catalyst_research_coverage.json"
FIELDS = (
    "id", "symbol", "name", "technical_direction", "volume_research_rank",
    "activity_stage", "snapshot_growth", "daily_multiple", "previous_daily_multiple",
    "snapshot_volume_usd", "daily_volume_usd", "completed_close", "daily_return",
    "archive_close_change", "ema_status", "exchange_price_corroborated", "cautions",
    "identity_review", "cutoff", "observed_at_utc", "search_start_utc",
    "search_end_utc", "emphasis_start_utc", "completed_day_start_utc",
    "completed_day_end_utc", "snapshot_window_start_utc", "previous_observed_at_utc",
    "research_status", "news_polarity", "materiality", "reliability",
    "price_reaction", "event_type", "publication_time_utc", "timing",
    "confirmation_status", "source_urls", "summary",
)


def build_queue(rows, volume_meta, radar_as_of, limit=5):
    """Select at most limit volume watches per direction using the existing rank."""
    if not 1 <= limit <= 50:
        raise ValueError("per-direction limit must be 1–50")
    observed = stamp(radar_as_of)
    cutoff = cutoff_for(observed)
    if (volume_meta.get("status") != "AVAILABLE"
            or stamp(volume_meta["observed_at_utc"]) != observed
            or day(volume_meta.get("cutoff")) != cutoff):
        raise ValueError("volume report missing, failed, or stale relative to current scan")
    if volume_meta.get("eligible_rows") != len(rows):
        raise ValueError("volume report row count does not match coverage")
    ids = Counter(str(row.get("id", "")) for row in rows)
    if "" in ids or any(count != 1 for count in ids.values()):
        raise ValueError("volume report has missing or duplicate IDs")
    symbols = Counter(str(row.get("symbol") or "").strip().casefold() for row in rows)
    previous = None
    if volume_meta.get("comparable_scans"):
        previous = stamp(volume_meta["previous_observed_at_utc"])
        if not timedelta(hours=12) <= observed - previous <= timedelta(hours=36):
            raise ValueError("invalid preceding snapshot interval")
        if cutoff_for(previous) != cutoff - timedelta(days=1):
            raise ValueError("preceding snapshot cutoff is not consecutive")

    by_direction = {direction: [] for direction in DIRECTIONS}
    for row in rows:
        if (stamp(row["observed_at_utc"]) != observed
                or day(row.get("cutoff")) != cutoff):
            raise ValueError("volume report contains mismatched observation timestamps")
        if row.get("activity_stage") not in WATCH_STAGES:
            continue
        direction = row.get("direction")
        if direction not in by_direction:
            raise ValueError("unknown volume research direction")
        rank = int(row["research_rank"])
        if rank <= 0:
            raise ValueError("invalid research rank")
        by_direction[direction].append((rank, row))

    daily_start = datetime.combine(cutoff, time.min, tzinfo=timezone.utc)
    queued = []
    for direction, entries in by_direction.items():
        ranks = [rank for rank, _ in entries]
        if len(set(ranks)) != len(ranks):
            raise ValueError("duplicate research ranks within direction")
        for rank, row in sorted(entries, key=lambda entry: entry[0])[:limit]:
            symbol = str(row.get("symbol") or "").strip()
            name = str(row.get("name") or "").strip()
            caution = row.get("cautions") or ""
            identity = ("REQUIRED" if not symbol or not name or
                        symbols[symbol.casefold()] > 1 or "identity" in caution.casefold()
                        or "shared ticker" in caution.casefold()
                        else "CHECK_FULL_PROJECT_NAME")
            entry = dict.fromkeys(FIELDS)
            entry.update({key: row.get(key) for key in (
                "id", "symbol", "name", "activity_stage", "snapshot_growth",
                "daily_multiple", "previous_daily_multiple", "snapshot_volume_usd",
                "daily_volume_usd", "completed_close", "daily_return", "ema_status",
                "exchange_price_corroborated", "cautions",
            )})
            for key in ("snapshot_growth", "daily_multiple", "previous_daily_multiple",
                        "snapshot_volume_usd", "daily_volume_usd", "completed_close", "daily_return"):
                entry[key] = number(row.get(key))
            corroborated = str(row.get("exchange_price_corroborated", "")).lower()
            entry["exchange_price_corroborated"] = (corroborated == "true"
                                                       if corroborated in ("true", "false") else None)
            entry.update(
                technical_direction=direction,
                volume_research_rank=rank,
                archive_close_change=number(row.get("archived_close_change")),
                identity_review=identity,
                cutoff=cutoff.isoformat(),
                observed_at_utc=observed.isoformat(),
                search_start_utc=(observed-timedelta(days=7)).isoformat(),
                search_end_utc=observed.isoformat(),
                emphasis_start_utc=(observed-timedelta(hours=48)).isoformat(),
                completed_day_start_utc=daily_start.isoformat(),
                completed_day_end_utc=(daily_start+timedelta(days=1)).isoformat(),
                snapshot_window_start_utc=(observed-timedelta(hours=24)).isoformat(),
                previous_observed_at_utc=(previous.isoformat() if previous and row.get("snapshot_paired") in (True, "True", "true") else None),
                research_status="PENDING_RESEARCH",
                news_polarity="UNKNOWN",
            )
            queued.append(entry)
    meta = {
        "status": "AVAILABLE",
        "cutoff": cutoff.isoformat(),
        "observed_at_utc": observed.isoformat(),
        "per_direction_limit": limit,
        "volume_watch_counts": {d: len(v) for d, v in by_direction.items()},
        "queued_counts": {d: sum(r["technical_direction"] == d for r in queued) for d in DIRECTIONS},
        "queued_total": len(queued),
        "research_completed": 0,
        "news_fetch": "NOT_PERFORMED_IN_GITHUB",
        "note": "Pending is not no news found. Window bounds are approximate, not spike onset. No change to technical scores or alert gates.",
    }
    return queued, meta


def live(root, limit=5):
    reports = Path(root) / "reports"
    # Do not retain a previous day's queue when inputs are invalid.
    for path in (JSON_PATH, CSV_PATH, COVERAGE_PATH):
        (reports / path).unlink(missing_ok=True)
    try:
        volume_meta = json.loads((reports / "volume_acceleration_coverage.json").read_text())
        radar_meta = json.loads((reports / "radar_coverage.json").read_text())
        with (reports / "volume_acceleration_radar.csv").open(newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
        queue, meta = build_queue(rows, volume_meta, radar_meta["as_of"], limit)
        (reports / JSON_PATH).write_text(json.dumps({"coverage": meta, "candidates": queue}, indent=2, allow_nan=False)+"\n", encoding="utf-8")
        with (reports / CSV_PATH).open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(queue)
        (reports / COVERAGE_PATH).write_text(json.dumps(meta, indent=2)+"\n", encoding="utf-8")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        for path in (JSON_PATH, CSV_PATH):
            (reports / path).unlink(missing_ok=True)
        (reports / COVERAGE_PATH).write_text(json.dumps({
            "status": "FAILED", "news_fetch": "NOT_PERFORMED_IN_GITHUB",
            "error": str(exc), "note": "No current queue available; do not reuse an old queue."
        }, indent=2)+"\n", encoding="utf-8")
        raise
    print(json.dumps(meta, indent=2))
    return meta


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--per-direction", type=int, default=5)
    args = parser.parse_args()
    live(args.root, args.per_direction)
