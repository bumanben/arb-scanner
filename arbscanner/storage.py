"""SQLite persistence.

Three tables:
  pairs         one row per matched pair (confidence, verification status)
  observations  every gap snapshot, both directions, every cycle
  episodes      derived: contiguous positive-net-edge runs per pair+direction,
                giving each candidate arb a first_seen/last_seen -> LIFETIME.
                Gap lifetime is the paper's headline metric.

SQLite is the right call at this scale (a few writes/sec); swap for
Postgres only if you ever fan out to many sports at high frequency.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime

from .models import GapObservation, MatchedPair

SCHEMA = """
CREATE TABLE IF NOT EXISTS pairs (
    pair_id         TEXT PRIMARY KEY,
    kalshi_id       TEXT NOT NULL,
    polymarket_id   TEXT NOT NULL,
    kalshi_title    TEXT,
    polymarket_title TEXT,
    confidence      REAL,
    match_notes     TEXT,
    human_verified  INTEGER DEFAULT 0,
    created_at      TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS observations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    pair_id     TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    direction   TEXT NOT NULL,
    yes_price   REAL, no_price REAL,
    gross_cost  REAL, fees REAL, net_cost REAL, net_edge REAL,
    depth       REAL,
    FOREIGN KEY (pair_id) REFERENCES pairs(pair_id)
);
CREATE INDEX IF NOT EXISTS idx_obs_pair_time ON observations(pair_id, observed_at);
CREATE INDEX IF NOT EXISTS idx_obs_edge ON observations(net_edge);

CREATE TABLE IF NOT EXISTS episodes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    pair_id     TEXT NOT NULL,
    direction   TEXT NOT NULL,
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    max_edge    REAL,
    max_depth   REAL,
    open        INTEGER DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_ep_open ON episodes(pair_id, direction, open);
"""


class Store:
    def __init__(self, path: str = "arb_scanner.db"):
        self.conn = sqlite3.connect(path)
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def upsert_pair(self, pair: MatchedPair) -> None:
        self.conn.execute(
            """INSERT INTO pairs
               (pair_id, kalshi_id, polymarket_id, kalshi_title,
                polymarket_title, confidence, match_notes)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(pair_id) DO UPDATE SET
                 confidence = excluded.confidence,
                 match_notes = excluded.match_notes""",
            (
                pair.pair_id, pair.kalshi.market_id, pair.polymarket.market_id,
                pair.kalshi.title, pair.polymarket.title,
                pair.confidence, pair.match_notes,
            ),
        )
        self.conn.commit()

    def record(self, obs: GapObservation) -> None:
        """Write the observation and maintain episode (lifetime) state."""
        self.conn.execute(
            """INSERT INTO observations
               (pair_id, observed_at, direction, yes_price, no_price,
                gross_cost, fees, net_cost, net_edge, depth)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                obs.pair_id, obs.observed_at.isoformat(), obs.direction,
                obs.yes_price, obs.no_price, obs.gross_cost, obs.fees,
                obs.net_cost, obs.net_edge, obs.depth,
            ),
        )

        row = self.conn.execute(
            """SELECT id, max_edge, max_depth FROM episodes
               WHERE pair_id = ? AND direction = ? AND open = 1""",
            (obs.pair_id, obs.direction),
        ).fetchone()

        if obs.is_candidate_arb:
            if row:
                self.conn.execute(
                    """UPDATE episodes SET last_seen = ?,
                       max_edge = MAX(max_edge, ?), max_depth = MAX(max_depth, ?)
                       WHERE id = ?""",
                    (obs.observed_at.isoformat(), obs.net_edge, obs.depth, row[0]),
                )
            else:
                self.conn.execute(
                    """INSERT INTO episodes
                       (pair_id, direction, first_seen, last_seen, max_edge, max_depth)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        obs.pair_id, obs.direction,
                        obs.observed_at.isoformat(), obs.observed_at.isoformat(),
                        obs.net_edge, obs.depth,
                    ),
                )
        elif row:
            self.conn.execute("UPDATE episodes SET open = 0 WHERE id = ?", (row[0],))

        self.conn.commit()

    def mark_verified(self, pair_id: str, verified: bool = True) -> None:
        self.conn.execute(
            "UPDATE pairs SET human_verified = ? WHERE pair_id = ?",
            (1 if verified else 0, pair_id),
        )
        self.conn.commit()

    def summary(self) -> dict:
        q = lambda sql: self.conn.execute(sql).fetchone()[0]  # noqa: E731
        return {
            "pairs": q("SELECT COUNT(*) FROM pairs"),
            "observations": q("SELECT COUNT(*) FROM observations"),
            "candidate_episodes": q("SELECT COUNT(*) FROM episodes"),
            "open_episodes": q("SELECT COUNT(*) FROM episodes WHERE open = 1"),
            "best_edge_seen": q("SELECT COALESCE(MAX(net_edge), 0) FROM observations"),
        }
