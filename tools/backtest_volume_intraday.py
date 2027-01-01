"""Exchange-only 4h lead/lag pilot. Uses explicit verified mappings, no ticker guesses."""
import argparse
import json
import math
import sys
from datetime import datetime, timezone, timedelta, date
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from directional_ema import verified_histories
from tools.backtest_volume_acceleration import stat

STEP = 4*60*60*1000
BARS_PER_DAY = 6

def validate_bars(raw, cutoff_ms):
    """OHLCV timestamps are candle openings; only completed UTC 4h bars."""
    out=[]
    for r in raw:
        if len(r)<6 or not all(isinstance(x,(int,float)) and math.isfinite(x) for x in r[:6]):
            raise ValueError("non-finite OHLCV")
        t,o,h,l,c,v=r[:6]
        if t+STEP>cutoff_ms:
            continue
        if t%STEP or min(o,h,l,c)<=0 or h<max(o,c,l) or l>min(o,c,h) or v<0:
            raise ValueError("invalid OHLCV")
        out.append([int(t),o,h,l,c,v])
    out.sort(key=lambda r:r[0])
    if len(out)<60 or any(b[0]-a[0]!=STEP for a,b in zip(out,out[1:])):
        raise ValueError("short, duplicate or gapped 4h archive")
    if out[-1][0]+STEP!=cutoff_ms:
        raise ValueError("stale 4h archive")
    return out

def corroborate_daily(bars, daily):
    """Exact UTC day comparisons to independently stored verified daily closes."""
    groups={}
    for r in bars:
        d=datetime.fromtimestamp(r[0]/1000,tz=timezone.utc).date()
        groups.setdefault(d,[]).append(r)
    daily_by_day={t.date():float(x) for t,x in daily.close.items()}
    checks=[]
    for d,rs in sorted(groups.items()):
        if len(rs)==BARS_PER_DAY and d in daily_by_day:
            checks.append(abs(rs[-1][4]/daily_by_day[d]-1)<=.02)
    if len(checks)<3 or sum(checks)/len(checks)<.95:
        raise ValueError("4h/daily price corroboration failed")
    return {"aligned_days":len(checks),"within_2pct":sum(checks)}

