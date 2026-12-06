"""SQLite-backed authoritative state, turnover records and hash-chained ledger."""

from contextlib import closing, contextmanager
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any, Iterator, Mapping
from uuid import uuid4

from atlas.compliance.rules import TurnoverEvent
from atlas.models import PortfolioSnapshot

_GENESIS = "0" * 64


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class StateRepository:
    """Storage adapter. State changes are invoked by ExecutionService inside transactions."""

    def __init__(self, database_path: str | Path):
        self.database_path = str(database_path)
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        connection.execute("PRAGMA synchronous = FULL")
        return connection

    def _initialize(self) -> None:
        connection = self._connect()
        try:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS accounts (
                    client_id TEXT PRIMARY KEY,
                    initial_capital_paise INTEGER NOT NULL CHECK(initial_capital_paise > 0),
                    cash_paise INTEGER NOT NULL CHECK(cash_paise >= 0),
                    positions_json TEXT NOT NULL,
                    version INTEGER NOT NULL CHECK(version >= 0),
                    last_update TEXT NOT NULL,
                    ledger_seq INTEGER NOT NULL DEFAULT 0,
                    ledger_head_hash TEXT NOT NULL DEFAULT '0000000000000000000000000000000000000000000000000000000000000000'
                );
                CREATE TABLE IF NOT EXISTS proposal_records (
                    proposal_id TEXT PRIMARY KEY,
                    client_id TEXT NOT NULL REFERENCES accounts(client_id),
                    request_hash TEXT NOT NULL,
                    status TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS order_records (
                    client_id TEXT NOT NULL REFERENCES accounts(client_id),
                    order_id TEXT NOT NULL,
                    proposal_id TEXT NOT NULL,
                    PRIMARY KEY(client_id, order_id)
                );
                CREATE TABLE IF NOT EXISTS turnover_events (
                    event_id TEXT PRIMARY KEY,
                    client_id TEXT NOT NULL REFERENCES accounts(client_id),
                    proposal_id TEXT NOT NULL,
                    order_id TEXT NOT NULL,
                    trading_session INTEGER NOT NULL CHECK(trading_session >= 0),
                    gross_notional_paise INTEGER NOT NULL CHECK(gross_notional_paise >= 0),
                    UNIQUE(client_id, proposal_id, order_id)
                );
                CREATE INDEX IF NOT EXISTS idx_turnover_window ON turnover_events(client_id, trading_session);
                CREATE TABLE IF NOT EXISTS turnover_reservations (
                    proposal_id TEXT PRIMARY KEY,
                    client_id TEXT NOT NULL REFERENCES accounts(client_id),
                    trading_session INTEGER NOT NULL CHECK(trading_session >= 0),
                    gross_notional_paise INTEGER NOT NULL CHECK(gross_notional_paise >= 0),
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_reservation_client ON turnover_reservations(client_id, trading_session);
                CREATE TABLE IF NOT EXISTS ledger_events (
                    client_id TEXT NOT NULL REFERENCES accounts(client_id),
                    client_seq INTEGER NOT NULL CHECK(client_seq > 0),
                    event_id TEXT NOT NULL UNIQUE,
                    event_type TEXT NOT NULL,
                    proposal_id TEXT,
                    order_id TEXT,
                    timestamp TEXT NOT NULL,
                    trading_session INTEGER,
                    instrument_id TEXT,
                    side TEXT,
                    quantity INTEGER NOT NULL DEFAULT 0,
                    execution_price_paise INTEGER NOT NULL DEFAULT 0,
                    gross_notional_paise INTEGER NOT NULL DEFAULT 0,
                    fees_paise INTEGER NOT NULL DEFAULT 0,
                    slippage_paise INTEGER NOT NULL DEFAULT 0,
                    cash_movement_paise INTEGER NOT NULL DEFAULT 0,
                    resulting_version INTEGER NOT NULL,
                    previous_event_hash TEXT NOT NULL,
                    current_event_hash TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY(client_id, client_seq)
                );
                CREATE INDEX IF NOT EXISTS idx_ledger_proposal ON ledger_events(client_id, proposal_id);
                CREATE UNIQUE INDEX IF NOT EXISTS idx_unique_fill_order ON ledger_events(client_id, order_id)
                    WHERE event_type = 'FILL' AND order_id IS NOT NULL;
            """)
        finally:
            connection.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def load_snapshot(self, client_id: str) -> PortfolioSnapshot:
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT * FROM accounts WHERE client_id=?", (client_id,)).fetchone()
        if row is None:
            raise KeyError(f"unknown client account: {client_id}")
        return PortfolioSnapshot(client_id, row["version"], row["cash_paise"], json.loads(row["positions_json"]),
                                 datetime.fromisoformat(row["last_update"]))

    def account_exists(self, connection: sqlite3.Connection, client_id: str) -> bool:
        return connection.execute("SELECT 1 FROM accounts WHERE client_id=?", (client_id,)).fetchone() is not None

    def account_row(self, connection: sqlite3.Connection, client_id: str) -> sqlite3.Row | None:
        return connection.execute("SELECT * FROM accounts WHERE client_id=?", (client_id,)).fetchone()

    def snapshot_from_row(self, row: sqlite3.Row) -> PortfolioSnapshot:
        return PortfolioSnapshot(row["client_id"], row["version"], row["cash_paise"], json.loads(row["positions_json"]),
                                 datetime.fromisoformat(row["last_update"]))

    def initialize_account(self, connection: sqlite3.Connection, client_id: str, initial_capital_paise: int,
                           timestamp: datetime) -> str:
        connection.execute("INSERT INTO accounts(client_id,initial_capital_paise,cash_paise,positions_json,version,last_update) VALUES(?,?,?,?,0,?)",
                           (client_id, initial_capital_paise, initial_capital_paise, "{}", timestamp.isoformat()))
        return self.append_event(connection, client_id=client_id, event_type="INITIAL_FUNDING", timestamp=timestamp,
            trading_session=None, cash_movement_paise=initial_capital_paise, resulting_version=0,
            payload={"initial_capital_paise": initial_capital_paise})

    def update_account(self, connection: sqlite3.Connection, snapshot: PortfolioSnapshot,
                       *, expected_version: int) -> None:
        cursor = connection.execute("""UPDATE accounts SET cash_paise=?,positions_json=?,version=?,last_update=?
            WHERE client_id=? AND version=?""", (snapshot.cash_paise, canonical_json(snapshot.positions), snapshot.version,
            snapshot.valuation_timestamp.isoformat(), snapshot.client_id, expected_version))
        if cursor.rowcount != 1:
            raise RuntimeError("authoritative snapshot version changed during transaction")

    def append_event(self, connection: sqlite3.Connection, *, client_id: str, event_type: str,
                     timestamp: datetime, trading_session: int | None = None, proposal_id: str | None = None,
                     order_id: str | None = None, instrument_id: str | None = None, side: str | None = None,
                     quantity: int = 0, execution_price_paise: int = 0, gross_notional_paise: int = 0,
                     fees_paise: int = 0, slippage_paise: int = 0, cash_movement_paise: int = 0,
                     resulting_version: int, payload: Mapping[str, Any] | None = None) -> str:
        account = self.account_row(connection, client_id)
        if account is None:
            raise KeyError(f"unknown client account: {client_id}")
        seq = account["ledger_seq"] + 1
        previous = account["ledger_head_hash"] or _GENESIS
        event_id = str(uuid4())
        record = {
            "client_id": client_id, "client_seq": seq, "event_id": event_id, "event_type": event_type,
            "proposal_id": proposal_id, "order_id": order_id, "timestamp": timestamp.isoformat(),
            "trading_session": trading_session, "instrument_id": instrument_id, "side": side,
            "quantity": quantity, "execution_price_paise": execution_price_paise,
            "gross_notional_paise": gross_notional_paise, "fees_paise": fees_paise,
            "slippage_paise": slippage_paise, "cash_movement_paise": cash_movement_paise,
            "resulting_version": resulting_version, "previous_event_hash": previous,
            "payload_json": canonical_json(payload or {}),
        }
        current = hashlib.sha256(canonical_json(record).encode("utf-8")).hexdigest()
        connection.execute("""INSERT INTO ledger_events(client_id,client_seq,event_id,event_type,proposal_id,order_id,timestamp,
            trading_session,instrument_id,side,quantity,execution_price_paise,gross_notional_paise,fees_paise,slippage_paise,
            cash_movement_paise,resulting_version,previous_event_hash,current_event_hash,payload_json)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", tuple(record[key] for key in (
                "client_id","client_seq","event_id","event_type","proposal_id","order_id","timestamp","trading_session",
                "instrument_id","side","quantity","execution_price_paise","gross_notional_paise","fees_paise",
                "slippage_paise","cash_movement_paise","resulting_version","previous_event_hash")) + (current, record["payload_json"]))
        connection.execute("UPDATE accounts SET ledger_seq=?,ledger_head_hash=? WHERE client_id=?", (seq, current, client_id))
        return event_id

    def executed_turnover(self, connection: sqlite3.Connection, client_id: str, current_session: int,
                          window: int) -> tuple[TurnoverEvent, ...]:
        rows = connection.execute("""SELECT trading_session,gross_notional_paise FROM turnover_events
            WHERE client_id=? AND trading_session>? AND trading_session<=? ORDER BY trading_session,event_id""",
            (client_id, current_session - window, current_session)).fetchall()
        return tuple(TurnoverEvent(row[0], row[1]) for row in rows)

    def insert_turnover(self, connection: sqlite3.Connection, *, event_id: str, client_id: str,
                        proposal_id: str, order_id: str, trading_session: int, gross_notional_paise: int) -> None:
        connection.execute("INSERT INTO turnover_events VALUES(?,?,?,?,?,?)",
            (event_id, client_id, proposal_id, order_id, trading_session, gross_notional_paise))

    def reservations(self, connection: sqlite3.Connection, client_id: str, current_session: int,
                     window: int) -> tuple[TurnoverEvent, ...]:
        rows = connection.execute("""SELECT trading_session,gross_notional_paise FROM turnover_reservations
            WHERE client_id=? AND trading_session>? AND trading_session<=? ORDER BY trading_session,proposal_id""",
            (client_id, current_session - window, current_session)).fetchall()
        return tuple(TurnoverEvent(row[0], row[1]) for row in rows)

    def verify_ledger(self, client_id: str) -> tuple[bool, tuple[str, ...]]:
        with closing(self._connect()) as connection:
            account = connection.execute("SELECT ledger_seq,ledger_head_hash FROM accounts WHERE client_id=?", (client_id,)).fetchone()
            rows = connection.execute("SELECT * FROM ledger_events WHERE client_id=? ORDER BY client_seq", (client_id,)).fetchall()
        if account is None:
            raise KeyError(f"unknown client account: {client_id}")
        issues: list[str] = []
        previous = _GENESIS
        expected_seq = 1
        for row in rows:
            if row["client_seq"] != expected_seq:
                issues.append(f"missing or reordered event: expected sequence {expected_seq}, found {row['client_seq']}")
            if row["previous_event_hash"] != previous:
                issues.append(f"hash link mismatch at event sequence {row['client_seq']}")
            record = {key: row[key] for key in (
                "client_id","client_seq","event_id","event_type","proposal_id","order_id","timestamp","trading_session",
                "instrument_id","side","quantity","execution_price_paise","gross_notional_paise","fees_paise",
                "slippage_paise","cash_movement_paise","resulting_version","previous_event_hash","payload_json")}
            calculated = hashlib.sha256(canonical_json(record).encode("utf-8")).hexdigest()
            if calculated != row["current_event_hash"]:
                issues.append(f"event hash mismatch at sequence {row['client_seq']}")
            previous = row["current_event_hash"]
            expected_seq = row["client_seq"] + 1
        if account["ledger_seq"] != len(rows):
            issues.append(f"ledger head sequence {account['ledger_seq']} does not match event count {len(rows)}")
        if account["ledger_head_hash"] != (rows[-1]["current_event_hash"] if rows else _GENESIS):
            issues.append("account ledger head hash does not match the final event")
        return not issues, tuple(issues)

    def events(self, client_id: str) -> tuple[dict[str, Any], ...]:
        with closing(self._connect()) as connection:
            rows = connection.execute("SELECT * FROM ledger_events WHERE client_id=? ORDER BY client_seq", (client_id,)).fetchall()
        return tuple(dict(row) for row in rows)

    def reconstruct(self, client_id: str) -> PortfolioSnapshot:
        with closing(self._connect()) as connection:
            rows = connection.execute("SELECT * FROM ledger_events WHERE client_id=? ORDER BY client_seq", (client_id,)).fetchall()
        if not rows or rows[0]["event_type"] != "INITIAL_FUNDING":
            raise ValueError("ledger has no initial funding event")
        cash = 0
        positions: dict[str, int] = {}
        version = 0
        last_update = datetime.fromisoformat(rows[0]["timestamp"])
        for row in rows:
            event_type = row["event_type"]
            if event_type == "INITIAL_FUNDING" or event_type == "CASH_FLOW" or event_type == "FILL":
                cash += row["cash_movement_paise"]
                if event_type == "FILL":
                    delta = row["quantity"] if row["side"] == "BUY" else -row["quantity"]
                    positions[row["instrument_id"]] = positions.get(row["instrument_id"], 0) + delta
                    if positions[row["instrument_id"]] == 0:
                        positions.pop(row["instrument_id"])
                version = row["resulting_version"]
                last_update = datetime.fromisoformat(row["timestamp"])
        return PortfolioSnapshot(client_id, version, cash, positions, last_update)
