"""Kalshi public market-data client (no auth required for reads).

Base: https://external-api.kalshi.com/trade-api/v2
Docs: https://docs.kalshi.com

Endpoints used:
  GET /markets?series_ticker=...&status=open   -> market discovery
  GET /markets/{ticker}/orderbook              -> displayed depth

Kalshi orderbook semantics (important): the endpoint returns YES *bids*
and NO *bids* only. In a binary market, a NO bid at price p is the same
executable liquidity as a YES ask at (1 - p). We derive asks accordingly
so the rest of the pipeline only ever thinks in "price to buy right now".
"""

from __future__ import annotations

import logging
from datetime import datetime

import requests

from ..models import BookLevel, MarketRef, NormalizedBook, Venue

log = logging.getLogger(__name__)

BASE = "https://external-api.kalshi.com/trade-api/v2"

# Series tickers for sports you care about. Discover more via GET /series
# or by browsing kalshi.com and reading tickers off market URLs.
# KXMLBGAME verified live 2026-07-11: "Professional Baseball Game",
# two markets per game (one per team; yes_sub_title names the YES team,
# titles are identical for both), ticker embeds the game date/teams
# (KXMLBGAME-26JUL121610TORSD-TOR), occurrence_datetime is the game
# start in UTC. NOTE close_time is ~3 days AFTER the game (settlement
# buffer) - never use it as a game-date signal.
DEFAULT_SPORTS_SERIES = [
    "KXMLBGAME",   # MLB single-game winners (verified 2026-07-11)
]


class KalshiClient:
    def __init__(self, session: requests.Session | None = None, timeout: float = 10.0):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "arb-scanner-research/0.1")
        self.timeout = timeout

    def _get(self, path: str, params: dict | None = None) -> dict:
        resp = self.session.get(f"{BASE}{path}", params=params, timeout=self.timeout)
        resp.raise_for_status()
        return resp.json()

    def list_open_markets(self, series_ticker: str, limit: int = 200) -> list[MarketRef]:
        """All open markets in a series, paginated via cursor."""
        out: list[MarketRef] = []
        cursor = None
        while True:
            params = {"series_ticker": series_ticker, "status": "open", "limit": limit}
            if cursor:
                params["cursor"] = cursor
            data = self._get("/markets", params)
            for m in data.get("markets", []):
                yes_team = m.get("yes_sub_title", "") or ""
                title = m.get("title", "") or yes_team
                if yes_team:
                    # Both markets of a game share one title; surface the
                    # YES side for humans reviewing the pairs list.
                    title = f"{title} (YES: {yes_team})"
                out.append(
                    MarketRef(
                        venue=Venue.KALSHI,
                        market_id=m["ticker"],
                        title=title,
                        close_time=_parse_time(m.get("close_time")),
                        rules_text=(m.get("rules_primary", "") or "")
                        + " "
                        + (m.get("rules_secondary", "") or ""),
                        yes_team=yes_team,
                        # NOT the game start: observed live (2026-07-11),
                        # occurrence_datetime == expected_expiration_time ==
                        # roughly game END (start + ~3h). Polymarket's
                        # gameStartTime is the true start, so same-game
                        # pairs sit ~3h apart - the matcher's same-event
                        # window must stay wide enough to absorb that.
                        event_time=_parse_time(
                            m.get("occurrence_datetime")
                            or m.get("expected_expiration_time")
                        ),
                    )
                )
            cursor = data.get("cursor")
            if not cursor:
                break
        return out

    def fetch_book(self, ticker: str) -> NormalizedBook:
        """Fetch and normalize the order book for one market.

        Response shape (fixed-point dollars variant):
          {"orderbook_fp": {"yes_dollars": [[price, size], ...],
                            "no_dollars":  [[price, size], ...]}}
        Both sides are BIDS. We convert:
          YES asks = [(1 - p, size) for each NO bid], best (lowest) first
          NO asks  = [(1 - p, size) for each YES bid], best first
        """
        data = self._get(f"/markets/{ticker}/orderbook")
        ob = data.get("orderbook_fp") or data.get("orderbook") or {}
        yes_bids = _levels(ob.get("yes_dollars") or ob.get("yes") or [])
        no_bids = _levels(ob.get("no_dollars") or ob.get("no") or [])

        yes_asks = sorted(
            (BookLevel(price=round(1.0 - lvl.price, 4), size=lvl.size) for lvl in no_bids),
            key=lambda l: l.price,
        )
        no_asks = sorted(
            (BookLevel(price=round(1.0 - lvl.price, 4), size=lvl.size) for lvl in yes_bids),
            key=lambda l: l.price,
        )
        return NormalizedBook(
            venue=Venue.KALSHI, market_id=ticker, yes_asks=yes_asks, no_asks=no_asks
        )


def _levels(raw: list) -> list[BookLevel]:
    out = []
    for item in raw:
        try:
            price, size = float(item[0]), float(item[1])
        except (TypeError, ValueError, IndexError):
            continue
        # Older integer-cents variants: normalize 1-99 -> dollars.
        if price > 1.0:
            price = price / 100.0
        out.append(BookLevel(price=price, size=size))
    return out


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