def events_for_bars(bars):
    """Every 4h close; 24h totals against non-overlapping prior 24h and 7 days.
    Entry is the following 4h close, never the signal candle or its open.
    No same-candle return is treated as a forward outcome.
    """
    result=[]
    closes=[r[4] for r in bars]
    # Approximate quote turnover from close times base volume; not exchange-reported USD volume.
    vols=[r[4]*r[5] for r in bars]
    for i in range(8*BARS_PER_DAY-1,len(bars)):
        cur=sum(vols[i-5:i+1]); prev=sum(vols[i-11:i-5])
        base=sum(vols[i-47:i-5])/7
        # Prior day's volume vs preceding seven days needs one additional day.
        if i<9*BARS_PER_DAY-1:
            continue
        prior_base=sum(vols[i-53:i-11])/7
        if min(prev,base,prior_base)<=0:
            continue
        ret=closes[i]/closes[i-6]-1
        weekly=closes[i]/closes[i-42]-1
        multiple=cur/base
        prior_multiple=prev/prior_base
        growth=cur/prev
        quiet=prior_multiple<=1 and 1.25<=multiple<2
        event={"signal_close_utc":datetime.fromtimestamp((bars[i][0]+STEP)/1000,tz=timezone.utc).isoformat(),
               "rolling_24h_growth":growth,"daily_multiple":multiple,"prior_daily_multiple":prior_multiple,
               "quiet":quiet,"return_24h":ret,"return_7d":weekly}
        for horizon in (6,18,42):
            end=i+1+horizon
            event[f"post_{horizon*4}h"]=closes[end]/closes[i+1]-1 if end<len(bars) else None
        result.append(event)
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root",type=Path,default=Path("."))
    p.add_argument("--cutoff",type=date.fromisoformat,required=True)
    p.add_argument("--max-assets",type=int,default=47)
    p.add_argument("--output",type=Path,default=Path("volume_intraday_backtest.json"))
    args=p.parse_args()
    import ccxt
    cutoff_ms=int(datetime.combine(args.cutoff+timedelta(days=1),datetime.min.time(),tzinfo=timezone.utc).timestamp()*1000)
    histories,blockers=verified_histories(args.root,args.cutoff)
    mapping=json.loads((args.root/"config/symbol_map.json").read_text())
    clients={}
    events,coverage=[],{}
    ids=[cid for cid in sorted(histories) if cid not in ("1","2","164180")]
    for cid in ids[:max(0,args.max_assets)]:
        m=mapping[cid]
        try:
            name=m["exchange"]
            if name not in clients:
                clients[name]=getattr(ccxt,name)({"enableRateLimit":True,"timeout":20000})
                clients[name].load_markets()
            client=clients[name]
            if not client.has.get("fetchOHLCV") or "4h" not in (client.timeframes or {}):
                raise ValueError("exchange lacks 4h public history")
            if m["pair"] not in client.markets:
                raise ValueError("verified pair unavailable")
            bars=validate_bars(client.fetch_ohlcv(m["pair"],timeframe="4h",limit=720),cutoff_ms)
            checks=corroborate_daily(bars,histories[cid])
            e=events_for_bars(bars)
            events.extend({"id":cid,**r} for r in e)
            coverage[cid]={"exchange":name,"pair":m["pair"],"bars":len(bars),
                           "first":datetime.fromtimestamp(bars[0][0]/1000,tz=timezone.utc).isoformat(),
                           "last_completed":datetime.fromtimestamp((bars[-1][0]+STEP)/1000,tz=timezone.utc).isoformat(),
                           **checks}
        except Exception as exc:
            blockers[cid]=str(exc)[:500]
    rules={"baseline":lambda r:True,
           "rolling_2x":lambda r:r["rolling_24h_growth"]>=2,
           "rolling_3x":lambda r:r["rolling_24h_growth"]>=3,
           "rolling_4x":lambda r:r["rolling_24h_growth"]>=4,
           "daily_2x":lambda r:r["daily_multiple"]>=2,
           "quiet_rolling_2x":lambda r:r["quiet"] and r["rolling_24h_growth"]>=2,
           "acu_like":lambda r:r["quiet"] and r["rolling_24h_growth"]>=3 and r["return_24h"]<=0 and r["return_7d"]<=0}
    results={}
    for name,rule in rules.items():
        chosen=[r for r in events if rule(r)]
        # 24h cooldown per asset per rule prevents counting the same spike every four hours.
        last={}
        distinct=[]
        for r in sorted(chosen,key=lambda r:(r["id"],r["signal_close_utc"])):
            t=datetime.fromisoformat(r["signal_close_utc"])
            if r["id"] not in last or t-last[r["id"]]>=timedelta(days=1):
                distinct.append(r)
                last[r["id"]]=t
        results[name]={"signals_before_cooldown":len(chosen),"signals":len(distinct),
                       "assets":len({r["id"] for r in distinct}),
                       **{f"post_{h}h":stat([r[f"post_{h}h"] for r in distinct]) for h in (24,72,168)}}
    report={"status":"AVAILABLE" if coverage else "NO VALIDATED INTRADAY HISTORIES",
            "cutoff":args.cutoff.isoformat(),"coverage":coverage,"blockers":blockers,
            "eligible_4h_observations":len(events),"results":results,
            "acu_status":"Excluded hypothesis asset; no automatic ACU exchange mapping.",
            "limitations":["Verified daily mappings today do not eliminate survivorship bias.",
                           "Exchange-native quote-turnover approximation, not historical LunarCrush snapshots.",
                           "Public exchange retention (Kraken normally 720 candles) limits covered cycles.",
                           "4h sampling, overlapping rolling windows, 24h signal cooldown; not independent events.",
                           "Entry at next 4h close, no fees or slippage. No validated predictive edge."]}
    args.output.write_text(json.dumps(report,indent=2,allow_nan=False)+"\n")
    print(report["status"],len(coverage),"assets,",len(events),"4h observations")
if __name__=="__main__":
    main()
