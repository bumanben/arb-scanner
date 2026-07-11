"""Fee-adjusted gap computation for a matched pair.

For each pair we check BOTH directions every cycle:
  Direction A ("K_yes/P_no"): buy YES on Kalshi + buy NO on Polymarket
  Direction B ("P_yes/K_no"): buy YES on Polymarket + buy NO on Kalshi

net_edge = 1.00 - (yes_ask + no_ask + taker fees on both legs)

Positive net_edge is only a CANDIDATE arb: it still assumes (1) the pair
truly settles identically, (2) both top-of-book sizes are real and you
get both fills (leg risk), (3) the fee model is current. The point of
the project is measuring how often candidates survive that gauntlet.
"""

from __future__ import annotations

from datetime import datetime, timezone

from .fees import POLYMARKET_SPORTS_EXPONENT, POLYMARKET_SPORTS_RATE, round_trip_fees
from .models import GapObservation, MatchedPair, NormalizedBook


def compute_gaps(
    pair: MatchedPair,
    kalshi_book: NormalizedBook,
    polymarket_book: NormalizedBook,
    polymarket_rate: float = POLYMARKET_SPORTS_RATE,
    polymarket_exponent: float = POLYMARKET_SPORTS_EXPONENT,
) -> list[GapObservation]:
    now = datetime.now(timezone.utc)
    out: list[GapObservation] = []

    # Prefer the fee params the market itself reported at discovery time
    # (Gamma feeSchedule); the arguments are only the fallback.
    if pair.polymarket.taker_fee_rate is not None:
        polymarket_rate = pair.polymarket.taker_fee_rate
        polymarket_exponent = pair.polymarket.taker_fee_exponent

    directions = [
        ("K_yes/P_no", kalshi_book.best_yes_ask(), "kalshi",
         polymarket_book.best_no_ask(), "polymarket"),
        ("P_yes/K_no", polymarket_book.best_yes_ask(), "polymarket",
         kalshi_book.best_no_ask(), "kalshi"),
    ]

    for name, yes_lvl, yes_venue, no_lvl, no_venue in directions:
        if yes_lvl is None or no_lvl is None:
            continue  # one side has no displayed liquidity
        gross = yes_lvl.price + no_lvl.price
        fees = round_trip_fees(
            yes_venue, yes_lvl.price, no_venue, no_lvl.price,
            contracts=1.0,
            polymarket_rate=polymarket_rate,
            polymarket_exponent=polymarket_exponent,
        )
        net_cost = gross + fees
        out.append(
            GapObservation(
                pair_id=pair.pair_id,
                observed_at=now,
                direction=name,
                yes_price=yes_lvl.price,
                no_price=no_lvl.price,
                gross_cost=round(gross, 4),
                fees=round(fees, 4),
                net_cost=round(net_cost, 4),
                net_edge=round(1.0 - net_cost, 4),
                depth=min(yes_lvl.size, no_lvl.size),
            )
        )
    return out
