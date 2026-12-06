# Phase 5 execution and persistence

## Scope

The Phase 5 broker is a deterministic simulator. It has no network, brokerage credentials, exchange connectivity or real order-routing path. Prices originate from the supplied provider-neutral point-in-time observations; synthetic observations retain their source and classification in the proposal workflow. All cash, fees, slippage, execution prices and turnover notionals use integer paise.

`ExecutionService` is the only application service that changes authoritative portfolio state. `StateRepository` provides persistence primitives and does not expose a separate business mutation workflow.

## SQLite state

The default repository accepts an explicit database path. SQLite uses WAL, foreign keys, `synchronous=FULL`, a 30 second busy timeout and `BEGIN IMMEDIATE` transactions. No database driver dependency is required beyond Python's standard library.

- `accounts`: authoritative initial capital, cash paise, integer positions, snapshot version/time, and current ledger sequence/head hash.
- `proposal_records`: idempotency key, canonical request SHA-256, terminal status and serialized execution result (including compliance decisions).
- `order_records`: client-scoped unique order IDs, including orders rejected before broker submission.
- `turnover_events`: executed reference notional in paise, indexed by trading session.
- `turnover_reservations`: complete proposed notional held during synchronous pre-trade/fill/post-trade processing.
- `ledger_events`: append-only event rows with event ID, client sequence, identifiers, timestamp/session, integer quantity and paise fields, resulting version, canonical payload, previous hash and current SHA-256 hash.

An account begins with version zero and an `INITIAL_FUNDING` event. Cash-flow changes increment the state version and append `CASH_FLOW`. A successful batch increments the version once, even when it has multiple fills; each `FILL` records its own integer units, execution price, notional, fee, slippage and cash movement. Rejections, reservation lifecycle, residual cancellations and atomic execution failures are also recorded. Turnover counts reference notional, gross buys plus sells, over the current and previous 251 trading-session indices.

## Execution lifecycle

1. Resolve a stable proposal ID (explicit where supplied; otherwise deterministic from the canonical request) and stable order IDs. Repeating an identical proposal returns its stored result. Reusing an idempotency key for different content is rejected.
2. Serialize work for that client in-process and enter SQLite's exclusive write transaction. The database transaction also serializes independent service instances using the same file.
3. Load the authoritative snapshot, enforce the expected version through compliance, and calculate rolling turnover from executed events plus existing reservations. Reject duplicate order IDs.
4. Run `ComplianceEngine.evaluate()` over all orders and supplied point-in-time observations. Reserve the complete proposed reference notional within the transaction.
5. Ask the simulator for tentative full, partial or rejected fills. Calculate integer execution prices, paise fees and slippage. Unfilled quantities are explicitly cancelled; no unbounded live residual remains.
6. Build a tentative snapshot and call `validate_post_trade()` using actual simulator costs and fills, including actual turnover. If this fails, discard every tentative fill and release the reservation.
7. On success, update the account with an expected-version predicate, append fill and lifecycle events, persist executed turnover and the complete result, release unused reservation, then commit as one transaction.
8. Any exception rolls back account, fill, turnover and reservation changes. A separate transaction appends `EXECUTION_FAILURE` and stores the failed result when storage is available.

## Replay and integrity

`StateRepository.reconstruct(client_id)` rebuilds cash, positions, version and last update from funding, cash-flow and fill events. `verify_ledger(client_id)` checks sequence continuity, previous-hash links, each row digest, event count and stored account head as an execution-storage self-check. The independent Phase 6 audit is implemented separately in `AUDIT.md`; it reads raw SQLite rows, reconstructs state, and does not call that repository method. Hash chaining detects ordinary edits, deletion and reordering; it does not protect against an administrator who can rewrite the full database and recompute every hash.

## Operational limitations

- The broker has deterministic configured partial-fill/rejection controls; it is not an exchange matching model.
- The simulator uses current supplied observations and configured educational fees/slippage, not verified Indian market execution or statutory charges.
- A synchronous database transaction keeps reservations short-lived; a durable queued/asynchronous order lifecycle and reservation recovery policy would be needed before long-running external orders.
- `apply_cash_flow()` records external cash movements but does not model custody, deposits or bank settlement.
- The database is local prototype storage. Backup, encryption-at-rest, multi-host deployment, access control and disaster recovery are outside Phase 5.
- Historical dataset integration and backtesting remain later phases.

## Smoke demo

From `atlas/`, use `PYTHONPATH=src python -m atlas.cli --execution-demo`. The command uses seeded, explicitly synthetic observations and a temporary database; it prints fill count, costs, ledger integrity and state-replay agreement, then deletes the temporary database on exit.
