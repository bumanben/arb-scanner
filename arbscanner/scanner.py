"""Main polling loop.

Cycle:
  refresh matched pairs (slow, every REFRESH_PAIRS_EVERY cycles)
  for each pair: fetch both books, compute both-direction gaps, store.

Deliberately polite polling (default 15s). Respect both venues' rate
limits; you are a guest on public endpoints. When you want in-play
resolution later, move to their websockets - the storage schema
doesn't change.
"""

from __future__ import annotations

import logging
import time

from .fees import POLYMARKET_SPORTS_RATE
from .gaps import compute_gaps
from .matching import match_markets
from .models import MatchedPair
from .storage import Store
from .venues.kalshi import DEFAULT_SPORTS_SERIES, KalshiClient
from .venues.polymarket import PolymarketClient

log = logging.getLogger(__name__)


class Scanner:
    def __init__(
        self,
        store: Store,
        kalshi_series: list[str] | None = None,
        polymarket_tag: str = "mlb",
        poll_seconds: float = 15.0,
        refresh_pairs_every: int = 40,   # ~ every 10 min at 15s polls
        min_match_confidence: float = 0.5,
        polymarket_fee_rate: float | None = None,
        polymarket_types: set[str] | None = None,
    ):
        self.store = store
        self.kalshi = KalshiClient()
        self.polymarket = PolymarketClient()
        self.kalshi_series = kalshi_series or DEFAULT_SPORTS_SERIES
        self.polymarket_tag = polymarket_tag
        self.poll_seconds = poll_seconds
        self.refresh_pairs_every = refresh_pairs_every
        self.min_match_confidence = min_match_confidence
        # Fallback taker fee rate for Polymarket markets that didn't report
        # a feeSchedule at discovery; None = the verified sports default.
        self.polymarket_fee_rate = (
            polymarket_fee_rate if polymarket_fee_rate is not None
            else POLYMARKET_SPORTS_RATE
        )
        self.polymarket_types = polymarket_types
        self.pairs: list[MatchedPair] = []

    def refresh_pairs(self) -> None:
        kalshi_markets = []
        for series in self.kalshi_series:
            try:
                kalshi_markets.extend(self.kalshi.list_open_markets(series))
            except Exception as e:
                log.warning("kalshi discovery failed for %s: %s", series, e)
        try:
            poly_markets = self.polymarket.list_sports_markets(
                tag_slug=self.polymarket_tag,
                sports_market_types=self.polymarket_types,
            )
        except Exception as e:
            log.warning("polymarket discovery failed: %s", e)
            poly_markets = []

        self.pairs = match_markets(
            kalshi_markets, poly_markets, min_confidence=self.min_match_confidence
        )
        for p in self.pairs:
            self.store.upsert_pair(p)
        log.info(
            "matched %d pairs from %d kalshi / %d polymarket markets",
            len(self.pairs), len(kalshi_markets), len(poly_markets),
        )

    def scan_once(self) -> int:
        n = 0
        for pair in self.pairs:
            try:
                kb = self.kalshi.fetch_book(pair.kalshi.market_id)
                pb = self.polymarket.fetch_book(pair.polymarket)
            except Exception as e:
                log.warning("book fetch failed for %s: %s", pair.pair_id, e)
                continue
            for obs in compute_gaps(pair, kb, pb, polymarket_rate=self.polymarket_fee_rate):
                self.store.record(obs)
                n += 1
                if obs.is_candidate_arb:
                    log.info(
                        "CANDIDATE %s %s edge=%.4f depth=%.1f (conf=%.2f%s)",
                        obs.pair_id, obs.direction, obs.net_edge, obs.depth,
                        pair.confidence,
                        "" if pair.human_verified else ", UNVERIFIED",
                    )
        return n

    def run_forever(self) -> None:
        cycle = 0
        while True:
            if cycle % self.refresh_pairs_every == 0:
                self.refresh_pairs()
            wrote = self.scan_once()
            log.debug("cycle %d: %d observations", cycle, wrote)
            cycle += 1
            time.sleep(self.poll_seconds)
