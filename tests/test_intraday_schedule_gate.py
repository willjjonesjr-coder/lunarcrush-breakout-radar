import copy
import unittest
from datetime import datetime, timezone, timedelta

from intraday_schedule_gate import decision


class ScheduleGateTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2027, 1, 2, 8, 47, tzinfo=timezone.utc)
        self.hour = self.now.replace(minute=0)
        self.cutoff = "2027-01-01"
        self.stamp = "2027-01-02T01:00:00Z"
        self.mapping = {"10": {"exchange": "kraken", "pair": "XLM/USD"}}
        self.row = {"id": "10", "signal_close_utc": self.hour.isoformat(), **self.mapping["10"]}
        self.report = {
            "status": "AVAILABLE",
            "signal_close_utc": self.hour.isoformat(),
            "generated_at_utc": (self.hour + timedelta(minutes=23)).isoformat(),
            "daily_verification_cutoff": self.cutoff, "radar_identity_as_of": self.stamp,
            "mapped_assets": 1, "eligible_mapped_alts": 1, "attempted": 1, "validated_assets": 1,
            "blockers": {}, "coverage": {"10": self.mapping["10"].copy()},
            "all_assets": [self.row.copy()], "candidates": []
        }

    def check(self, report=None, mapping=None, cutoff=None, stamp=None, now=None):
        return decision(self.report if report is None else report,
                        self.mapping if mapping is None else mapping,
                        cutoff or self.cutoff, stamp or self.stamp, now or self.now)[0]

    def test_current_hour_full_coverage_skips(self):
        self.assertTrue(self.check())

    def test_empty_candidate_list_is_not_failure(self):
        self.assertTrue(self.check())

    def test_next_hour_runs_even_if_report_is_new(self):
        self.assertFalse(self.check(now=self.now + timedelta(hours=1)))

    def test_failed_stale_future_or_malformed_report_runs(self):
        for updates in (
            {"status": "FAILED"}, {"status": "NO_VALIDATED_HOUR_DATA"},
            {"signal_close_utc": (self.hour - timedelta(hours=1)).isoformat()},
            {"signal_close_utc": (self.hour + timedelta(hours=1)).isoformat()},
            {"generated_at_utc": (self.now + timedelta(minutes=1)).isoformat()},
            {"generated_at_utc": (self.hour - timedelta(minutes=1)).isoformat()},
            {"signal_close_utc": "2027-01-02T08:00:00"}, {"coverage": None},
            {"all_assets": None}, {"candidates": [self.row, self.row]},
            {"blockers": {"10": "stale"}}, {"validated_assets": 0},
            {"validated_assets": True}, {"attempted": 2}, {"eligible_mapped_alts": 2},
            {"mapped_assets": 2}
        ):
            with self.subTest(updates=updates):
                r = copy.deepcopy(self.report)
                r.update(updates)
                self.assertFalse(self.check(report=r))
        self.assertFalse(self.check(report={}))

    def test_changed_daily_inputs_and_pair_runs(self):
        self.assertFalse(self.check(cutoff="2026-12-31"))
        self.assertFalse(self.check(stamp="2027-01-02T02:00:00Z"))
        self.assertFalse(self.check(mapping={"10": {"exchange":"coinbase","pair":"XLM/USD"}}))
        self.assertFalse(self.check(mapping={"11": self.mapping["10"]}))

    def test_same_hour_but_stale_daily_inputs_runs(self):
        r = copy.deepcopy(self.report)
        r["daily_verification_cutoff"] = "2026-12-30"
        self.assertFalse(self.check(report=r, cutoff="2026-12-30"))
        r = copy.deepcopy(self.report)
        r["radar_identity_as_of"] = "2026-12-30T01:00:00Z"
        self.assertFalse(self.check(report=r, stamp=r["radar_identity_as_of"]))


if __name__ == "__main__":
    unittest.main()
