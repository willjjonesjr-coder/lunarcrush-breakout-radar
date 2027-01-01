import csv
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from volume_acceleration import (comparable, extract_features, rank, range_evidence,
                                 unique_rows, write_reports)
from tools.backtest_volume_acceleration import build_events, stat
from tools.backtest_volume_intraday import validate_bars, events_for_bars, STEP

def observed(d):
    return datetime.fromisoformat(d+"T09:00:00+00:00")

def row(d, cid="100", symbol="ACU", vol=4_000_000, multiple=1.47, price=.077,
        weekly=-.075, spam=8.57, sent=.14):
    return {"id":cid,"symbol":symbol,"name":"Acurast" if symbol=="ACU" else symbol,
            "ranking_eligible":"True","volume_24h_snapshot":str(vol),"volume_day_value":str(multiple*1_000_000),
            "volume_prior_7d_avg":"1000000","volume_spike_multiple":str(multiple),
            "volume_spike_status":"VALID","expected_complete_day":d,"latest_price_day":d,
            "last_price":str(price),"price_change_7d":str(weekly),"market_cap":"41000000",
            "spam_penalty":str(spam),"sentiment_change":str(sent),"data_status":"PARTIAL HISTORY",
            "breakout_score":"34.90","history_selection":"ANALYZED"}

class VolumeResearch(unittest.TestCase):
    def setUp(self):
        self.now=observed("2026-12-30")
        self.prev=observed("2026-12-29")
        self.cur=row("2026-12-29")
        self.old=row("2026-12-28",vol=1_000_000,multiple=.83,price=.078)
    def test_acu_watch_is_not_direction(self):
        f=extract_features(self.cur,self.old,self.now,self.prev)
        self.assertEqual(f["snapshot_growth"],4)
        self.assertTrue(f["quiet_expansion"])
        self.assertTrue(f["acu_like"])
        with tempfile.TemporaryDirectory() as tmp:
            rows,meta=rank(Path(tmp),self.now,self.prev,[self.cur],[self.old])
            self.assertEqual(rows[0]["direction"],"UNRESOLVED")
            self.assertEqual(rows[0]["activity_stage"],"EXCEPTIONAL_ACTIVITY")
            self.assertIn("spam",rows[0]["cautions"])
            self.assertEqual(rows[0]["legacy_breakout_score"],34.90)
            self.assertTrue(meta["legacy_scores_unchanged"])
            write_reports(tmp,rows,meta)
            self.assertTrue((Path(tmp)/"reports/volume_acceleration_radar.csv").exists())
    def test_missing_stale_invalid_and_changed_identity(self):
        self.assertFalse(comparable(self.now,self.now))
        self.assertIsNone(extract_features(self.cur,self.old,self.now,self.now)["snapshot_growth"])
        self.assertIsNone(extract_features(self.cur,{**self.old,"name":"Other token"},self.now,self.prev)["snapshot_growth"])
        self.assertIsNone(extract_features(self.cur,{**self.old,"volume_24h_snapshot":"0"},self.now,self.prev)["snapshot_growth"])
        for changed in ({"latest_price_day":"2026-12-28"},{"volume_spike_status":"INVALID"},
                        {"volume_day_value":"nan"},{"volume_prior_7d_avg":"0"},{"volume_spike_multiple":"999"}):
            self.assertIsNone(extract_features({**self.cur,**changed},self.old,self.now,self.prev)["daily_multiple"])
    def test_duplicates_are_not_merged(self):
        rows,dups=unique_rows([self.cur,self.old])
        self.assertEqual(rows,{})
        self.assertEqual(dups,["100"])
    def history(self,close):
        d=date(2026,12,29)
        return [{"time":(d-timedelta(days=i)).isoformat(),"close":str(.08 if i else close)} for i in range(7,-1,-1)]
    def test_range_symmetric_and_future_excluded(self):
        for px,side in ((.09,"BULLISH"),(.07,"BEARISH"),(.08,"UNRESOLVED")):
            history=self.history(px)
            history.append({"time":"2026-12-30","close":"999"})
            self.assertEqual(range_evidence(history,date(2026,12,29),px)["range_side"],side)
            self.assertIsNone(range_evidence(history+[history[0]],date(2026,12,29),px))
            self.assertIsNone(range_evidence(history[1:],date(2026,12,29),px))
    def test_full_universe_flag_and_no_direction_from_snapshot(self):
        cur={**self.cur,"id":"101","history_selection":"OUTSIDE HISTORY BUDGET",
             "latest_price_day":"","last_price":"","volume_spike_status":""}
        old={**self.old,"id":"101"}
        with tempfile.TemporaryDirectory() as tmp:
            rows,meta=rank(tmp,self.now,self.prev,[cur],[old])
        self.assertEqual(rows[0]["snapshot_growth"],4)
        self.assertEqual(rows[0]["direction"],"UNRESOLVED")
        self.assertIsNone(rows[0]["daily_multiple"])
    def test_backtest_entry_after_publication(self):
        scans=[]
        for d,price,vol,mul in (("2026-12-28",1,1e6,.8),("2026-12-29",.9,4e6,1.47),
                                ("2026-12-30",1.35,10e6,4),("2026-12-31",1.485,8e6,2)):
            obs=datetime.fromisoformat(d+"T00:00:00+00:00")+timedelta(days=1,hours=9)
            r=row(d,cid="101",symbol="TEST",price=price,vol=vol,multiple=mul)
            scans.append({"observed":obs,"published":obs+timedelta(minutes=20),"sha":d,"rows":{"101":r}})
        _,events,_,_=build_events(scans)
        e=next(x for x in events if x["cutoff"]=="2026-12-29")
        self.assertAlmostEqual(e["report_day_overlap"],.5)
        self.assertAlmostEqual(e["post_1d"],.1)
        self.assertIsNone(e["post_3d"])
        self.assertEqual(stat([None, .1, -.2, 300])["extreme_return_count"],1)
    def test_intraday_causal_and_incomplete(self):
        raw=[[i*STEP,1,1,1,1,100] for i in range(100)]
        bars=validate_bars(raw,99*STEP)
        self.assertEqual(len(bars),99)
        e=events_for_bars(bars)
        self.assertEqual(e[0]["rolling_24h_growth"],1)
        self.assertEqual(e[0]["daily_multiple"],1)
        self.assertEqual(e[0]["post_24h"],0)
        self.assertIsNone(e[-1]["post_24h"])
        with self.assertRaises(ValueError):
            validate_bars(raw[:50]+raw[51:],99*STEP)

if __name__=="__main__":
    unittest.main()
