# Phase 6 independent portfolio audit

## Authority and read-only behavior

`PortfolioAuditor` reads the SQLite database with `PRAGMA query_only=ON` and begins a read transaction. It does not call `StateRepository.verify_ledger()`, `StateRepository.reconstruct()`, `ExecutionService.current_snapshot()`, or any agent/account-total report. It independently reads raw `ledger_events`, account rows, order/proposal records, executed turnover and outstanding reservations. Audit code does not mutate or repair rows.

## Reconstruction and hash verification

Cash starts at the `INITIAL_FUNDING` event, then applies `CASH_FLOW` and each `FILL.cash_movement_paise`. Holdings apply signed integer fill quantity by instrument. Version and valuation timestamp come from economic events; multiple fills in a single committed proposal share the batch version. Current account cash, holdings, version and ledger head are compared with this replay. The auditor defaults to the Phase 4 prototype maximum of 100,000,000 units per instrument; callers may supply the applicable configured maximum for an audit run.

For each event, the auditor independently serializes the raw persisted fields in sorted-key compact JSON and computes SHA-256. It verifies client sequence continuity, previous-hash links, each digest, account ledger sequence and head digest. It also checks initial funding against account capital, cash-flow payloads, fill notional (`quantity * execution price`), cash arithmetic (`BUY = -(gross + fees)`, `SELL = gross - fees`), slippage against reference notional, non-negative holdings, supplied instrument lot sizes, fill/proposal/order result consistency, turnover rows against fill references, and residual reservations. Missing instrument definitions yield INCONCLUSIVE because lot-size/identity checks cannot be completed.

SHA-256 chaining detects ordinary payload edits, event deletion/reordering and head mismatch. It does not prove authenticity against a privileged operator who can alter all rows and recompute the entire chain. The auditor has no external signature, trusted timestamp or immutable offsite ledger.

## Report

`AuditReport` is a frozen value record with an audit UUID, client, timestamp, event count and endpoint references, hash result, independently reconstructed/persisted states, per-field reconciliation booleans, structured immutable `AuditFinding` values and status. `VALID` is returned only when all implemented checks complete and pass. A missing account, ledger, schema or required instrument metadata yields `INCONCLUSIVE`; accounting/integrity mismatches yield `INVALID`. `audit_all()` enumerates and audits all local client accounts.

Each finding includes a deterministic finding ID, severity, client, event/order reference when known, expected and actual state, explanation and recommended investigation. Findings are diagnostics only. No event or account is auto-corrected.

## Checks and limitations

The auditor cross-checks executed turnover against reference-notional fills and flags leftover reservations because current execution is synchronous. It detects duplicate fill order IDs from raw history even if database uniqueness constraints were bypassed. It flags unknown event types, missing fills inferred by snapshot mismatch, unauthorized state discrepancies, negative holdings and position quantities above the configured prototype cap. Configured mandate-specific exposures and concentration rules are not embedded into the ledger, so the audit does not replace compliance or assert every mandate-specific rule.

This is local prototype audit software, not a regulated accounting opinion, immutable custody record, external broker reconciliation or forensic system. Phase 5 local database write access can alter snapshots and ledger; this phase detects many such discrepancies but does not prevent privileged edits.

## CLI examples

From `atlas/`, with `PYTHONPATH=src` set:

- `python -m atlas.cli --risk-demo`
- `python -m atlas.cli --audit-demo`
- `python -m atlas.cli --audit-demo --all-clients`
- `python -m atlas.cli --corrupt-ledger-demo`

All examples use seeded/labeled synthetic observations and temporary databases. The deliberately corrupted case changes a synthetic event payload and must report INVALID. No market performance or historical audit result is fabricated.
