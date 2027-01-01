"""Point-in-time archived scan study. Read-only; no tuning on ACU or holdout."""
import argparse
import csv
import io
import json
import math
import os
import statistics
import sys
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from volume_acceleration import (stamp, cutoff_for, eligible, unique_rows, comparable,
                                 extract_features, same_identity, fresh_close, positive, number)

RULES = {
    "baseline": lambda r: True,
    "snapshot_2x": lambda r: r["snapshot_growth"] >= 2,
    "snapshot_3x": lambda r: r["snapshot_growth"] >= 3,
    "snapshot_4x": lambda r: r["snapshot_growth"] >= 4,
    "daily_2x": lambda r: r["daily_multiple"] >= 2,
    "quiet_expansion": lambda r: r["quiet_expansion"],
    "quiet_snapshot_2x": lambda r: r["quiet_expansion"] and r["snapshot_growth"] >= 2,
    "quiet_snapshot_3x": lambda r: r["quiet_expansion"] and r["snapshot_growth"] >= 3,
    "acu_like": lambda r: r["acu_like"],
    "acu_like_relaxed": lambda r: r["quiet_expansion"] and r["snapshot_growth"] >= 2
                    and r["archived_close_change"] <= 0 and r["weekly_change"] <= 0,
    "snapshot_3x_bullish": lambda r: r["snapshot_growth"] >= 3 and r["archived_close_change"] > 0,
    "snapshot_3x_bearish": lambda r: r["snapshot_growth"] >= 3 and r["archived_close_change"] < 0,
}
HORIZONS = ("report_day_overlap", "post_1d", "post_3d", "post_7d")
EXCLUDE_ID = "164180"  # ACU, hypothesis-generating example

def stat(values):
    v = [x for x in values if x is not None and math.isfinite(x)]
    def summarize(a):
        n=len(a)
        return {"n":n,"median":statistics.median(a) if n else None,
                "mean":statistics.fmean(a) if n else None,
                "up10":sum(x>=.1 for x in a),"down10":sum(x<=-.1 for x in a),
                "up20":sum(x>=.2 for x in a),"down20":sum(x<=-.2 for x in a),
                "up40":sum(x>=.4 for x in a),
                "absolute10_rate":sum(abs(x)>=.1 for x in a)/n if n else None}
    # Flag, do not silently drop, extreme prices/denomination changes.
    clean=[x for x in v if -.5 <= x <= 1]
    return {**summarize(v),"extreme_return_count":len(v)-len(clean),
            "bounded_sensitivity":summarize(clean)}

def outcomes(row, cid, cutoff, published, snapshots):
    def close(d):
        scan=snapshots.get(d)
        r=scan["rows"].get(cid) if scan else None
        return fresh_close(r,d) if r and eligible(r) and same_identity(row,r) else None
    def ret(a,b):
        return b/a-1 if a is not None and b is not None else None
    # Previous completed close -> report-day close overlaps observation/publication.
    # Never treat it as an executable return. Use publication UTC day close for entry.
    entry=close(published.date())
    return {"report_day_overlap":ret(fresh_close(row,cutoff),close(cutoff+timedelta(days=1))),
            **{f"post_{n}d":ret(entry,close(published.date()+timedelta(days=n))) for n in (1,3,7)}}

def build_events(scans):
    snapshots={}
    for scan in sorted(scans,key=lambda s:s["published"]):
        d=cutoff_for(scan["observed"])
        if scan["published"] < scan["observed"]:
            continue
        if scan["published"]-scan["observed"] > timedelta(days=1):
            continue
        snapshots.setdefault(d,scan)
    events,acu,counts=[],[],Counter()
    for d,s in sorted(snapshots.items()):
        p=snapshots.get(d-timedelta(days=1))
        if not p or not comparable(s["observed"],p["observed"]):
            counts["unpaired_days"]+=1
            continue
        counts["paired_days"]+=1
        for cid,row in s["rows"].items():
            if not eligible(row):
                continue
            counts["eligible_snapshot_rows"]+=1
            f=extract_features(row,p["rows"].get(cid),s["observed"],p["observed"])
            if f["snapshot_growth"] is None:
                continue
            counts["paired_snapshot_rows"]+=1
            for t in (2,3,4):
                counts[f"snapshot_{t}x"]+=f["snapshot_growth"]>=t
            cap=positive(row.get("market_cap"))
            if cap is None or any(f[k] is None for k in ("daily_multiple","previous_daily_multiple",
                "archived_close_change","weekly_change","daily_baseline_usd")):
                continue
            e={"id":cid,"symbol":row.get("symbol"),"name":row.get("name"),"cutoff":d.isoformat(),
               "source_commit":s["sha"],"prior_commit":p["sha"],"published":s["published"].isoformat(),
               "market_cap":cap,"spam_penalty":number(row.get("spam_penalty")),
               "data_status":row.get("data_status"),**f,**outcomes(row,cid,d,s["published"],snapshots)}
            (acu if cid==EXCLUDE_ID else events).append(e)
    return snapshots,events,acu,dict(counts)

