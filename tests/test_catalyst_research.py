import csv
import json
import tempfile
import unittest
from pathlib import Path

from catalyst_research import build_queue, live, JSON_PATH, CSV_PATH, COVERAGE_PATH


AS_OF = "2027-01-01T03:00:00+00:00"
PREVIOUS = "2026-12-31T03:00:00+00:00"
CUTOFF = "2026-12-31"


def row(i, direction="BULLISH", rank=1, **overrides):
    return dict({
        "id": str(i), "symbol": "T" + str(i), "name": "Token " + str(i),
        "direction": direction, "research_rank": rank,
        "activity_stage": "ELEVATED_ACTIVITY", "snapshot_growth": 3,
        "daily_multiple": 2, "observed_at_utc": AS_OF, "cutoff": CUTOFF,
        "snapshot_paired": True, "cautions": "", "archived_close_change": -0.1,
    }, **overrides)


def meta(rows, **overrides):
    return dict({
        "status": "AVAILABLE", "observed_at_utc": AS_OF, "cutoff": CUTOFF,
        "eligible_rows": len(rows), "previous_observed_at_utc": PREVIOUS,
        "comparable_scans": True,
    }, **overrides)


class CatalystQueueTests(unittest.TestCase):
    def test_balanced_rank_and_pending_not_absence(self):
        rows = [row(1, rank=2), row(2, rank=1), row(3, "BEARISH"),
                row(4, "UNRESOLVED", activity_stage="EARLY_VOLUME_WATCH"),
                row(5, activity_stage="NO_WATCH", research_rank="")]
        queue, coverage = build_queue(rows, meta(rows), AS_OF, limit=1)
        self.assertEqual([r["id"] for r in queue], ["2", "3", "4"])
        self.assertEqual(coverage["volume_watch_counts"]["BULLISH"], 2)
        for entry in queue:
            self.assertEqual(entry["research_status"], "PENDING_RESEARCH")
            self.assertEqual(entry["news_polarity"], "UNKNOWN")
            self.assertIsNone(entry["materiality"])
            self.assertIsNone(entry["summary"])
        self.assertEqual(coverage["research_completed"], 0)

    def test_time_bounds_and_separate_snapshot_and_daily_windows(self):
        rows = [row(1, snapshot_paired=False)]
        queue, _ = build_queue(rows, meta(rows), AS_OF)
        q = queue[0]
        self.assertEqual(q["search_start_utc"], "2026-12-25T03:00:00+00:00")
        self.assertEqual(q["search_end_utc"], AS_OF)
        self.assertEqual(q["emphasis_start_utc"], "2026-12-30T03:00:00+00:00")
        self.assertEqual(q["completed_day_start_utc"], "2026-12-31T00:00:00+00:00")
        self.assertEqual(q["completed_day_end_utc"], "2027-01-01T00:00:00+00:00")
        self.assertEqual(q["snapshot_window_start_utc"], PREVIOUS)
        self.assertIsNone(q["previous_observed_at_utc"])

    def test_shared_ticker_and_identity_cautions(self):
        rows = [row(1, symbol="SAME"), row(2, "BEARISH", symbol="same"),
                row(3, "UNRESOLVED", cautions="identity mismatch")]
        queue, _ = build_queue(rows, meta(rows), AS_OF)
        self.assertTrue(all(q["identity_review"] == "REQUIRED" for q in queue))

    def test_stale_failed_duplicate_and_incomplete_inputs_rejected(self):
        rows = [row(1)]
        for altered in [meta(rows, status="FAILED"), meta(rows, observed_at_utc=PREVIOUS),
                        meta(rows, eligible_rows=2)]:
            with self.assertRaises(ValueError):
                build_queue(rows, altered, AS_OF)
        duplicate_rows = [row(1), row(1, "BEARISH")]
        with self.assertRaises(ValueError):
            build_queue(duplicate_rows, meta(duplicate_rows), AS_OF)
        stale_rows = [row(1, observed_at_utc=PREVIOUS)]
        with self.assertRaises(ValueError):
            build_queue(stale_rows, meta(stale_rows), AS_OF)
        duplicate_rank = [row(1), row(2)]
        with self.assertRaises(ValueError):
            build_queue(duplicate_rank, meta(duplicate_rank), AS_OF)

    def test_empty_queue_is_not_failed(self):
        queue, coverage = build_queue([], meta([]), AS_OF)
        self.assertEqual(queue, [])
        self.assertEqual(coverage["status"], "AVAILABLE")

    def test_live_writes_and_removes_stale_outputs_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reports = root / "reports"
            reports.mkdir()
            rows = [row(1), row(2, "BEARISH")]
            (reports / "radar_coverage.json").write_text(json.dumps({"as_of": AS_OF}))
            (reports / "volume_acceleration_coverage.json").write_text(json.dumps(meta(rows)))
            with (reports / "volume_acceleration_radar.csv").open("w", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
            live(root)
            self.assertEqual(len(json.loads((reports / JSON_PATH).read_text())["candidates"]), 2)
            self.assertTrue((reports / CSV_PATH).is_file())
            (reports / "volume_acceleration_coverage.json").write_text('{"status":"FAILED"}')
            with self.assertRaises(ValueError):
                live(root)
            self.assertFalse((reports / JSON_PATH).exists())
            self.assertFalse((reports / CSV_PATH).exists())
            self.assertEqual(json.loads((reports / COVERAGE_PATH).read_text())["status"], "FAILED")


if __name__ == "__main__":
    unittest.main()
