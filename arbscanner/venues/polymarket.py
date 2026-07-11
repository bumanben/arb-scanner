"""Polymarket public client.

Two services, both public for reads:
  Gamma  https://gamma-api.polymarket.com  -> discovery (/events, /markets)
  CLOB   https://clob.polymarket.com       -> order books (/book?token_id=)

Identifier map (the classic gotcha):
  condition_id  -> identifies the market
  clobTokenIds  -> two token ids per binary market: [YES, NO] outcomes
Order books are per-TOKEN. Buying YES = taking asks on the YES token's
book; buying NO = taking asks on the NO token's book.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime

import requests

from ..models import BookLevel, MarketRef, NormalizedBook, Venue

log = logging.getLogger(__name__)

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"


class PolymarketClient:
    def __init__(self, session: requests.Session | None = None, timeout: float = 10.0):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "arb-scanner-research/0.1")
        self.timeout = timeout

    def _get(self, base: str, path: str, params: dict | None = None):
        resp = self.session.get(f"{base}{path}", params=params, timeout=self.timeout)
        resp.raise_for_status()
        return resp.json()

    def list_sports_markets(
        self,
        tag_slug: str = "sports",
        limit: int = 100,
        max_pages: int = 20,
        sports_market_types: set[str] | None = None,
    ) -> list[MarketRef]:
        """Active, unresolved markets under a tag (e.g. 'sports', 'mlb').

        Gamma /markets supports offset pagination and tag filtering by slug
        via the related events; the simplest robust approach is filtering
        markets by tag_id, but tag ids shift - so we go through /events
        with the tag slug and flatten their binary markets.

        sports_market_types filters on Gamma's sportsMarketType field
        ('moneyline', 'spreads', 'totals', 'nrfi', ...). Under the 'mlb'
        tag (checked 2026-07-11) game winners are 'moneyline'; player
        props alone are ~1400 markets, so filtering matters for both
        speed and match quality. None = keep everything.
        """
        out: list[MarketRef] = []
        offset = 0
        for _ in range(max_pages):
            events = self._get(
                GAMMA,
                "/events",
                {
                    "active": "true",
                    "closed": "false",
                    "tag_slug": tag_slug,
                    "limit": limit,
                    "offset": offset,
                },
            )
            if not events:
                break
            for ev in events:
                for m in ev.get("markets", []) or []:
                    if sports_market_types is not None:
                        if (m.get("sportsMarketType") or "") not in sports_market_types:
                            continue
                    ref = _to_ref(m, event_title=ev.get("title", ""))
                    if ref is not None:
                        out.append(ref)
            if len(events) < limit:
                break
            offset += limit
        return out

    def fetch_book(self, ref: MarketRef) -> NormalizedBook:
        """Order books for both outcome tokens, normalized to buy-side asks."""
        yes_asks = self._token_asks(ref.yes_token_id)
        no_asks = self._token_asks(ref.no_token_id)
        return NormalizedBook(
            venue=Venue.POLYMARKET,
            market_id=ref.market_id,
            yes_asks=yes_asks,
            no_asks=no_asks,
        )

    def _token_asks(self, token_id: str) -> list[BookLevel]:
        if not token_id:
            return []
        data = self._get(CLOB, "/book", {"token_id": token_id})
        asks = data.get("asks", []) or []
        levels = []
        for a in asks:
            try:
                levels.append(BookLevel(price=float(a["price"]), size=float(a["size"])))
            except (KeyError, TypeError, ValueError):
                continue
        return sorted(levels, key=lambda l: l.price)


def _to_ref(m: dict, event_title: str = "") -> MarketRef | None:
    """Convert a Gamma market blob to a MarketRef; None if not clean binary."""
    condition_id = m.get("conditionId") or m.get("condition_id")
    if not condition_id:
        return None

    token_ids = m.get("clobTokenIds") or m.get("clob_token_ids") or []
    if isinstance(token_ids, str):  # Gamma often returns this as a JSON string
        try:
            token_ids = json.loads(token_ids)
        except json.JSONDecodeError:
            token_ids = []
    if len(token_ids) != 2:
        return None

    outcomes = m.get("outcomes") or []
    if isinstance(outcomes, str):
        try:
            outcomes = json.loads(outcomes)
        except json.JSONDecodeError:
            outcomes = []
    # clobTokenIds align with outcomes: token[0] pays out iff outcomes[0]
    # happens. For team-vs-team markets outcomes are team names - record
    # outcomes[0] as the YES side so the matcher can orient the pair.
    # For literal ["Yes","No"] markets the question itself is the YES side.
    yes_token, no_token = token_ids[0], token_ids[1]
    yes_team = ""
    if (
        outcomes
        and len(outcomes) == 2
        and {str(o).strip().lower() for o in outcomes} != {"yes", "no"}
    ):
        yes_team = str(outcomes[0])

    title = m.get("question") or m.get("title") or event_title
    if outcomes and len(outcomes) == 2:
        title = f"{title} [{outcomes[0]} vs {outcomes[1]}]"

    # Per-market fee params (verified live 2026-07-11: sports markets carry
    # feeSchedule={'rate':0.05,'exponent':1,'takerOnly':True,...}).
    fee_rate = None
    fee_exponent = 1.0
    fs = m.get("feeSchedule")
    if isinstance(fs, str):
        try:
            fs = json.loads(fs)
        except json.JSONDecodeError:
            fs = None
    if isinstance(fs, dict) and "rate" in fs:
        try:
            fee_rate = float(fs["rate"])
            fee_exponent = float(fs.get("exponent", 1.0))
        except (TypeError, ValueError):
            fee_rate, fee_exponent = None, 1.0
    elif m.get("feesEnabled") is False:
        fee_rate = 0.0

    return MarketRef(
        venue=Venue.POLYMARKET,
        market_id=condition_id,
        title=title,
        yes_token_id=str(yes_token),
        no_token_id=str(no_token),
        rules_text=m.get("description", "") or "",
        yes_team=yes_team,
        event_time=_parse_time(m.get("gameStartTime")),
        taker_fee_rate=fee_rate,
        taker_fee_exponent=fee_exponent,
    )


def _parse_time(value: str | None) -> datetime | None:
    """Gamma timestamps come as '2026-07-12 20:10:00+00' or ISO-with-Z;
    Python <3.11 fromisoformat chokes on both variants, so normalize."""
    if not value:
        return None
    v = value.strip().replace("Z", "+00:00")
    v = re.sub(r"([+-]\d{2})$", r"\1:00", v)
    try:
        return datetime.fromisoformat(v)
    except ValueError:
        return None
