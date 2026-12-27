"""Research-only, bidirectional EMA ranking. No API calls or alert delivery.

Legacy bullish breakout_score and confirmation gates remain untouched.
All fractions used internally; explicit *_pct fields are percentage points.
"""
import argparse
import csv
import json
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from refresh_ema_prices import valid_ohlcv

WARMUP = 300
LOOKBACK = 10
PARAMETERS = {"BULLISH": {"width": .05, "proximity": .05, "cross_days": 10},
              "BEARISH": {"width": .05, "proximity": .05, "cross_days": 10}}
EARLY = {"FRESH_CROSS", "APPROACHING_CONVERGENCE"}
BENCHMARKS = {"1", "2"}


def verified_histories(root, cutoff):
    """Validate exact ID, pair, exchange, daily UTC time, OHLCV and uniqueness.

    Require a fresh contiguous archive through cutoff. Reject entire archive if
    provenance or candles are malformed; never infer identity from a ticker.
    """
    root = Path(root)
    mapping = json.loads((root / "config/symbol_map.json").read_text())
    with (root / "reports/backfill_inventory.csv").open(newline="") as f:
        inventory = list(csv.DictReader(f))
    counts = Counter(r["coin_id"] for r in inventory)
    records = {r["coin_id"]: r for r in inventory}
    histories, blockers = {}, {}
    for cid, m in mapping.items():
        r = records.get(cid, {})
        try:
            if (counts[cid] != 1 or r.get("exchange") != m["exchange"]
                or r.get("pair") != m["pair"] or r.get("status") not in ("ok", "partial")
                or r.get("gaps_detected") != "0"):
                raise ValueError("unverified or duplicate inventory mapping")
            with (root / "data_price" / f"{cid}.csv").open(newline="") as f:
                candles = list(csv.DictReader(f))
            days = [valid_ohlcv(row, m["pair"], m["exchange"]) for row in candles]
            if len(set(days)) != len(days):
                raise ValueError("duplicate UTC daily candle")
            if any(d > cutoff for d in days):
                raise ValueError("partial/future candle")
            frame = pd.DataFrame({"close": [float(r["close"]) for r in candles],
                                  "volume": [float(r["volume"]) for r in candles]},
                                 index=pd.DatetimeIndex(days)).sort_index()
            if len(frame) < WARMUP + LOOKBACK or frame.index[-1].date() != cutoff:
                raise ValueError("stale or fewer than 310 completed daily bars")
            if not (frame.index.to_series().diff().iloc[1:] == pd.Timedelta(days=1)).all():
                raise ValueError("gapped daily price archive")
            histories[cid] = frame
        except (KeyError, ValueError, OSError, TypeError, csv.Error) as exc:
            blockers[cid] = str(exc)
    return histories, blockers


def rolling_ema(close, span):
    """Exactly the last 300 observations, seeded at the first close, as legacy."""
    a = 2 / (span + 1)
    w = a * (1 - a) ** np.arange(WARMUP)
    w[-1] = (1 - a) ** (WARMUP - 1)
    values = np.full(len(close), np.nan)
    if len(close) >= WARMUP:
        values[WARMUP-1:] = np.convolve(close.to_numpy(), w, mode="valid")
    return pd.Series(values, index=close.index)


def features(history):
    """Causal features only. Caller supplies validated contiguous daily history."""
    close = history.close
    f = pd.DataFrame({"close": close}, index=history.index)
    for span in (50, 100, 200):
        f[f"ema{span}"] = rolling_ema(close, span)
    es = f[["ema50", "ema100", "ema200"]]
    center = es.mean(axis=1, skipna=False)
    spread = es.max(axis=1, skipna=False) - es.min(axis=1, skipna=False)
    f["width"] = spread / center
    f["width_price"] = spread / close
    f["width_change"] = f.width - f.width.shift(7)
    f["center_distance"] = close / center - 1
    f["approach"] = f.center_distance.abs() < f.center_distance.shift(5).abs()
    for span in (50, 100, 200):
        e = f[f"ema{span}"]
        f[f"distance{span}"] = close / e - 1
        f[f"slope{span}"] = e / e.shift(5) - 1
    f["gap50_100"] = (f.ema50 - f.ema100) / f.ema100
    f["gap100_200"] = (f.ema100 - f.ema200) / f.ema200
    f["inside"] = close.between(es.min(axis=1, skipna=False), es.max(axis=1, skipna=False))
    f["return5"] = close / close.shift(5) - 1
    f["slope_change"] = f.slope50 - f.slope50.shift(5)
    # A cross requires both observed sides of a boundary. No forecasted crosses.
    for name, gap in (("50_100", f.gap50_100), ("100_200", f.gap100_200),
                      ("price50", f.distance50)):
        for direction, sign in (("BULLISH", 1), ("BEARISH", -1)):
            g = sign * gap
            event = (g.shift(1) <= 0) & (g > 0)
            positions = pd.Series(np.arange(len(f)), index=f.index)
            f[f"{direction}_{name}_age"] = positions - positions.where(event).ffill()
    baseline = history.volume.shift(1).rolling(7, min_periods=7).mean()
    f["volume_multiple"] = history.volume / baseline.where(baseline > 0)
    return f.iloc[WARMUP + LOOKBACK - 1:].copy()


