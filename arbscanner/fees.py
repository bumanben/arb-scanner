"""Per-venue taker fee models.

This module is deliberately the most-commented file in the project,
because fee accuracy is the difference between measuring real arbitrage
and hallucinating it. Both venues' fee schedules change; before trusting
any output, re-verify the formulas against the venues' CURRENT published
fee schedules and update the constants here. Record the verification date.

FEE_SCHEDULE_VERIFIED: 2026-07-11

Verification sources (all checked 2026-07-11):
  Kalshi:     kalshi.com/fee-schedule (interactive table, "7.7.26 update").
              Standard fee = taker only, multiplier 1, range $0.07-$1.75
              per 100 contracts, i.e. ceil-to-cent of 0.07*C*P*(1-P).
              KXMLBGAME ("Professional Baseball Game") uses the STANDARD
              taker multiplier (1) but ALSO charges maker fees
              ($0.02-$0.44 per 100 ~= a 0.0175 rate). We model taker legs
              only, so maker fees do not enter round_trip_fees.
  Polymarket: docs.polymarket.com/trading/fees and the help-center
              "Trading Fees" article, cross-checked against live Gamma
              /events market blobs, which carry per-market
              feeSchedule = {rate, exponent, takerOnly, rebateRate}
              (feeType "sports_fees_v2" on MLB, rate=0.05, exponent=1).
              Formula: fee = rate * C * (p*(1-p))^exponent, charged to
              takers only, in USDC, rounded to 5 decimals, minimum
              0.00001 when nonzero. Geopolitics remains fee-free; sports
              markets created on/after 2026-03-30 are fee-bearing.
              The old "0 bps on everything" assumption is DEAD - prefer
              the per-market feeSchedule captured at discovery time.
"""

from __future__ import annotations

import math

# Fallbacks used when a venue/market doesn't tell us its own rate.
KALSHI_DEFAULT_RATE = 0.07          # standard series multiplier 1
POLYMARKET_SPORTS_RATE = 0.05       # sports_fees_v2, verified 2026-07-11
POLYMARKET_SPORTS_EXPONENT = 1.0


def kalshi_taker_fee(price: float, contracts: float, rate: float = KALSHI_DEFAULT_RATE) -> float:
    """Kalshi's published general taker fee formula:

        fee = ceil_to_cent( rate * C * P * (1 - P) )

    where P is the execution price in dollars and C the contract count.
    The P*(1-P) term is why fees peak at 50c and vanish toward the tails.
    89 series carry non-standard fees (different multipliers, maker fees,
    or no fees) - see kalshi.com/fee-schedule. KXMLBGAME is standard for
    takers (multiplier 1); its maker fees don't apply to our taker legs.
    """
    raw = rate * contracts * price * (1.0 - price)
    # Kalshi rounds up to the next cent.
    return math.ceil(raw * 100) / 100.0


def polymarket_taker_fee(
    price: float,
    contracts: float,
    rate: float = POLYMARKET_SPORTS_RATE,
    exponent: float = POLYMARKET_SPORTS_EXPONENT,
) -> float:
    """Polymarket taker fee (fee-bearing markets, e.g. sports_fees_v2):

        fee = rate * C * (p * (1 - p)) ^ exponent      [USDC]

    Same peaked-at-50c shape as Kalshi but WITHOUT the ceil-to-cent step:
    Polymarket rounds to 5 decimals with a 0.00001 USDC minimum.
    Makers pay nothing (takerOnly=true) and earn a rebate - irrelevant
    here because both our legs are taker legs.

    Prefer per-market (rate, exponent) captured from Gamma's feeSchedule
    at discovery time over these defaults; rate=0 markets (geopolitics,
    grandfathered) simply pass rate=0.

    Non-fee frictions this module does NOT model: Polygon gas (negligible
    via operator), USDC on/off ramp costs, withdrawal friction. For a
    paper, mention them; for live trading, measure them.
    """
    if rate <= 0.0:
        return 0.0
    raw = rate * contracts * (price * (1.0 - price)) ** exponent
    if raw <= 0.0:
        return 0.0
    return max(round(raw, 5), 0.00001)


def round_trip_fees(
    yes_venue: str,
    yes_price: float,
    no_venue: str,
    no_price: float,
    contracts: float = 1.0,
    polymarket_rate: float = POLYMARKET_SPORTS_RATE,
    polymarket_exponent: float = POLYMARKET_SPORTS_EXPONENT,
) -> float:
    """Total taker fees for buying YES on one venue and NO on the other.

    Settlement fees: as of 2026-07-11 Kalshi does not charge one on
    standard markets and Polymarket does not either - re-VERIFY on each
    fee-schedule refresh, because a settlement fee hits the winning leg
    of every 'riskless' pair.
    """
    total = 0.0
    for venue, price in ((yes_venue, yes_price), (no_venue, no_price)):
        if venue == "kalshi":
            total += kalshi_taker_fee(price, contracts)
        elif venue == "polymarket":
            total += polymarket_taker_fee(
                price, contracts, rate=polymarket_rate, exponent=polymarket_exponent
            )
        else:
            raise ValueError(f"unknown venue: {venue}")
    return total
