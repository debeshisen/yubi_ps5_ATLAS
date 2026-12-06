# Phase 7A Data Acquisition Report

**Review date:** 5 December 2026  
**Status:** Phase 7A implementation is operational; Phase 7A completion is blocked on adequate licensed equity/benchmark coverage. Phase 7B has not started.

## Acquired and validated

- Official AMFI `NAVAll.txt` endpoint, acquired 5 December 2026 and stored at `data/raw/amfi/NAVAll-2026-12-05.txt`.
- File size: 1,534,900 bytes. SHA-256: `367dd9bb85e8ba9673e7993ecdecac3f08128d3a51a7966b3b6677ddcd1b278b`.
- The actual semicolon-delimited schema was inspected: scheme code, payout/growth ISIN, reinvestment ISIN, scheme name, plan, option, NAV, date.
- Import retained 14,093 dated records across schemes. It excluded 399 records: 158 records dated after the 5 December retrieval date and 241 rows with non-positive NAV values. Exclusion details are in `data/manifests/exclusions-amfi.jsonl`.
- Each retained scheme has a single latest NAV observation in this downloaded report. Global date coverage spans 17 February 2012 to 5 December 2026 because different schemes have different last NAV dates; this is not continuous history. Zero instruments meet 504 distinct sessions.
- NAV is exact Decimal INR per scheme unit. The source has no row-level publication timestamp; availability is conservatively inferred as 23:59 Asia/Kolkata on the NAV date and included in provenance. This prevents same-day pre-publication queries from seeing the NAV.
- The source does not provide a blanket redistribution grant. The file is retained locally for project validation; redistribution rights are not assumed.

Detailed machine-readable record: `data/manifests/amfi-367dd9bb85e8ba96.json`.

## Sources and access findings

- NSE publishes a CM-UDiFF final bhavcopy format and documents historical/EOD product access through subscription and data-use terms. No licensed NSE file was acquired. See [NSE All Reports](https://www.nseindia.com/all-reports), [EOD/Historical Data Subscription](https://www.nseindia.com/static/market-data/eod-historical-data-subscription), [NSE Data Policy](https://www.nseindia.com/static/market-data/nse-data-policy), and [NSE Forms and Formats](https://www.nseindia.com/resources/exchange-communication-hub/forms-and-formats).
- Nifty indices has an official historical PR/TR data page, but its terms restrict systematic automated collection without written permission. No file was downloaded. See [Nifty Indices historical data](https://www.niftyindices.com/reports/historical-data) and [Terms of Use](https://www.niftyindices.com/terms-of-use).
- RBI DBIE provides downloadable, table-specific series. No series was selected or retrieved; availability/revision timestamps and units need series-level confirmation. See [RBI DBIE](https://data.rbi.org.in/) and [RBI DBIE information](https://www.rbi.org.in/Scripts/PublicationsView.aspx?id=17618).
- AMFI official [NAV download/history](https://www.amfiindia.com/net-asset-value/nav-download) provides current NAV reporting and scheme history facilities. The NAVAll file above was retrieved from [the official text endpoint](https://portal.amfiindia.com/spages/NAVAll.txt). Scheme history has request limits and still needs suitable licensed retrieval for continuous backtesting.

## Import and validation implementation

- Existing provider-neutral `MarketDataProvider` remains the agent interface. `HistoricalFileProvider` loads normalized rows and applies explicit `as_of` filtering to both observation and availability timestamps.
- Importers cover owner-supplied NSE CM-UDiFF CSV/ZIP, Nifty price-return or total-return CSV, AMFI semicolon NAV text and RBI DBIE CSV. They preserve raw file hashes, source IDs, retrieval metadata, units and exclusions. They do not scrape/download NSE or Nifty datasets.
- Future-dated rows are excluded. RBI publication times must include timezone offsets; rows without an availability timestamp cannot be returned from point-in-time queries.
- Missing sessions are checked only against a supplied actual exchange calendar. No weekday-based market calendar is fabricated.
- CLI: `--import-nse`, `--import-nifty`, `--import-amfi`, `--import-rbi`, `--validate-historical-data`, `--data-report`, and `--instrument-eligibility`.

## Phase 7B prerequisites

1. Obtain permitted NSE equity EOD history and Nifty PR or TR benchmark data, with written source/product use rights.
2. Verify importer schema against those actual files and record the official session calendar, symbols/ISIN mappings, corporate-action policy and publication timestamps.
3. Import and validate overlapping data; obtain at least 504 reliable aligned sessions for the required instruments.
4. For AMFI, obtain per-scheme history instead of treating the NAVAll snapshot as time-series data. For RBI, select the exact series, unit, frequency, revision and release-time semantics.

Until these conditions are met, ATLAS must not report a historical equity backtest or claim actual Indian-market performance.

## Phase 7A NSE equity integration update (5 December 2026)

All 11 requested security-wise files and all six Nifty PR/TR files were present in `data/raw/nse_equity/`; none were missing. The prior import had no Nifty records. The exact inputs are now validated and imported without changing the raw files.

Each equity has 745 `EQ` observations, 745 distinct dates from 5 Dec 2023 to 4 Dec 2026, zero invalid numeric/OHLC rows and zero duplicate sessions. Each calendar exactly equals both separately sourced Nifty calendars: 745 sessions for PR and 745 for TRI. The 504-session quantity requirement is met for all 11 equity/benchmark pairs at the observation/calendar level. The imported equities are unadjusted closes in integer paise. Nifty PR and TRI remain distinct instruments.

`notes/NSE_EQUITY_DATA_QUALITY.json` records each file's SHA-256, byte size, schema, series counts, non-EQ rows excluded, per-field null counts, invalid rows, actual date range, calendar differences, delivery percentage anomalies and adjacent close moves over 15%. All source rows are retained in their original files. Source-only per-symbol processed observations and manifests reside under ignored `data/processed/` and `data/manifests/`.

The files do not include a row-level publication time. The imported availability timestamp is therefore an explicit inference at 09:15 IST on the next supplied Nifty session; the final 4 Dec 2026 observation is withheld from point-in-time queries until a later session is supplied. This assumption must be verified against the actual provider distribution terms/schedule before research use.

Verified share events: Reliance 1:1 bonus effective 28 Oct 2024; HDFC Bank 1:1 bonus effective 26 Aug 2025; ITC Hotels demerger entitlement effective 1 Jan 2025 at one child share per 10 ITC shares. The event ledger is point-in-time and linked to official NSE filings. Full dividend/split coverage is not established, and ITC Hotels history is absent. Thus the supplied unadjusted stock prices are not complete total-return records and must not be used to claim corporate-action-complete portfolio performance.

NSE EOD/Historical products are offered under subscription terms, and NSE's data policy subjects use and redistribution to agreements. Nifty index data also have use terms. The locally supplied files' specific agreements were not in the workspace; permitted internal use and redistribution are therefore unverified. Raw and processed data remain ignored under `data/`; do not redistribute. See `MARKET_DATA_SOURCES.md` for official terms and sources. Phase 7B remains unstarted.
