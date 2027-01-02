# Volume acceleration research

**Experimental, research only.** A parallel path to directional EMA convergence. Neither replaces existing breakout scoring, confirmation gates, asset-type exclusions or alert rules. No notifications, trades or new LunarCrush requests.

## Live reports

The nightly scanner produces:
- `reports/volume_acceleration_radar.csv`: all eligible snapshot assets, ranked by transparent ordinal activity tiers. Includes prior/current volume, dollar change, current and prior completed-day volume multiples, close changes, range evidence, independent evidence and cautions.
- `reports/volume_acceleration_radar.json`: up to 50 research watches each for bullish, bearish and unresolved direction.
- `reports/volume_acceleration_coverage.json`: data availability, duplicate IDs, comparability, stage counts and calibration disclaimer.

Compare scanner observation timestamps (`radar_coverage.json:as_of`) to the preceding UTC day's archived scan only if 12–36 hours apart with consecutive completed UTC days. A same-day rerun does not become the prior day's baseline. Ratios remain missing for zero/invalid denominators, absent rows, changed ID/name/ticker association, or non-comparable scans. Exclude duplicate IDs; flag shared tickers. Market cap and reported volume are reference context, not evidence of actual order-book liquidity.

Separate snapshot-growth tiers (2x, 3x, 4x) and completed-day volume tiers (2x, 5x, 10x, 20x). Quiet-to-expanding volume: previous multiple <=1 and current 1.25–<2. ACU-like watch: additionally snapshot growth >=3x and nonpositive daily and weekly returns. These are exploratory classifications selected from the case study, not fitted probabilities. Absolute dollar changes and small baseline denominators are visible. Full-snapshot volume activity alone cannot assign direction. Directional research requires a valid completed seven-day closing range break and distinct corroborating reported volume or sentiment evidence; flag disagreement, missing/stale history, spam and liquidity. Verified exchange-price corroboration uses current directional EMA output, exact cutoff, and 2% price tolerance, with exchange-volume multiple only if corroborated. Missing verified history is not inferred. Directional research remains provisional even when corroborated. Unresolved watches are not bullish signals.

## Historical research

Workflow: **Volume acceleration research backtest**. Automatically runs read-only archive replay and unit tests on PRs; manual runs default to 90 report commits and optionally the exchange pilot. No production changes, data commits, or new LunarCrush requests from backtesting.

Archive replay fetches immutable report commits with the GitHub API, uses each scan's published observation timestamp, and retains the first available scan for each cutoff. Features use only current and prior snapshots. ACU (ID 164180) is excluded from the comparison sample. Return from cutoff close to report-day close is explicitly overlapping/descriptive. Conservative outcomes are publication-day UTC close to 1/3/7 later closes, not execution-time prices. Missing outcomes remain unavailable. Test full eligible matched snapshots for coverage, and a common historical-feature subset for rule comparisons. Report sample sizes, median and mean, positive/negative 10% and 20% tails, large-return anomaly counts, bounded sensitivity, date/cap/volume matched controls and earlier/later calendar subsets. No parameter fitting. Repeated coins/dates and overlapping horizons are dependent; the calendar split is descriptive rather than an independent holdout. Stored history revisions and changes in coverage or identity can bias results. Do not infer trade profitability.

The optional 4-hour pilot fetches public OHLCV for explicitly mapped and verified assets only; validate freshness, UTC alignment, contiguity, OHLCV and agreement with the stored daily series. No ticker-based matching. Compare rolling 24h exchange quote-turnover proxy (close × base volume) against preceding non-overlapping day and seven-day average. Evaluate at completed 4h bars, conservative next-4h-close entry, subsequent 24/72/168h returns and 24h event cooldown. Report failures and realized coverage. ACU is a hypothesis example, not a verified exchange mapping. Public exchange retention limits history; no promise of multiple full market cycles.

Artifacts: `volume_acceleration_backtest.json`, `volume_acceleration_backtest.events.csv`, research dry-run files, and (optional) `volume_intraday_backtest.json`. Inspect sample size, anomaly sensitivity, control matching, and missing coverage before further calibration. New thresholds must not alter alert policy until validated.

## Case study

December 29, 2026 completed-day ACU signals (published Dec 30): prior/current daily multiples ~0.83/1.47, snapshot volume ~4.03x vs previous scan, daily/weekly returns negative, spam penalty 8.57/10. The next completed close rose ~40.46%, but the snapshot may have captured early breakout activity. Preliminary December 4–January 1 analysis found larger price moves after volume acceleration, not a proven directional edge. Strict ACU-like matches were rare. Do not optimize a strategy around one exceptional asset.

See [news and catalyst research](catalyst_research.md) for the balanced research queue and evidence method.
