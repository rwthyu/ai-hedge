from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_DB_PATH = PROJECT_ROOT / "backend" / "data" / "quant_studio.db"


class StorageDB:
    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else DEFAULT_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS scan_runs (
                    run_id TEXT PRIMARY KEY,
                    run_at TEXT NOT NULL,
                    summary_json TEXT NOT NULL,
                    liquidity_json TEXT NOT NULL,
                    indicators_json TEXT NOT NULL,
                    patterns_json TEXT NOT NULL,
                    council_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS backtest_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_at TEXT NOT NULL,
                    result_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS intraday_signals (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    status TEXT NOT NULL,
                    detected_at TEXT NOT NULL,
                    signal_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS positions (
                    symbol TEXT PRIMARY KEY,
                    position_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS orders (
                    id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    order_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS kv_state (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
        self.deduplicate_pending_signals()

    def save_kv(self, key: str, value: Any) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO kv_state(key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at
                """,
                (key, json.dumps(value, ensure_ascii=False), now),
            )

    def load_kv(self, key: str, default: Any = None) -> Any:
        with self._connect() as conn:
            row = conn.execute("SELECT value_json FROM kv_state WHERE key = ?", (key,)).fetchone()
        if not row:
            return default
        return json.loads(row["value_json"])

    def save_scan_run(
        self,
        run_id: str,
        run_at: str,
        summary: dict[str, Any],
        liquidity: list[dict[str, Any]],
        indicators: dict[str, Any],
        patterns: dict[str, Any],
        council: list[dict[str, Any]],
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO scan_runs
                (run_id, run_at, summary_json, liquidity_json, indicators_json, patterns_json, council_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    run_at,
                    json.dumps(summary, ensure_ascii=False),
                    json.dumps(liquidity, ensure_ascii=False),
                    json.dumps(indicators, ensure_ascii=False),
                    json.dumps(patterns, ensure_ascii=False),
                    json.dumps(council, ensure_ascii=False),
                ),
            )

    def get_latest_scan_run(self) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM scan_runs ORDER BY run_at DESC LIMIT 1"
            ).fetchone()
        if not row:
            return None
        return self._row_to_scan_run(row)

    def get_scan_run(self, run_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM scan_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        if not row:
            return None
        return self._row_to_scan_run(row)

    def list_scan_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT run_id, run_at, summary_json FROM scan_runs ORDER BY run_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [json.loads(r["summary_json"]) for r in rows]

    @staticmethod
    def _row_to_scan_run(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "run_id": row["run_id"],
            "run_at": row["run_at"],
            "summary": json.loads(row["summary_json"]),
            "liquidity": json.loads(row["liquidity_json"]),
            "indicators": json.loads(row["indicators_json"]),
            "patterns": json.loads(row["patterns_json"]),
            "council": json.loads(row["council_json"]),
        }

    def save_backtest_result(self, run_at: str, result: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO backtest_runs(run_at, result_json) VALUES (?, ?)",
                (run_at, json.dumps(result, ensure_ascii=False)),
            )

    def get_latest_backtest(self) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT result_json FROM backtest_runs ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return json.loads(row["result_json"]) if row else None

    def save_signal(self, signal: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO intraday_signals(id, run_id, symbol, status, detected_at, signal_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    signal["id"],
                    signal["run_id"],
                    signal["symbol"],
                    signal["status"],
                    signal["detected_at"],
                    json.dumps(signal, ensure_ascii=False),
                ),
            )

    def list_signals(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT signal_json FROM intraday_signals ORDER BY detected_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [json.loads(r["signal_json"]) for r in rows]

    def get_signal(self, signal_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT signal_json FROM intraday_signals WHERE id = ?", (signal_id,)
            ).fetchone()
        return json.loads(row["signal_json"]) if row else None

    def update_signal_status(self, signal_id: str, status: str) -> dict[str, Any] | None:
        sig = self.get_signal(signal_id)
        if not sig:
            return None
        sig["status"] = status
        self.save_signal(sig)
        return sig

    def find_pending_signal(
        self, symbol: str, strategy_style: str | None = None
    ) -> dict[str, Any] | None:
        sym = symbol.strip().upper()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT signal_json FROM intraday_signals
                WHERE UPPER(symbol) = ? AND status = 'pending_approval'
                ORDER BY detected_at DESC, rowid DESC
                """,
                (sym,),
            ).fetchall()
        for row in rows:
            sig = json.loads(row["signal_json"])
            if strategy_style is None or sig.get("strategy_style") == strategy_style:
                return sig
        return None

    def expire_other_pending_signals(
        self, symbol: str, exclude_signal_id: str | None = None
    ) -> int:
        sym = symbol.strip().upper()
        expired_count = 0
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, signal_json FROM intraday_signals
                WHERE UPPER(symbol) = ? AND status = 'pending_approval'
                """,
                (sym,),
            ).fetchall()
            for row in rows:
                if exclude_signal_id and row["id"] == exclude_signal_id:
                    continue
                sig = json.loads(row["signal_json"])
                sig["status"] = "expired"
                conn.execute(
                    "UPDATE intraday_signals SET status = 'expired', signal_json = ? WHERE id = ?",
                    (json.dumps(sig, ensure_ascii=False), row["id"]),
                )
                expired_count += 1
        return expired_count

    def deduplicate_pending_signals(self) -> int:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, UPPER(symbol) AS sym FROM intraday_signals
                WHERE status = 'pending_approval'
                ORDER BY detected_at DESC, rowid DESC
                """
            ).fetchall()
            seen: set[str] = set()
            dup_ids: list[str] = []
            for row in rows:
                sym = row["sym"]
                if sym in seen:
                    dup_ids.append(row["id"])
                else:
                    seen.add(sym)
            if dup_ids:
                placeholders = ",".join("?" for _ in dup_ids)
                conn.execute(
                    f"DELETE FROM intraday_signals WHERE id IN ({placeholders})",
                    dup_ids,
                )
        return len(dup_ids)

    def save_position(self, position: dict[str, Any]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO positions(symbol, position_json, updated_at)
                VALUES (?, ?, ?)
                """,
                (position["symbol"], json.dumps(position, ensure_ascii=False), now),
            )

    def delete_position(self, symbol: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM positions WHERE symbol = ?", (symbol,))

    def list_positions(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT position_json FROM positions ORDER BY symbol ASC"
            ).fetchall()
        return [json.loads(r["position_json"]) for r in rows]

    def get_position(self, symbol: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT position_json FROM positions WHERE symbol = ?", (symbol,)
            ).fetchone()
        return json.loads(row["position_json"]) if row else None

    def save_order(self, order: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO orders(id, symbol, side, status, created_at, order_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    order["id"],
                    order["symbol"],
                    order["side"],
                    order["status"],
                    order["created_at"],
                    json.dumps(order, ensure_ascii=False),
                ),
            )

    def list_orders(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT order_json FROM orders ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [json.loads(r["order_json"]) for r in rows]
