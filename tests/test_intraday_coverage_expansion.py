import tempfile
import json
import unittest
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

from intraday_coverage_expansion import audit, compare, reference_prices, select_targets, market_pair
from intraday_volume_watch import HOUR


class ExpansionTests(unittest.TestCase):
    def test_pinned_first_and_duplicate_symbol_rejected(self):
        def row(cid, sym, volume):
            return dict(id=cid, symbol=sym, name=sym+" name", volume_spike_multiple=volume,
                        volume_spike_status="VALID", ranking_eligible="True", history_selection="ANALYZED")
        rows = [row("164180","ACU",2), row("5","HOT",99), row("6","HOT",5),
                row("7","OTHER",10), row("8","BLOCKED",100), row("9","MAPPED",100)]
        targets, rejected, count = select_targets(rows, rows, {"9":{}}, {"8":"conflict"}, 75)
        self.assertEqual([r["id"] for r in targets], ["164180","7"])
        self.assertEqual(count,2)
        self.assertEqual(set(rejected), {"5","6","8"})

    def test_exact_day_and_mismatch(self):
        start = datetime(2026,12,25,tzinfo=timezone.utc)
        refs = {start.date()+timedelta(days=d): 1+d*.01 for d in range(3)}
        bars = [(int(start.timestamp()*1000)+i*HOUR,1,1.1,.9,refs[start.date()+timedelta(days=i//24)],30000)
                for i in range(72)]
        self.assertEqual(compare(bars, refs)[0],"PRICE_CORROBORATED")
        self.assertEqual(compare(bars[:-1], refs)[0],"INSUFFICIENT_ALIGNED_DATA")
        b = list(bars)
        b[-1] = (*b[-1][:4], 1.5, b[-1][5])
        self.assertEqual(compare(b, refs)[0],"PRICE_MISMATCH")

    def test_reference_rejects_wrong_identity_partial_and_gaps(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/"history.csv"
            p.write_text("time,close,coin_id\n2026-12-28T00:00:00Z,1,7\n2026-12-29T00:00:00Z,1.1,7\n2026-12-30T00:00:00Z,1.2,7\n2026-12-31T00:00:00Z,2,7\n")
            cutoff=date(2026,12,30)
            self.assertEqual(len(reference_prices(p,"7",cutoff)),3)
            with self.assertRaises(ValueError):
                reference_prices(p,"8",cutoff)
            with self.assertRaises(ValueError):
                reference_prices(p,"7",date(2027,1,1))

    def test_exact_active_spot_only(self):
        class Client:
            has={"fetchOHLCV":True}
            timeframes={"1h":"1h"}
            markets={"ACU/USD":{"active":False,"spot":True,"base":"ACU","quote":"USD"},
                     "ACU/USDT":{"active":True,"spot":True,"base":"ACU","quote":"USDT"}}
        self.assertEqual(market_pair(Client(),"ACU"),"ACU/USDT")
        self.assertIsNone(market_pair(Client(),"OTHER"))


    def test_audit_requires_two_venues_and_retains_provisional_label(self):
        now = datetime.now(timezone.utc)
        end = int(now.timestamp()*1000)//HOUR*HOUR
        cutoff = now.date()-timedelta(days=1)
        start = end-300*HOUR
        def price(d):
            return 1 + (d-cutoff).days*.01
        class Client:
            has={"fetchOHLCV":True}
            timeframes={"1h":"1h"}
            def __init__(self, enabled):
                self.markets = {"ACU/USD":{"active":True,"spot":True,"base":"ACU","quote":"USD"}} if enabled else {}
            def load_markets(self):
                pass
            def fetch_ohlcv(self, pair, timeframe, since, limit):
                output=[]
                for i in range(300):
                    t=start+i*HOUR
                    p=price(datetime.fromtimestamp(t/1000,timezone.utc).date())
                    output.append((t,p,p*1.02,p*.98,p,30000))
                return output
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for d in ("reports","config","data"):
                (root/d).mkdir()
            for path, content in {
                "reports/ema_refresh_latest.json":{"required_completed_day":cutoff.isoformat()},
                "reports/radar_coverage.json":{"as_of":now.isoformat()},
                "config/symbol_map.json":{},
                "config/price_corroboration_conflicts.json":{},
                "config/asset_identity_registry.json":{}
            }.items():
                (root/path).write_text(json.dumps(content))
            (root/"data/universe_latest.csv").write_text("id,symbol,name\n164180,ACU,Acurast\n")
            (root/"reports/radar_candidates.csv").write_text(
                "id,symbol,name,ranking_eligible,history_selection\n164180,ACU,Acurast,True,ANALYZED\n")
            (root/"data/history_164180.csv").write_text("time,close,coin_id\n"+"".join(
                f"{d.isoformat()}T00:00:00Z,{price(d)},164180\n" for d in
                [cutoff-timedelta(days=i) for i in range(5)]))
            one=audit(root,end,factory=lambda venue:Client(venue=="coinbase"))
            self.assertEqual(one["provisional_ready"],0)
            two=audit(root,end,factory=lambda venue:Client(venue in {"coinbase","kraken"}))
            self.assertEqual(two["provisional_ready"],1)
            item=two["assets"][0]
            self.assertFalse(item["alert_eligible"])
            self.assertEqual(item["daily_ema_stage"],"UNAVAILABLE")
            self.assertEqual(item["exchange"],"coinbase")
            self.assertEqual(item["corroborating_venue"],"kraken")


if __name__ == "__main__":
    unittest.main()