def assess(row, parameters=PARAMETERS):
    """Rank research priority independently from trend alignment and legacy score."""
    # Price movement and EMA slope or slope improvement must agree. A compressed
    # but directionless cluster is explicitly MIXED (not bearish or bullish).
    d = 1 if row.return5 > 0 else -1 if row.return5 < 0 else 0
    if not d or not (d * row.slope50 > 0 or d * row.slope_change > 0):
        return ("MIXED", "NEUTRAL", 0.0, None, None)
    side = "BULLISH" if d == 1 else "BEARISH"
    p = parameters[side]
    width, proximity = p["width"], p["proximity"]
    ages = {k: row[f"{side}_{k}_age"] for k in ("50_100", "100_200", "price50")
            if np.isfinite(row[f"{side}_{k}_age"])
            and row[f"{side}_{k}_age"] <= p["cross_days"]}
    # If price no longer sits on the crossed side, the cross is not fresh support.
    gaps = {"50_100": row.gap50_100, "100_200": row.gap100_200, "price50": row.distance50}
    ages = {k: v for k, v in ages.items() if d * gaps[k] > 0}
    cross = min(ages, key=ages.get) if ages else None
    aligned = d * row.gap50_100 > 0 and d * row.gap100_200 > 0
    near = abs(row.center_distance) <= proximity
    compressed = row.width <= width
    shrinking = row.width_change < 0
    quality = (1 - min(1, row.width / width) + 1 - min(1, abs(row.center_distance) / proximity)) / 2
    if near and compressed and cross:
        stage, score = "FRESH_CROSS", 85 + 15 * quality
    elif near and compressed and shrinking and (row.approach or row.inside):
        stage, score = "APPROACHING_CONVERGENCE", 75 + 9 * quality
    elif near and compressed:
        stage, score = "COMPRESSED_WATCH", 55 + 14 * quality
    elif aligned and near:
        stage, score = "ALIGNED_NEAR", 40 + 9 * quality
    elif aligned and not near and d * row.center_distance > 0:
        stage, score = "ALIGNED_EXTENDED", 15.0
    else:
        stage, score = "OTHER_DIRECTIONAL", 30 + 9 * quality
    return side, stage, round(score, 2), cross, int(ages[cross]) if cross else None


def finite(x):
    try:
        x = float(x)
        return x if np.isfinite(x) else None
    except (ValueError, TypeError):
        return None


def live_fields(row, history, parameters, cutoff):
    f = features(history).iloc[-1]
    side, stage, priority, cross, age = assess(f, parameters)
    sign = {"BULLISH": 1, "BEARISH": -1}.get(side, 0)
    def pct(k):
        return round(float(f[k]) * 100, 6)
    # Independent evidence is deliberately separate from EMA ranking. Social
    # fields must be current; spikes alone never assign direction.
    sent = finite(row.get("sentiment_change"))
    volume = finite(row.get("volume_spike_multiple"))
    current_social = str(row.get("latest_price_day", ""))[:10] == cutoff.isoformat()
    spam = finite(row.get("spam_penalty"))
    liquidity = finite(row.get("volume_24h_snapshot"))
    support, conflict, cautions = [], [], []
    if sign and current_social:
        if sent is not None and sign * sent > 0:
            support.append("sentiment agrees")
        elif sent is not None and sign * sent < 0:
            conflict.append("sentiment opposes")
        if volume is not None and volume >= 2 and row.get("volume_spike_status") == "VALID":
            support.append("reported volume >=2x with directional price move")
    exchange_volume = finite(f.volume_multiple)
    if sign and exchange_volume is not None and exchange_volume >= 2:
        support.append("exchange volume >=2x with directional price move")
    if not current_social or row.get("data_status") != "COMPLETE":
        cautions.append("incomplete or stale social/market history")
    if sent is None:
        cautions.append("sentiment missing")
    if spam is None or spam > 5:
        cautions.append("spam missing or elevated")
    if liquidity is None or liquidity < 5_000_000:
        cautions.append("liquidity proxy missing or below $5m")
    if not support:
        cautions.append("no independent corroboration")
    if conflict:
        cautions.append("conflicting directional evidence")
    return {
        "directional_ema_status": "VERIFIED EXCHANGE RESEARCH", "directional_side": side,
        "directional_stage": stage, "directional_priority": priority,
        "directional_alignment": ("BULLISH" if f.gap50_100 > 0 and f.gap100_200 > 0
                                  else "BEARISH" if f.gap50_100 < 0 and f.gap100_200 < 0 else "MIXED"),
        "directional_cutoff": cutoff.isoformat(), "directional_price": float(f.close),
        **{f"directional_ema{s}": float(f[f"ema{s}"]) for s in (50,100,200)},
        **{f"directional_distance{s}_pct": pct(f"distance{s}") for s in (50,100,200)},
        **{f"directional_slope{s}_5d_pct": pct(f"slope{s}") for s in (50,100,200)},
        "directional_cluster_width_pct": pct("width_price"),
        "directional_cluster_center_width_pct": pct("width"),
        "directional_width_change_7d_pp": pct("width_change"),
        "directional_center_distance_pct": pct("center_distance"),
        "directional_gap50_100_pct": pct("gap50_100"),
        "directional_gap100_200_pct": pct("gap100_200"),
        "directional_cross": cross, "directional_cross_age_days": age,
        "directional_exchange_volume_multiple": exchange_volume,
        "directional_support": "; ".join(support),
        "directional_conflict": "; ".join(conflict),
        "directional_cautions": "; ".join(cautions),
        "directional_review": "MULTI-SIGNAL RESEARCH" if stage in EARLY and not cautions else "RESEARCH ONLY",
    }


