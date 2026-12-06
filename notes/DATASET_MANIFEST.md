# ATLAS Local Dataset Manifest

This index contains only datasets actually retrieved into this workspace. Detailed machine-readable manifests and exclusions are under `data/manifests/`; source data and processed records are local-only under `data/raw/` and `data/processed/`.

| Dataset | Source / retrieval | Coverage as represented | Records | Status / limitation |
|---|---|---|---:|---|
| AMFI NAVAll | Official AMFI endpoint; retrieved 2026-12-05 | Per-scheme latest NAV dates from 2012-02-17 through 2026-12-05; the dates are across schemes, not a continuous series | 14,093 kept; 399 excluded | One observation per scheme in this report; 0 schemes with 504 sessions. Exact Decimal INR/unit. Local validation only, redistribution rights not assumed. |
| NSE security-wise equity | User-supplied NSE CSVs for 11 symbols; 2026-12-05 inventory | 2023-12-05 through 2026-12-04; 745 `EQ` sessions for each symbol | 8,195 retained; other series excluded | All 11 files schema/numeric/calendar validated; integer paise closes, raw prices unadjusted. Raw and processed hashes/manifests are under ignored `data/`; 504-session overlap exists, but complete dividend/split coverage, ITC Hotels prices and reuse terms remain unresolved. |
| Nifty 50 PR | User-supplied Nifty Indices CSVs; 2026-12-05 inventory | 2023-12-05 through 2026-12-04 | 745 | Separate price-return benchmark; exact calendar match to all 11 equities. Use rights of supplied files not confirmed. |
| Nifty 50 TRI | User-supplied Nifty Indices CSVs; 2026-12-05 inventory | 2023-12-05 through 2026-12-04 | 745 | Separate total-return benchmark; not substituted with PR. Exact calendar match to all 11 equities. Use rights of supplied files not confirmed. |

SHA-256: `367dd9bb85e8ba9673e7993ecdecac3f08128d3a51a7966b3b6677ddcd1b278b`  
Detailed manifest: `data/manifests/amfi-367dd9bb85e8ba96.json`  
Exclusions: `data/manifests/exclusions-amfi.jsonl`

No RBI series has been selected. NSE/Nifty files are imported locally, but no authorized intended-use/redistribution agreement was included in the workspace. Do not publish data without verifying those terms. The AMFI snapshot remains insufficient for mutual-fund historical performance; synthetic data are not actual equity benchmark history.
