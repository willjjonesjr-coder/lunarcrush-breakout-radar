import unittest
from datetime import datetime, timezone

from intraday_volume_watch import HOUR, validate_hourly, features, study, aggregate

START = int(datetime(2026,12,1,tzinfo=timezone.utc).timestamp()*1000)


def bars(n=260):
    return [(START+i*HOUR, 1, 1.02, .98, 1, 30000) for i in range(n)]


def change(b, i, volume, price=1):
    b[i] = (b[i][0], price, price*1.02, price*.98, price, volume)


class HourlyWatchTests(unittest.TestCase):
    def test_early_before_24h_spike_and_price_direction_neutral(self):
        b = bars()
        change(b,220,90000)
        change(b,221,90000)
        change(b,222,90000)
        change(b,223,750000)
        rows = features(b)
        lookup = {r["index"]:r for r in rows}
        r = lookup[220]
        self.assertAlmostEqual(r["hour_multiple"],3)
        self.assertAlmostEqual(r["three_hour_multiple"],5/3)
        self.assertLess(r["rolling_24h_multiple"],2)
        self.assertEqual(r["activity"],"EARLY_ACCELERATION")
        self.assertEqual(r["price_direction"],"UNRESOLVED")
        self.assertEqual(lookup[223]["activity"],"NEW_24H_SPIKE")
        result = study(b,rows)
        self.assertGreater(result["early_watches_after_6h_cooldown"]["hits"],0)
        self.assertGreater(result["onsets_with_early_watch"],0)

    def test_causal_and_symmetric_price_breaks(self):
        b = bars()
        change(b,220,90000,1.04)
        bullish = features(b[:221])[-1]
        self.assertEqual(bullish["price_direction"],"BULLISH_PRICE_BREAK")
        self.assertEqual(bullish, {r["index"]:r for r in features(b)}[220])
        change(b,220,95000,.96)
        bearish = features(b[:221])[-1]
        self.assertEqual(bearish["price_direction"],"BEARISH_PRICE_BREAK")
        self.assertTrue(bearish["early_watch"])

    def test_thin_liquidity_not_alerted(self):
        b = [(r[0],r[1],r[2],r[3],r[4],100) for r in bars()]
        change(b,220,400)
        r = {r["index"]:r for r in features(b)}[220]
        self.assertFalse(r["liquidity_screen"])
        self.assertFalse(r["early_watch"])

    def test_invalid_and_partial_candles(self):
        b = bars()
        end = b[-1][0]+HOUR
        partial = (end, 1, 1, 1, 1, 100000000)
        self.assertEqual(validate_hourly(b+[partial],end),b)
        with self.assertRaises(ValueError):
            validate_hourly(b[:-1],end)
        with self.assertRaises(ValueError):
            validate_hourly(b[:200]+b[201:],end)
        with self.assertRaises(ValueError):
            validate_hourly(b+[b[200]],end)

    def test_same_utc_hour_baseline_not_other_hours(self):
        b = bars()
        for i in range(4,len(b),24):
            change(b,i,90000)
        r = {r["index"]:r for r in features(b)}[220]
        self.assertAlmostEqual(r["hour_multiple"],1)
        self.assertFalse(r["early_watch"])

    def test_no_repeated_new_spike_and_missing_future(self):
        b = bars()
        change(b,258,1000000)
        change(b,259,1000000)
        rows = features(b)
        self.assertTrue(rows[-2]["new_spike"])
        self.assertFalse(rows[-1]["new_spike"])
        r = study(b,rows)
        self.assertEqual(r["early_watches_after_6h_cooldown"]["observations"],0)

    def test_aggregate_empty(self):
        r = aggregate({"studies":{}})
        self.assertIsNone(r["summary"]["onset_recall"])


if __name__ == "__main__":
    unittest.main()
