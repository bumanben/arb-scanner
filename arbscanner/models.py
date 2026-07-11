"""Core data models for the cross-venue divergence scanner.

Everything downstream (matching, gap math, storage) speaks in these
normalized types so venue quirks stay quarantined inside the clients.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Optional


class Venue(str, Enum):
    KALSHI = "kalshi"
    POLYMARKET = "polymarket"


@dataclass
class BookLevel:
    """One price level: price in dollars (0-1), size in contracts."""

    price: float
    size: float


@dataclass
class NormalizedBook:
    """A venue-agnostic view of one binary market's executable liquidity.

    yes_asks: levels at which you can BUY YES right now (best first).
    no_asks:  levels at which you can BUY NO right now (best first).

    Note on Kalshi: its orderbook endpoint returns yes *bids* and no *bids*
    only. In a binary market a NO bid at price p is exactly a YES ask at
    (1 - p) for the same size, so the client derives asks from the opposite
    side's bids. Polymarket returns explicit asks per outcome token.
    """

    venue: Venue
    market_id: str
    yes_asks: list[BookLevel] = field(default_factory=list)
    no_asks: list[BookLevel] = field(default_factory=list)
    fetched_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc)
    )

    def best_yes_ask(self) -> Optional[BookLevel]:
        return self.yes_asks[0] if self.yes_asks else None

    def best_no_ask(self) -> Optional[BookLevel]:
        return self.no_asks[0] if self.no_asks else None


@dataclass
class MarketRef:
    """A single binary market on a single venue."""

    venue: Venue
    market_id: str          # Kalshi ticker or Polymarket condition_id
    title: str
    yes_token_id: str = ""  # Polymarket only: CLOB token id for YES
    no_token_id: str = ""   # Polymarket only: CLOB token id for NO
    close_time: Optional[datetime] = None
    rules_text: str = ""    # settlement rules blob, kept for fine-print audit
    # What buying "YES" means, when the venue tells us: Kalshi yes_sub_title
    # ("San Diego"), or Polymarket outcomes[0] for team-vs-team markets.
    # Empty when YES is a literal yes ("Will X win?"). The matcher uses this
    # to veto pairs whose YES sides are opposite teams of the same game.
    yes_team: str = ""
    # Underlying event start (game time, UTC) when the venue exposes it:
    # Kalshi occurrence_datetime, Polymarket gameStartTime. Far more
    # reliable for same-game checks than date tokens scraped from titles.
    event_time: Optional[datetime] = None
    # Per-market taker fee params captured at discovery (Polymarket
    # feeSchedule). None = unknown, fall back to the venue default.
    taker_fee_rate: Optional[float] = None
    taker_fee_exponent: float = 1.0


@dataclass
class MatchedPair:
    """Two markets asserted to settle identically, with our confidence."""

    kalshi: MarketRef
    polymarket: MarketRef
    confidence: float                 # 0-1 from the matcher
    match_notes: str = ""             # why we think they match
    human_verified: bool = False      # flipped after manual rules review

    @property
    def pair_id(self) -> str:
        return f"{self.kalshi.market_id}|{self.polymarket.market_id}"


@dataclass
class GapObservation:
    """One snapshot of the fee-adjusted cross-venue gap for a pair.

    Direction A: buy YES on Kalshi + buy NO on Polymarket.
    Direction B: buy YES on Polymarket + buy NO on Kalshi.
    gross_cost = yes_price + no_price (per $1 payout).
    net_cost   = gross_cost + estimated taker fees on both legs.
    net_edge   = 1.0 - net_cost  (positive => candidate arb).
    depth      = executable contracts at the quoted top-of-book prices
                 (min of the two legs' displayed sizes).
    """

    pair_id: str
    observed_at: datetime
    direction: str            # "K_yes/P_no" or "P_yes/K_no"
    yes_price: float
    no_price: float
    gross_cost: float
    fees: float
    net_cost: float
    net_edge: float
    depth: float

    @property
    def is_candidate_arb(self) -> bool:
        return self.net_edge > 0
