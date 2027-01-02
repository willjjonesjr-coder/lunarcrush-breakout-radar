# Volume-spike news and catalyst research

The purpose is to explain unusual activity without treating news sentiment or volume alone as a trade signal. News polarity, technical direction and subsequent price reaction are independent observations.

## Nightly GitHub output

After volume acceleration research, `catalyst_research.py` builds a research queue using the current scan timestamp and completed UTC cutoff. It selects up to five existing volume watches in each of BULLISH, BEARISH and UNRESOLVED research directions, in their existing rank order. Exceptional activity, elevated activity and quiet-to-expanding volume watches are eligible. No new volume thresholds or score adjustments are introduced. In addition to the queue, the monitoring researcher should check **all credible directional alert finalists**, including EMA convergence candidates without volume watches.

- `reports/catalyst_research_queue.json`: coverage and candidate records.
- `reports/catalyst_research_queue.csv`: same candidates for review.
- `reports/catalyst_research_coverage.json`: source time, counts, status and limitations.

The queue retains the asset ID/full name/ticker, volume multiples, price evidence, EMA availability and cautions. Freshness against the current radar scan, unique asset IDs and direction ranks, and source row coverage are checked. Invalid input removes stale queue files and writes FAILED coverage; a valid empty queue is AVAILABLE with zero candidates. Ticker collision or existing identity cautions require identity review. Unknown fields remain null.

**GitHub does not fetch news, use an external news API, or label an asset as having no news.** Every generated record is PENDING_RESEARCH, with UNKNOWN polarity until independently researched. The scheduled Altcoin Directional Signal Watch performs source research and reports findings separately; it does not commit news or change the repository. This keeps the existing LunarCrush request budget and production scores, gates and schedule intact. PR checks and manual dry-runs are read-only and need no new credentials.

## Research method

1. Match the exact project, official domain, chain/contract when applicable and full name; do not search or match by ticker alone. If identity is unresolved, flag it rather than attributing unrelated stories.
2. Search the seven days before the scan observation, with emphasis on the last 48 hours. Compare to actual completed daily UTC interval and estimated last-24h snapshot interval, and the previous observation if available. Rolling snapshot estimates may be cached; neither metric tells exact onset of activity. If fresh context appeared after observation, separate it as retrospective only. Check publication year, source timestamp, event date and original announcement.
3. Prefer official project, exchange and governance announcements, primary security disclosures and reputable independent reporting. Seek independent confirmation; syndicated copies are not independent. Consider launches, upgrades, listings, delistings, adoption, partnerships, security incidents, outages, governance/regulation, unlocks/supply and verified flows. Generic market stories, social hype and price-only recap articles do not establish an asset-specific cause.
4. Summarize relevant positive and negative developments and links. Report material counterevidence. Do not claim causality solely from timestamp proximity or price agreement.

## Evidence fields for the monitoring researcher

| Field | Values / interpretation |
| --- | --- |
| research_status | PENDING_RESEARCH; RESEARCHED_WITH_CATALYST; NO_MATERIAL_CATALYST_FOUND (adequate search); RESEARCH_INCOMPLETE (identity/access insufficient) |
| news_polarity | POSITIVE, NEGATIVE, MIXED, UNKNOWN |
| materiality | 1 minor to 5 major; null if insufficient evidence |
| reliability | HIGH (credible primary evidence or genuinely independent corroboration), MODERATE (credible report with gaps), LOW (unconfirmed/speculative); null if unavailable |
| event_type | E.g. security, listing, network/upgrade, adoption, governance, supply/unlock, regulation, flows |
| publication_time_utc | Original publication timestamp if known; otherwise null, note date and timing uncertainty |
| timing | PRE_WINDOW, WITHIN_WINDOW, POST_OBSERVATION, UNKNOWN. State whether using the completed-day or rolling snapshot window; timing within the window is not proof that the news preceded the actual volume surge. |
| confirmation_status | CONFIRMED, REPORTED, SPECULATIVE; null if unresolved |
| source_urls / summary | Direct links, dated factual description, counterevidence and uncertainty. Provide separate records in the research report when multiple catalysts differ. |
| price_reaction | CONSISTENT, CONFLICTING, UNRESOLVED; note observed price action and interval. News polarity is not a price forecast. |

The queue's blank evidence columns are a handoff, not validated evidence. A reported positive catalyst with falling prices may reflect sell-the-news, larger market weakness, competing news, or other causes. A negative catalyst with rising prices may be priced in or indicate capitulation/reversal; report disagreement and avoid unsupported narratives. Unknown news is not proof of manipulation.

Do not change technical rank or use news alone as a confirmation/notification gate. Existing liquidity, spam, identity and data quality flags remain. For backtests, collect point-in-time source snapshots and independently sourced publication times and only classify information demonstrably available at each historical cutoff; post-observation, date-only uncertain and revised stories must not become prior signals. No historical news performance is asserted here.

