# Indian Market Data Sources — Phase 2 Review

Reviewed and updated 5 December 2026. The workspace now contains locally supplied and validated NSE security-wise equities and separate Nifty 50 PR/TR histories. AMFI NAVAll was also imported; no RBI series was selected. Possession/import does not establish ongoing usage or redistribution rights.

## Candidate sources

| Source | Official URL | Fields / coverage indicated by source | Access and licensing observations | ATLAS status |
|---|---|---|---|---|
| NSE India reports and EOD/historical data | [All Reports](https://www.nseindia.com/all-reports) · [Paid EOD/Historical Data](https://www.nseindia.com/static/market-data/eod-historical-data-subscription) · [Data Sharing & Usage Policy](https://www.nseindia.com/static/market-data/nse-data-policy) · [Forms and Formats](https://www.nseindia.com/resources/exchange-communication-hub/forms-and-formats) | NSE describes EOD bhavcopy/security and trade details. All Reports identifies CM-UDiFF Common Bhavcopy Final; legacy CM bhavcopy CSVs were discontinued in July 2024. Official Forms and Formats lists the UDiFF guide/catalogue and sample files. EOD subscription product covers historical security-level data and terms. | NSE identifies data-product subscription/order terms and an agreement governing use, handling and dissemination. Do not automate collection of protected files or redistribute without the applicable rights. | Adapter implemented for owner-supplied CM-UDiFF; no licensed NSE file was acquired or schema verified against a real file. The importer requires explicit license note and records source hash. |
| RBI Database on Indian Economy (DBIE) | [DBIE](https://data.rbi.org.in/) · [RBI description of DBIE time series](https://www.rbi.org.in/Scripts/PublicationsView.aspx?id=17618) · [RBI DBIE FAQ PDF](https://dbieold.rbi.org.in/DBIE/doc/Frequently%20Asked%20Questions%20-%20DBIE.pdf) | RBI describes subject-area and periodicity-based time series with table-specific downloads, definitions and frequency. These macro/financial series do not replace security OHLCV. Series, units, revisions, publication timestamps and coverage must be recorded individually. | Public visibility/download does not establish blanket republication rights. Preserve source/table notes and review terms before redistribution. | CSV adapter implemented, but no series selected or exported. A publication timestamp must be timezone-aware; absent timestamp makes records unavailable to point-in-time queries. |
| AMFI NAV downloads/history | [NAV Download / History](https://www.amfiindia.com/net-asset-value/nav-download) · [Official NAVAll text endpoint](https://portal.amfiindia.com/spages/NAVAll.txt) · [AMFI NAV information](https://www.amfiindia.com/investor/knowledge-center-info?zoneName=NetAssetValueNAV) | The actual NAVAll text file retrieved 5 Dec 2026 contains scheme code, payout/growth and reinvestment ISINs, scheme name, plan, option, NAV and date in semicolon-separated fields. This is a complete latest-NAV report, not a multi-date history series per scheme. The history UI states a maximum 90-day range per request. | Public endpoint access was used for local validation only; AMFI/scheme-specific terms do not establish redistribution rights. NAVAll rows lack row-level publication timestamps. ATLAS uses a conservative inferred 23:59 IST on NAV date and rejects dates after retrieval date. | One actual 1,534,900-byte file imported: SHA-256 `367dd9bb85e8ba9673e7993ecdecac3f08128d3a51a7966b3b6677ddcd1b278b`; 14,093 scheme observations retained, 399 rows excluded (including future-dated rows). Each retained scheme has one observation; zero instruments meet 504 sessions. This is not enough for historical backtesting. |

## Phase 7A supplied NSE/Nifty files

- Exactly 11 named NSE security-wise CSVs and all six three-year Nifty CSVs were found in the requested `data/raw/nse_equity/` directory. The previous import state had no Nifty benchmark records; after integration, Nifty PR and TRI are separate instruments and separate return definitions.
- Each stock file has 15 quoted fields in UTF-8-with-BOM. Symbol values agree with filenames. `EQ` rows are imported; 91 other-series rows across files are individually logged as exclusions and remain in untouched raw files. Each symbol has 745 EQ records (5 Dec 2023–4 Dec 2026), no duplicate/invalid rows, and an exact 745-session match to both PR and TRI calendars. Full per-symbol raw hash, source counts, null counts, invalid rows, date differences, delivery warnings and large moves are in `notes/NSE_EQUITY_DATA_QUALITY.json`.
- Stock source values are INR rupees; normalized closes are integer paise per share. OHLC/average/volume/trades/deliverable/turnover are parsed for validation; the processed observation retains the source OHLC and quantity values as strings alongside the integer-paise close. Raw rows are not adjusted.
- The delivery-percent field has discrepancies beyond 0.02 percentage points on 11 Sep 2026 for all 11 names; ITC and Sunpharma also show small discrepancies on 21 Oct 2025. PAYTM has three adjacent moves over 15%; those are flagged for review and are not inferred to be corporate actions.
- Point-in-time availability for NSE security-wise EOD rows is inferred at 09:15 IST on the next actual supplied Nifty session because these CSVs contain no row publication time. This conservative assumption is attached to every row; the final session remains withheld. Verify the source distribution schedule before backtesting.
- Nifty imports total 745 observations each for PR and TRI. Both are retained as distinct benchmark instrument IDs and have 745 overlapping sessions with each stock.

### Corporate actions checked

- Reliance 1:1 bonus, effective/ex-date 28 Oct 2024: [NSE circular](https://nsearchives.nseindia.com/content/circulars/FAOP64728.pdf) and [issuer filing](https://nsearchives.nseindia.com/corporate/RELIANCE_16102024200409_SE_16102024.pdf).
- HDFC Bank 1:1 bonus, effective/ex-date 26 Aug 2025: [NSE circular](https://nsearchives.nseindia.com/content/circulars/FAOP69840.pdf).
- ITC Hotels demerger: scheme effective/appointed date 1 Jan 2025 and 1 ITC Hotels share per 10 ITC shares: [NSE-filed scheme](https://nsearchives.nseindia.com/corporate/ITC_30122024153104_SELetter.pdf#page=6). ITC Hotels prices are absent, so parent-only total-return analysis across the event is incomplete.
- Infosys final dividend for FY2026: ₹25/share; NSE filing dated 23 Apr 2026 gives record date 10 Jun and payment 25 Jun; [NSE corporate-action circular](https://nsearchives.nseindia.com/content/circulars/FAOP73942.pdf) confirms ex/effective date 10 Jun. The ledger stores ₹2,500 integer paise/share, separate ex/record/payment dates, and end-of-publication-day availability.
- These verified events are in `data/corporate_actions/nse_verified_actions.json`. This is not a full corporate-action history: exhaustive dividend ex-dates/amounts and split history for the full universe were not sourced. The importer accepts evidence-bearing events but does not infer them from price moves. No derived total-return stock series is claimed.

### Usage terms and local retention

- NSE’s [EOD/Historical subscription page](https://www.nseindia.com/static/market-data/eod-historical-data-subscription) describes the EOD data product and subscription contact/process. Its [Data Sharing & Usage Policy](https://www.nseindia.com/static/market-data/nse-data-policy) says usage/distribution is subject to relevant agreements and that redistribution is not permitted unless agreed. The Nifty Indices [data subscription](https://www.niftyindices.com/offerings/data-subscription) and [terms of use](https://www.niftyindices.com/terms-of-use) govern index data use. The supplied files' acquisition receipts/agreements were not present, so intended-use permission cannot be confirmed from this workspace.
- No raw or processed market data is staged for public GitHub; the `data/` ignore rules cover raw and processed files. Do not remove these protections or redistribute without confirming the applicable contract.

## Implementation implications

- Use per-provider adapters and preserve original source, retrieval timestamp, URL/table/file identity, schema version, and any revision metadata.
- Market observation date is not necessarily publication/availability time. For example, AMFI says NAV is declared after market close; a point-in-time backtest needs a defensible availability timestamp.
- Trading sessions must come from an explicit calendar for the relevant venue/instrument. Weekdays alone are not a valid missing-session calendar.
- NSE market data must not be collected by an automated scraper or redistributed based only on public page visibility. First confirm the applicable product agreement and intended use.
- RBI and AMFI pages identify candidate public download mechanisms, but no data is approved for inclusion until licensing/access conditions and real file schemas have been checked.
- Synthetic observations produced by ATLAS are labeled `synthetic`; they are not historical market data and must not be merged without source-kind metadata.
- `src/atlas/market_data/historical.py` imports source-owner-provided NSE CM-UDiFF, Nifty PR/TR CSV, AMFI NAVAll text and RBI DBIE CSV into immutable raw copies, normalized JSONL, SHA-256 manifests and exclusion logs. These adapters do not download protected NSE or Nifty data.
- Availability is kept separate from observation time. NSE/Nifty EOD 16:00 IST and AMFI 23:59 IST timestamps are conservative adapter assumptions, explicitly recorded as inferred and requiring source-specific verification before a backtest. RBI points without an aware release timestamp are withheld from as-of queries.
- Current NAVAll data can contain stale scheme NAV dates. Global date coverage across different schemes must not be mistaken for a continuous time series; use per-instrument sessions and the 504-session eligibility report.

## Sources consulted

- NSE Data Sharing & Usage Policy (official NSE page and policy PDF): https://www.nseindia.com/static/market-data/nse-data-policy
- NSE Paid EOD/Historical Data page: https://www.nseindia.com/static/market-data/eod-historical-data-subscription
- NSE All Reports: https://www.nseindia.com/all-reports
- RBI DBIE portal and RBI description: https://data.rbi.org.in/ and https://www.rbi.org.in/Scripts/PublicationsView.aspx?id=17618
- RBI DBIE FAQ: https://dbieold.rbi.org.in/DBIE/doc/Frequently%20Asked%20Questions%20-%20DBIE.pdf
- AMFI NAV download/history: https://www.amfiindia.com/net-asset-value/nav-download
- AMFI NAV publication information: https://www.amfiindia.com/investor/knowledge-center-info?zoneName=NetAssetValueNAV
