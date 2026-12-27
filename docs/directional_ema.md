# Bidirectional EMA convergence research

## Production integration

After the existing verified exchange-price refresh and legacy technical confirmation,
the nightly workflow runs `directional_ema.py`. It adds direction, stage, within-side
rank, an experimental research priority (0–100), observed crossover age, slopes,
price distances, cluster compression, corroboration and caution fields. The existing
bullish `breakout_score`, confirmation labels, ordering and production alert rules
are not changed. The sortable HTML and nightly archive/artifact include the new
fields and separate research report:

- `reports/directional_ema_radar.csv`, `reports/directional_ema_radar.json`
- `reports/directional_ema_coverage.json`

The score is research priority, not estimated probability, a buy/sell instruction,
or a bearish inversion of the legacy bullish score. It does not send alerts. A
strong but already extended trend receives low new-setup priority and remains
visible. Unavailable history is explicitly UNKNOWN and null, not a neutral zero.

## Technical rules

- Exact reviewed coin ID/exchange/pair, matching unique inventory, valid OHLCV,
  contiguous and current completed UTC daily candles. No guessed symbols,
  provisional histories used as verified, or synthetic/partial price candles.
- Daily EMA50/100/200 computed over the last 300 closes, seeded at the earliest
  close, matching the legacy EMA calculation. At least 310 bars allow lagged
  slope/compression evidence. Recompute at each historical date; no future input.
- Direction is a 5-day close move plus same-direction EMA50 slope or improvement
  in slope. Convergence alone does not assign direction. The current full EMA
  alignment is separately reported.
- Relative cluster width = (highest EMA − lowest EMA) / mean of the three EMAs.
  Also report price-normalized cluster width, both signed pair gaps, distance
  from each EMA, signed five-day EMA slopes and seven-day change in center-normalized
  width. Internally numbers are fractions; *_pct output fields multiply by 100,
  and width change is in percentage points.
- A recent crossover of EMA50/100, EMA100/200, or price/EMA50 must have been
  observed and remain on its crossed side. The configured recent interval is
  10 days. A near compressed cluster plus a fresh cross is highest priority;
  a shrinking cluster and approaching/inside price is next.
- Current experimental defaults are 5% cluster width and 5% center distance,
  separately configurable by direction in `config/directional_ema.json`.
  They are not validated thresholds or universal trade signals.
- Stage bands: fresh cross 85–100, approaching convergence 75–84, compressed
  watch 55–69, aligned near 40–49, other directional 30–39, aligned extended
  15, neutral 0, unknown null. Within a stage, tighter/nearer ranks higher.
- Independent confirmation is separate: current sentiment, reported or exchange
  volume corroboration (two volume sources are not two independent pillars),
  conflicting sentiment, incomplete history, spam and liquidity cautions.
  Only early-stage observations with corroboration and no listed cautions carry
  MULTI-SIGNAL RESEARCH. No alert delivery or trading confirmation is implied.

## Historical backtest: 2026-12-26

Source: repository snapshot `8f6ee265b7784846fbca988b2dadb2cfb50ca12d`, 47 validated
exchange price archives through Dec 26 (45 altcoins after excluding BTC/ETH).
45 assets × weekly non-overlapping 7-day observation schedule: 585 train, 450
holdout rows before signal filtering. Training Jun 21–Sep 13; holdout Oct 4–Dec 6.
Training 14-day outcomes are strictly before holdout starts.

Grid: cluster width 2/5/8%, proximity 3/5/8%, cross 5/10 days (18 combinations
per direction). Pre-specified selection criterion: mean same-date directional
7d lift over fully aligned assets at least 10% away from the cluster in trend
direction; require >=20 training signals, >=8 assets and >=5 matched dates.
No combination met support criteria (max 13 bullish / 18 bearish training
observations). Do not optimize threshold with holdout; retain the defaults.

Directional return is positive when price moves in the predicted direction
(for bearish setups, the negative of spot price return). It is not a short
strategy return or implementable P&L. No transaction fees, borrow, slippage,
liquidation, or position assumptions.

| Holdout weekly | Signals | Mean signed 7d | 7d directional hit | Mean signed 14d | 14d hit |
|---|---:|---:|---:|---:|---:|
| Bullish convergence | 3 | +2.43% | 33.33% | -3.45% | 0% |
| Bullish extended alignment | 32 | -7.73% | 21.88% | -16.68% | 6.25% |
| Bearish convergence | 16 | +6.62% | 93.75% | +11.26% | 100% |
| Bearish extended alignment | 115 | +4.95% | 78.26% | +9.86% | 83.48% |

Same-date weekly 7d lift: bullish +4.81 percentage points on 2 dates;
bearish +1.70 on 4 dates. Insufficient evidence for a calibrated advantage.

Exploratory sensitivity removes Sunday-only sampling: first qualifying daily
event and 14-day cooldown per asset/direction and split, fixed defaults.

| Holdout daily event | Signals | Mean signed 7d | 7d hit | Mean signed 14d | 14d hit |
|---|---:|---:|---:|---:|---:|
| Bullish convergence | 13 | -4.06% | 15.38% | -9.85% | 7.69% |
| Bullish extended alignment | 44 | -6.07% | 22.73% | -12.96% | 9.09% |
| Bearish convergence | 20 | +4.73% | 95.00% | +10.26% | 100% |
| Bearish extended alignment | 84 | +4.73% | 71.43% | +10.14% | 85.71% |

Bullish results are weak and sensitive to sampling. Bearish results show
promising directional hit rates in this holdout, but essentially identical
7-day mean return under event sampling, and negative training return. This
is a short, regime-dependent, retrospective price-only sample of the current
verified (surviving) universe, with correlated assets; no claims of
out-of-sample profitability or statistical significance. Fourteen-day weekly
returns overlap. No historical LunarCrush social/sentiment or identity-as-of
data were available for this backtest; the multi-signal alert model is not tested.

Actual December 26 production-report dry run: 43 of 300 rows evaluated, 257
unknown, no fresh cross or approaching-convergence entry at this cutoff.
All 300 legacy CSV and JSON rows/values unchanged. FIL evaluated as bearish
aligned extended (price ~31.47% below cluster center), not an early setup.

Reproduce with:
```bash
python -m unittest discover -s tests -p test_directional_ema.py -v
python tools/backtest_directional_ema.py --cutoff 2026-12-26 --output directional_ema_backtest.json
```

Full grid and split metrics: [backtests/directional_ema_2026-12-26.json](backtests/directional_ema_2026-12-26.json).
A read-only GitHub Actions workflow can repeat this test against committed archives.
Expand verified price histories across different market cycles before using any
thresholds for production alert gating; use a new untouched holdout in the next
calibration. Keep missing histories visible and separate from scored candidates.
