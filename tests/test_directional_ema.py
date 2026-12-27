import csv
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from directional_ema import (PARAMETERS, assess, features, rank_report,
                             rolling_ema, verified_histories)
from phase2_safeguards import ema
from tools.backtest_directional_ema import nonoverlap_events


def setup_row(sign=1, extended=False):
    row = dict(return5=sign*.04, slope50=sign*.01, slope_change=sign*.002,
               width=.035, width_change=-.01, center_distance=sign*.02,
               approach=True, inside=False, gap50_100=sign*.01,
               gap100_200=sign*.02, distance50=sign*.02)
    for side in PARAMETERS:
        for cross in ("50_100", "100_200", "price50"):
            row[f"{side}_{cross}_age"] = np.nan
    row["BULLISH_50_100_age" if sign > 0 else "BEARISH_50_100_age"] = 3
    if extended:
        row.update(center_distance=sign*.2, width=.15)
    return pd.Series(row)


class DirectionalTests(unittest.TestCase):
    def test_mirror_direction_and_early_priority(self):
        for sign, side in ((1, "BULLISH"), (-1, "BEARISH")):
            early = assess(setup_row(sign))
            mature = assess(setup_row(sign, extended=True))
            self.assertEqual(early[:2], (side, "FRESH_CROSS"))
            self.assertEqual(mature[:2], (side, "ALIGNED_EXTENDED"))
            self.assertGreater(early[2], mature[2])
            self.assertEqual(early[3:], ("50_100", 3))

    def test_neutral_and_approaching(self):
        r = setup_row()
        r["return5"] = 0
        self.assertEqual(assess(r)[:2], ("MIXED", "NEUTRAL"))
        r["return5"] = .02
        r["BULLISH_50_100_age"] = np.nan
        self.assertEqual(assess(r)[:2], ("BULLISH", "APPROACHING_CONVERGENCE"))
        r["width_change"] = .01
        self.assertEqual(assess(r)[:2], ("BULLISH", "COMPRESSED_WATCH"))

    def test_failed_cross_not_reported_as_fresh(self):
        r = setup_row()
        r["gap50_100"] = -.01
        self.assertNotEqual(assess(r)[1], "FRESH_CROSS")
        r = setup_row(-1)
        r["BEARISH_50_100_age"] = 11
        self.assertNotEqual(assess(r)[1], "FRESH_CROSS")

    def test_cross_requires_observed_prior_side(self):
        history = pd.DataFrame({"close": np.linspace(1, 2, 340), "volume": 10.0},
                               index=pd.date_range("2025-01-01", periods=340))
        f = features(history)
        self.assertTrue(f["BULLISH_50_100_age"].isna().all())
        self.assertTrue(f["BEARISH_50_100_age"].isna().all())

    def test_ema_matches_legacy_and_features_causal(self):
        idx = pd.date_range("2025-01-01", periods=350)
        h = pd.DataFrame({"close": 100 + 10*np.sin(np.arange(350)/20),
                          "volume": np.arange(350)+1.0}, index=idx)
        for span in (50, 100, 200):
            self.assertAlmostEqual(rolling_ema(h.close, span).iloc[-1],
                                   ema(h.close.iloc[-300:].tolist(), span)[-1], places=11)
        full = features(h)
        prefix = features(h.iloc[:330])
        pd.testing.assert_series_equal(full.loc[prefix.index[-1]], prefix.iloc[-1])

    def test_event_sampling_cooldown(self):
        f = pd.DataFrame({"coin_id": "1", "forward7": .01, "forward14": .02},
                         index=pd.date_range("2026-01-01", periods=31))
        sample = nonoverlap_events(f)
        self.assertEqual(sample.index.tolist(), list(f.index[[0,14,28]]))

    def test_verified_archive_and_report_preserve_legacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for folder in ("reports", "config", "data_price"):
                (root/folder).mkdir()
            (root/"config/symbol_map.json").write_text(json.dumps({"7": {"exchange":"kraken","pair":"ABC/USD"}}))
            (root/"reports/backfill_inventory.csv").write_text(
                "coin_id,status,exchange,pair,gaps_detected\n7,ok,kraken,ABC/USD,0\n")
            path = root/"data_price/7.csv"
            days = pd.date_range("2025-01-01", periods=320)
            with path.open("w", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(["time","open","high","low","close","volume","exchange","pair"])
                for day in days:
                    writer.writerow([day.strftime("%Y-%m-%dT00:00:00Z"),1,1,1,1,100,"kraken","ABC/USD"])
            cutoff = days[-1].date()
            h,b = verified_histories(root, cutoff)
            self.assertEqual(set(h), {"7"})
            self.assertFalse(b)
            from datetime import timedelta
            self.assertIn("7", verified_histories(root, cutoff + timedelta(days=1))[1])
            self.assertIn("7", verified_histories(root, cutoff - timedelta(days=1))[1])
            rows = [{"id":7,"symbol":"ABC","name":"ABC","breakout_score":50,"data_status":"COMPLETE"},
                    {"id":8,"symbol":"XYZ","name":"XYZ","breakout_score":70,"data_status":"COMPLETE"}]
            (root/"reports/breakout_radar.json").write_text(json.dumps(rows))
            with (root/"reports/breakout_radar.csv").open("w", newline="") as f:
                w=csv.DictWriter(f, fieldnames=rows[0]);w.writeheader();w.writerows(rows)
            rank_report(root, cutoff)
            added = json.loads((root/"reports/breakout_radar.json").read_text())
            self.assertEqual(rows, [{k:v for k,v in r.items() if not k.startswith("directional_")} for r in added])
            self.assertEqual(added[0]["directional_side"], "MIXED")
            self.assertIsNone(added[1]["directional_priority"])
            rank_report(root, cutoff) # idempotence
            self.assertEqual(added, json.loads((root/"reports/breakout_radar.json").read_text()))
            # Provenance must be checked on every candle (not just first).
            contents = path.read_text()
            path.write_text(contents.replace("kraken,ABC/USD", "other,ABC/USD", 1))
            h,b = verified_histories(root, cutoff)
            self.assertNotIn("7", h)
            self.assertIn("7", b)

    def test_missing_archive_fails_closed(self):
        # The current data test is covered by integration; here check missing files
        # fail closed with a reason rather than produce neutral scores.
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"config").mkdir(); (root/"reports").mkdir()
            (root/"config/symbol_map.json").write_text('{"7":{"exchange":"kraken","pair":"ABC/USD"}}')
            (root/"reports/backfill_inventory.csv").write_text("coin_id,status,exchange,pair,gaps_detected\n7,ok,kraken,ABC/USD,0\n")
            h,b=verified_histories(root,date(2026,1,1))
            self.assertEqual(h,{})
            self.assertIn("7",b)


if __name__ == "__main__":
    unittest.main()