def summarize(events, holdout_start):
    def subset_stats(rows):
        return {"signals":len(rows),"assets":len({r["id"] for r in rows}),
                "dates":len({r["cutoff"] for r in rows}),
                **{k:stat([r[k] for r in rows]) for k in HORIZONS}}
    # Same-date, rough market-cap and baseline-volume controls, exclude selected rule.
    def bucket(r):
        return (r["cutoff"],math.floor(math.log10(r["market_cap"])),
                math.floor(math.log10(r["daily_baseline_usd"])))
    result={}
    for name,rule in RULES.items():
        chosen=[r for r in events if rule(r)]
        controls=defaultdict(list)
        for r in events:
            if not rule(r):
                controls[bucket(r)].append(r)
        matched={}
        for k in HORIZONS:
            pairs=[]
            for r in chosen:
                a=[q[k] for q in controls[bucket(r)] if q[k] is not None and -.5<=q[k]<=1]
                if r[k] is not None and -.5<=r[k]<=1 and a:
                    pairs.append((r[k],a))
            matched[k]={"n":len(pairs),
                        "signal_absolute10_rate":statistics.fmean(abs(x)>=.1 for x,_ in pairs) if pairs else None,
                        "control_absolute10_rate":statistics.fmean(sum(abs(y)>=.1 for y in a)/len(a) for _,a in pairs) if pairs else None}
        result[name]={"all":subset_stats(chosen),
                      "earlier":subset_stats([r for r in chosen if r["cutoff"]<holdout_start]),
                      "later":subset_stats([r for r in chosen if r["cutoff"]>=holdout_start]),
                      "matched_bounded":matched}
    return result

def fetch_scans(repo, ref, max_scans):
    # REST fetch avoids a full checkout of very large historical report archives.
    # Token is sent only to GitHub's API. No user credentials or LunarCrush calls.
    import requests
    session=requests.Session()
    token=os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        session.headers["Authorization"]="Bearer "+token
    session.headers["X-GitHub-Api-Version"]="2022-11-28"
    api="https://api.github.com/repos/"+repo
    def get(path,**kw):
        response=session.get(api+path,timeout=90,**kw)
        response.raise_for_status()
        return response
    commits=[]
    page=1
    while len(commits)<max_scans:
        batch=get("/commits",params={"path":"reports/radar_candidates.csv","sha":ref,
                                    "per_page":min(100,max_scans-len(commits)),"page":page}).json()
        if not batch:
            break
        commits.extend(batch)
        if len(batch)<min(100,max_scans-len(commits)+len(batch)):
            break
        page+=1
    scans,errors=[],[]
    for c in commits[:max_scans]:
        sha=c["sha"]
        try:
            def raw(path):
                return get("/contents/"+quote(path,safe="/"),params={"ref":sha},
                           headers={"Accept":"application/vnd.github.raw+json"}).text
            coverage=json.loads(raw("reports/radar_coverage.json"))
            content=raw("reports/radar_candidates.csv")
            reader=csv.DictReader(io.StringIO(content))
            needed={"id","symbol","name","ranking_eligible","volume_24h_snapshot","latest_price_day","volume_spike_status"}
            if not needed.issubset(reader.fieldnames or []):
                raise ValueError("required columns unavailable")
            rows,dups=unique_rows(reader)
            scans.append({"sha":sha,"published":stamp(c["commit"]["committer"]["date"]),
                          "observed":stamp(coverage["as_of"]),"rows":rows,"duplicate_ids":dups})
        except Exception as e:
            errors.append({"sha":sha,"error":str(e)[:500]})
    return scans,errors

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo",default=os.environ.get("GITHUB_REPOSITORY","willjjonesjr-coder/lunarcrush-breakout-radar"))
    p.add_argument("--ref",required=True,help="Pinned source commit SHA")
    p.add_argument("--max-scans",type=int,default=90)
    p.add_argument("--output",type=Path,default=Path("volume_acceleration_backtest.json"))
    args=p.parse_args()
    if not 2<=args.max_scans<=180:
        p.error("max-scans must be 2..180")
    scans,errors=fetch_scans(args.repo,args.ref,args.max_scans)
    snapshots,events,acu,coverage=build_events(scans)
    dates=sorted({r["cutoff"] for r in events})
    if not dates:
        raise SystemExit("No eligible historical pairs; inspect archive access and fields")
    split=dates[max(0,len(dates)*2//3-1)]
    result={"source_ref":args.ref,"excluded_hypothesis_asset":EXCLUDE_ID,
            "scans_fetched":len(scans),"unique_cutoffs":len(snapshots),"coverage":coverage,
            "eligible_history_pairs":len(events),"assets":len({r["id"] for r in events}),
            "holdout_start":split,"errors":errors,
            "manifest":[{"cutoff":d.isoformat(),"sha":s["sha"],"observed":s["observed"].isoformat(),
                         "published":s["published"].isoformat(),"rows":len(s["rows"]),
                         "duplicate_ids":s["duplicate_ids"]} for d,s in sorted(snapshots.items())],
            "limitations":["Survivorship and changing history-budget coverage; missing outcomes excluded, not zero.",
                           "Report-day movement overlaps signal observation and publication.",
                           "Post-publication uses publication UTC date close, not actual fill.",
                           "Historical prices may be revised or misidentified; extreme-return sensitivity is not verification.",
                           "Repeated assets and dates are dependent; no causal or trading-edge claim.",
                           "No fees, slippage, or exchange identity validation of the whole LunarCrush sample."],
            "results":summarize(events,split),"acu_reference_only":acu}
    args.output.write_text(json.dumps(result,indent=2,allow_nan=False)+"\n")
    with args.output.with_suffix(".events.csv").open("w",newline="",encoding="utf-8") as f:
        w=csv.DictWriter(f,fieldnames=list(events[0]))
        w.writeheader()
        w.writerows(events)
    print("Archived volume research:",len(events),"historical pairs;",len(scans),"scans;",len(errors),"retrieval errors")
    for name,r in result["results"].items():
        print(name,r["all"]["signals"],r["all"]["post_1d"])
if __name__=="__main__":
    main()
