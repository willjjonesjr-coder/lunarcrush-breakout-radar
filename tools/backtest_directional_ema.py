"""Chronological price-only research; no API calls, orders or portfolio simulation."""
import argparse
import itertools
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from directional_ema import (PARAMETERS, EARLY, BENCHMARKS, assess, features,
                             verified_histories)


def observations(histories, weekly=True):
    frames = []
    for cid, h in histories.items():
        if cid in BENCHMARKS:
            continue
        f = features(h)
        f["coin_id"] = cid
        for days in (7, 14):
            f[f"forward{days}"] = (h.close.shift(-days) / h.close - 1).reindex(f.index)
        frames.append(f)
    if not frames:
        raise ValueError("no verified altcoin histories")
    all_rows = pd.concat(frames).sort_index()
    # Same weekly dates for every asset; 7d windows do not overlap for an asset.
    # Keep 14d windows as descriptive secondary results (overlap).
    if weekly:
        all_rows = all_rows[all_rows.index.dayofweek == 6]
    return all_rows.dropna(subset=["forward7", "forward14"])


def metrics(rows, side):
    sign = 1 if side == "BULLISH" else -1
    result = {"observations": len(rows), "assets": int(rows.coin_id.nunique()),
              "dates": int(rows.index.nunique())}
    for h in (7, 14):
        r = sign * rows[f"forward{h}"] * 100
        result.update({f"mean_{h}d_pct": round(float(r.mean()), 4) if len(r) else None,
                       f"median_{h}d_pct": round(float(r.median()), 4) if len(r) else None,
                       f"date_weighted_mean_{h}d_pct": round(float(r.groupby(level=0).mean().mean()), 4) if len(r) else None,
                       f"hit_{h}d_pct": round(float((r > 0).mean() * 100), 2) if len(r) else None})
    return result


def select_rows(rows, side, params):
    mask = [assess(r, {**PARAMETERS, side: params})[:2] in
            [(side, s) for s in EARLY] for _, r in rows.iterrows()]
    return rows.loc[mask]


def baseline(rows, side):
    """Fixed mature benchmark independent of calibrated thresholds."""
    sign = 1 if side == "BULLISH" else -1
    return rows[(sign * rows.gap50_100 > 0) &
                (sign * rows.gap100_200 > 0) &
                (sign * rows.center_distance >= .10) &
                (sign * rows.return5 > 0) &
                ((sign * rows.slope50 > 0) | (sign * rows.slope_change > 0))]


def comparison(candidate, bench, side):
    sign = 1 if side == "BULLISH" else -1
    # Compare contemporaneous date means, not different market regimes.
    a = sign * candidate.forward7.groupby(level=0).mean() * 100
    b = sign * bench.forward7.groupby(level=0).mean() * 100
    delta = (a - b).dropna()
    return {"matched_dates": len(delta),
            "mean_7d_lift_pp": round(float(delta.mean()), 4) if len(delta) else None}


def nonoverlap_events(rows):
    """First qualifying date per asset; wait 14 calendar days for next observation."""
    selected = []
    for _, group in rows.groupby("coin_id"):
        last = None
        for day, row in group.iterrows():
            if last is None or day - last >= pd.Timedelta(days=14):
                selected.append(row)
                last = day
    return pd.DataFrame(selected, columns=rows.columns).sort_index()


def backtest(root, cutoff):
    histories, blockers = verified_histories(root, cutoff)
    rows = observations(histories)
    dates = rows.index.unique().sort_values()
    if len(dates) < 12:
        raise ValueError("insufficient weekly dates for chronological holdout")
    split = dates[int(len(dates) * .6)]
    # Purge training observations whose 14d labels touch the holdout.
    train = rows[rows.index + pd.Timedelta(days=14) < split]
    test = rows[rows.index >= split]
    result = {"cutoff": cutoff.isoformat(), "verified_histories": len(histories),
              "archive_failures": blockers, "excluded_benchmarks": sorted(BENCHMARKS),
              "altcoin_histories": len(set(histories) - BENCHMARKS),
              "warmup_bars": 300, "training_observations": len(train),
              "holdout_observations": len(test), "train_first": str(train.index.min().date()),
              "train_last": str(train.index.max().date()), "holdout_first": str(test.index.min().date()),
              "holdout_last": str(test.index.max().date()),
              "method": "Sunday closes; 7/14 calendar day close-to-close signed returns; chronological 60/40 split with 14d purge; 14d windows overlap; price-only, current verified universe, no costs",
              "selection": "maximize training same-date 7d lift vs mature benchmark (at least 20 observations, 8 distinct assets, 5 matched dates); holdout never used for threshold selection",
              "directions": {}}
    daily = observations(histories, weekly=False)
    daily_train = daily[daily.index + pd.Timedelta(days=14) < split]
    daily_test = daily[daily.index >= split]
    result["sensitivity_method"] = ("Exploratory fixed-default daily event sensitivity: first qualifying "
        "date, 14-day cooldown per asset and direction within each split; no threshold optimization.")
    for side in PARAMETERS:
        btrain, btest = baseline(train, side), baseline(test, side)
        grid = []
        for width, proximity, cross in itertools.product((.02, .05, .08), (.03, .05, .08), (5, 10)):
            p = {"width": width, "proximity": proximity, "cross_days": cross}
            candidate = select_rows(train, side, p)
            m = metrics(candidate, side)
            cmp = comparison(candidate, btrain, side)
            grid.append({"parameters": p, **m, **cmp})
        eligible = [r for r in grid if r["observations"] >= 20 and r["assets"] >= 8
                    and r["matched_dates"] >= 5 and r["mean_7d_lift_pp"] is not None]
        best = max(eligible, key=lambda r: (r["mean_7d_lift_pp"], r["observations"])) if eligible else None
        selected = best["parameters"] if best else PARAMETERS[side]
        ctr, cte = select_rows(train, side, selected), select_rows(test, side, selected)
        fixed = select_rows(test, side, PARAMETERS[side])
        result["directions"][side] = {"selected": selected,
            "calibration_status": "TRAIN_SELECTED" if best else "INSUFFICIENT_TRAINING_SUPPORT_DEFAULT",
            "train": metrics(ctr, side), "train_mature": metrics(btrain, side),
            "train_matched_comparison": comparison(ctr, btrain, side),
            "holdout": metrics(cte, side), "holdout_mature": metrics(btest, side),
            "holdout_matched_comparison": comparison(cte, btest, side),
            "holdout_fixed_default": metrics(fixed, side),
            "training_grid": grid,
            "daily_event_sensitivity": {
                "train": metrics(nonoverlap_events(select_rows(daily_train, side, PARAMETERS[side])), side),
                "train_mature": metrics(nonoverlap_events(baseline(daily_train, side)), side),
                "holdout": metrics(nonoverlap_events(select_rows(daily_test, side, PARAMETERS[side])), side),
                "holdout_mature": metrics(nonoverlap_events(baseline(daily_test, side)), side)}}
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--root", type=Path, default=Path("."))
    p.add_argument("--cutoff", type=date.fromisoformat,
                   default=datetime.now(timezone.utc).date() - timedelta(days=1))
    p.add_argument("--output", type=Path, default=Path("directional_ema_backtest.json"))
    a = p.parse_args()
    result = backtest(a.root, a.cutoff)
    a.output.parent.mkdir(parents=True, exist_ok=True)
    a.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    print(json.dumps({**result, "directions": {s:{k:v for k,v in d.items() if k != "training_grid"}
                   for s,d in result["directions"].items()}}, indent=2))
