from __future__ import annotations

import math
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Generator

import pandas as pd

from oi_tracker.models import OptionChainSnapshot, StrikeRow


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


SCHEMA = """
CREATE TABLE IF NOT EXISTS polls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    instrument_type TEXT NOT NULL,
    expiry TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    ltp REAL,
    total_ce_oi INTEGER,
    total_pe_oi INTEGER,
    total_ce_volume INTEGER,
    total_pe_volume INTEGER,
    pcr_oi REAL,
    band_pct REAL,
    tags TEXT
);

CREATE TABLE IF NOT EXISTS strikes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    poll_id INTEGER NOT NULL,
    strike REAL NOT NULL,
    ce_oi INTEGER,
    pe_oi INTEGER,
    ce_volume INTEGER,
    pe_volume INTEGER,
    ce_iv REAL,
    pe_iv REAL,
    FOREIGN KEY (poll_id) REFERENCES polls(id)
);

CREATE INDEX IF NOT EXISTS idx_polls_symbol_expiry ON polls(symbol, expiry, fetched_at);
"""


class SnapshotStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def _conn(self) -> Generator[sqlite3.Connection, None, None]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            conn.executescript(SCHEMA)
            yield conn
            conn.commit()
        finally:
            conn.close()

    def write_snapshot(
        self,
        snap: OptionChainSnapshot,
        band_rows: list[StrikeRow],
        *,
        band_pct: float,
        tags: list[float],
        band_totals: dict[str, float],
    ) -> int:
        tags_csv = ",".join(str(t) for t in tags)
        fetched = snap.fetched_at.isoformat()
        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO polls (
                    symbol, instrument_type, expiry, fetched_at, ltp,
                    total_ce_oi, total_pe_oi, total_ce_volume, total_pe_volume,
                    pcr_oi, band_pct, tags
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snap.symbol,
                    snap.instrument_type,
                    snap.expiry,
                    fetched,
                    snap.underlying_value,
                    int(band_totals["total_ce_oi"]),
                    int(band_totals["total_pe_oi"]),
                    int(band_totals["total_ce_volume"]),
                    int(band_totals["total_pe_volume"]),
                    None
                    if isinstance(band_totals["pcr_oi"], float) and math.isnan(band_totals["pcr_oi"])
                    else band_totals["pcr_oi"],
                    band_pct,
                    tags_csv,
                ),
            )
            poll_id = int(cur.lastrowid)
            for r in band_rows:
                conn.execute(
                    """
                    INSERT INTO strikes (
                        poll_id, strike, ce_oi, pe_oi, ce_volume, pe_volume, ce_iv, pe_iv
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        poll_id,
                        r.strike,
                        r.ce_oi,
                        r.pe_oi,
                        r.ce_volume,
                        r.pe_volume,
                        r.ce_iv,
                        r.pe_iv,
                    ),
                )
            return poll_id

    def fetch_polls_series(
        self,
        symbol: str,
        expiry: str,
        *,
        limit: int = 500,
    ) -> pd.DataFrame:
        with self._conn() as conn:
            df = pd.read_sql_query(
                """
                SELECT id, symbol, instrument_type, expiry, fetched_at, ltp,
                       total_ce_oi, total_pe_oi, total_ce_volume, total_pe_volume,
                       pcr_oi, band_pct, tags
                FROM polls
                WHERE symbol = ? AND expiry = ?
                ORDER BY fetched_at ASC
                LIMIT ?
                """,
                conn,
                params=(symbol.upper(), expiry, limit),
            )
        if not df.empty:
            df["fetched_at"] = pd.to_datetime(df["fetched_at"], utc=True)
        return df

    def fetch_latest_strikes(self, poll_id: int) -> pd.DataFrame:
        with self._conn() as conn:
            return pd.read_sql_query(
                """
                SELECT strike, ce_oi, pe_oi, ce_volume, pe_volume, ce_iv, pe_iv
                FROM strikes WHERE poll_id = ?
                ORDER BY strike
                """,
                conn,
                params=(poll_id,),
            )

    def fetch_last_two_poll_ids(self, symbol: str, expiry: str) -> list[int]:
        with self._conn() as conn:
            cur = conn.execute(
                """
                SELECT id FROM polls
                WHERE symbol = ? AND expiry = ?
                ORDER BY fetched_at DESC
                LIMIT 2
                """,
                (symbol.upper(), expiry),
            )
            return [int(r[0]) for r in cur.fetchall()]

    def export_recent_csv(self, symbol: str, expiry: str, hours: float, out_path: Path) -> int:
        """Export polls from last `hours` to CSV; returns row count."""
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        with self._conn() as conn:
            df = pd.read_sql_query(
                """
                SELECT * FROM polls
                WHERE symbol = ? AND expiry = ? AND fetched_at >= ?
                ORDER BY fetched_at ASC
                """,
                conn,
                params=(symbol.upper(), expiry, cutoff),
            )
        out_path.parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(out_path, index=False)
        return len(df)

    def strikes_with_deltas(self, symbol: str, expiry: str) -> pd.DataFrame:
        """Latest band strikes with ΔCE OI and ΔPE OI vs previous poll."""
        ids = self.fetch_last_two_poll_ids(symbol, expiry)
        if not ids:
            return pd.DataFrame()
        cur = self.fetch_latest_strikes(ids[0])
        if len(ids) < 2:
            out = cur.copy()
            out["dce_oi"] = 0
            out["dpe_oi"] = 0
            return out
        prev = self.fetch_latest_strikes(ids[1])
        merged = cur.merge(prev, on="strike", how="outer", suffixes=("_cur", "_prev"))
        merged["ce_oi_cur"] = merged["ce_oi_cur"].fillna(0)
        merged["ce_oi_prev"] = merged["ce_oi_prev"].fillna(0)
        merged["pe_oi_cur"] = merged["pe_oi_cur"].fillna(0)
        merged["pe_oi_prev"] = merged["pe_oi_prev"].fillna(0)
        out = pd.DataFrame(
            {
                "strike": merged["strike"],
                "ce_oi": merged["ce_oi_cur"].astype(int),
                "pe_oi": merged["pe_oi_cur"].astype(int),
                "dce_oi": (merged["ce_oi_cur"] - merged["ce_oi_prev"]).astype(int),
                "dpe_oi": (merged["pe_oi_cur"] - merged["pe_oi_prev"]).astype(int),
                "ce_volume": merged["ce_volume_cur"].fillna(0).astype(int),
                "pe_volume": merged["pe_volume_cur"].fillna(0).astype(int),
            }
        )
        return out.sort_values("strike").reset_index(drop=True)