def rank_report(root, cutoff, parameters=PARAMETERS):
    root = Path(root)
    histories, blockers = verified_histories(root, cutoff)
    reports = root / "reports"
    path = reports / "breakout_radar.json"
    rows = json.loads(path.read_text())
    if len({str(r["id"]) for r in rows}) != len(rows):
        raise ValueError("duplicate radar IDs")
    result = []
    for row in rows:
        cid = str(row["id"])
        row = {k:v for k,v in row.items() if not k.startswith("directional_")}
        if cid in histories:
            fields = live_fields(row, histories[cid], parameters, cutoff)
        else:
            fields = {"directional_ema_status": "UNAVAILABLE",
                      "directional_side": "UNKNOWN", "directional_stage": "NOT_EVALUATED",
                      "directional_priority": None,
                      "directional_cautions": blockers.get(cid, "no verified exchange history")}
        result.append({**row, **fields})
    # Separate within-direction research ranks; unknown/mixed results are unranked.
    for side in PARAMETERS:
        ordered = sorted((r for r in result if r["directional_side"] == side),
                         key=lambda r: (-r["directional_priority"], str(r["id"])))
        for n, row in enumerate(ordered, 1):
            row["directional_rank"] = n
    # Preserve legacy order and CSV fields/values. Check matching IDs before writes.
    csv_path = reports / "breakout_radar.csv"
    with csv_path.open(newline="") as f:
        reader = csv.DictReader(f)
        original = list(reader)
        fields = [k for k in reader.fieldnames if not k.startswith("directional_")]
    by_id = {str(r["id"]): {k:v for k,v in r.items() if k.startswith("directional_")}
             for r in result}
    if len(original) != len(by_id) or {r["id"] for r in original} != set(by_id):
        raise ValueError("radar CSV/JSON IDs disagree")
    additions = list(dict.fromkeys(k for r in by_id.values() for k in r))
    path.write_text(json.dumps(result, allow_nan=False) + "\n")
    with csv_path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields + additions)
        writer.writeheader()
        for row in original:
            writer.writerow({**{k:row[k] for k in fields}, **by_id[row["id"]]})
    frame = pd.DataFrame(result)
    columns = ["id", "symbol", "name", "breakout_score", "data_status"] + [
        c for c in frame if c.startswith("directional_")]
    ranked = frame[columns].sort_values(["directional_side", "directional_priority", "id"],
                                        ascending=[True, False, True], na_position="last")
    ranked.to_csv(reports / "directional_ema_radar.csv", index=False)
    (reports / "directional_ema_radar.json").write_text(ranked.to_json(orient="records", indent=2) + "\n")
    metadata = {"cutoff": cutoff.isoformat(), "calibration": "EXPERIMENTAL RESEARCH DEFAULTS",
                "parameters": parameters, "verified_exchange_histories": len(histories),
                "analyzed_radar_rows": len(result),
                "evaluated_radar_rows": int(frame.directional_priority.notna().sum()),
                "stage_counts": frame.directional_stage.value_counts().to_dict(),
                "archive_blockers": blockers, "legacy_score_unchanged": True,
                "alert_policy": "Research only; no alerts sent by scoring module."}
    (reports / "directional_ema_coverage.json").write_text(json.dumps(metadata, indent=2) + "\n")
    print("Directional research:", metadata["stage_counts"])
    return ranked


def load_parameters(path):
    data = json.loads(Path(path).read_text())
    for side in PARAMETERS:
        p = data[side]
        if not (0 < p["width"] <= .25 and 0 < p["proximity"] <= .25
                and isinstance(p["cross_days"], int) and 1 <= p["cross_days"] <= LOOKBACK):
            raise ValueError("invalid directional EMA parameters")
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--cutoff", type=date.fromisoformat,
                        default=datetime.now(timezone.utc).date() - timedelta(days=1))
    parser.add_argument("--parameters", type=Path, default=Path("config/directional_ema.json"))
    args = parser.parse_args()
    rank_report(args.root, args.cutoff, load_parameters(args.parameters))
