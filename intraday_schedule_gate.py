"""Skip a scheduled duplicate only when the current completed hour is fully published.

No network calls. The workflow fetches the report from the dedicated data branch.
An absent, partial, malformed, future or stale report is never a reason to skip.
Manual runs intentionally do not use this gate.
"""
import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path


def parse_utc(value):
    if not isinstance(value, str):
        raise ValueError("missing timestamp")
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None or stamp.utcoffset() != timedelta(0):
        raise ValueError("timestamp must be UTC")
    return stamp


def decision(report, mapping, cutoff, radar_stamp, now=None):
    """Return (already_published, reason). Conservative on every uncertainty."""
    now = now or datetime.now(timezone.utc)
    hour = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    try:
        if report.get("status") != "AVAILABLE":
            return False, "published report is not AVAILABLE"
        close = parse_utc(report.get("signal_close_utc"))
        generated = parse_utc(report.get("generated_at_utc"))
        if close != hour:
            return False, "published report is not for the latest completed UTC hour"
        if not close <= generated <= now:
            return False, "invalid report generation time"
        if (report.get("daily_verification_cutoff") != cutoff
                or parse_utc(report.get("radar_identity_as_of")) != parse_utc(radar_stamp)):
            return False, "daily radar inputs changed"
        if not 1 <= (hour.date() - datetime.fromisoformat(cutoff).date()).days <= 2:
            return False, "daily verification cutoff is stale or future"
        if not timedelta(0) <= now - parse_utc(radar_stamp) <= timedelta(hours=48):
            return False, "daily identity snapshot is stale or future"
        n = report.get("validated_assets")
        if (type(n) is not int or n < 1 or n != report.get("attempted")
                or n != report.get("eligible_mapped_alts")
                or report.get("mapped_assets") != len(mapping)):
            return False, "incomplete or changed mapped-asset coverage"
        if report.get("blockers") != {}:
            return False, "published report has coverage blockers"
        coverage = report.get("coverage")
        assets = report.get("all_assets")
        candidates = report.get("candidates")
        if not isinstance(coverage, dict) or not isinstance(assets, list) or not isinstance(candidates, list):
            return False, "missing report data"
        ids = {r["id"] for r in assets}
        if len(assets) != n or len(ids) != n or set(coverage) != ids or not ids <= set(mapping):
            return False, "inconsistent report asset IDs"
        for row in assets:
            cid = row["id"]
            if parse_utc(row.get("signal_close_utc")) != hour:
                return False, "asset candle does not match report hour"
            source = mapping[cid]
            evidence = coverage[cid]
            if any(row.get(k) != source[k] or evidence.get(k) != source[k]
                   for k in ("exchange", "pair")):
                return False, "verified pair mapping changed"
        # Reject a malformed candidate section without changing any signal logic.
        candidate_ids = [r["id"] for r in candidates]
        if (len(candidate_ids) != len(set(candidate_ids))
                or not set(candidate_ids) <= ids
                or any(parse_utc(r.get("signal_close_utc")) != hour for r in candidates)):
            return False, "inconsistent candidate data"
        return True, "latest completed UTC hour already fully published"
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return False, "malformed or incomplete report metadata"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("report", type=Path)
    p.add_argument("--root", type=Path, default=Path("."))
    args = p.parse_args()
    try:
        report = json.loads(args.report.read_text())
        mapping = json.loads((args.root / "config/symbol_map.json").read_text())
        cutoff = json.loads((args.root / "reports/ema_refresh_latest.json").read_text())["required_completed_day"]
        stamp = json.loads((args.root / "reports/radar_coverage.json").read_text())["as_of"]
        skip, reason = decision(report, mapping, cutoff, stamp)
    except (OSError, ValueError, KeyError, TypeError):
        skip, reason = False, "published report or reference inputs unavailable"
    print(reason)
    # Exit 0 means safe to skip the scheduled scan; 1 means run it.
    return 0 if skip else 1


if __name__ == "__main__":
    raise SystemExit(main())
