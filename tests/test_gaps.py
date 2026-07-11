"""Offline tests: fee math, Kalshi book normalization, gap directions.

Run: python -m pytest tests/ -v
These use canned fixtures so the core math is verifiable without
touching either venue's API.
"""

from arbscanner.fees import kalshi_taker_fee, polymarket_taker_fee, round_trip_fees
from arbscanner.gaps import compute_gaps
from arbscanner.matching import score_pair
from arbscanner.models import BookLevel, MarketRef, MatchedPair, NormalizedBook, Venue


def _pair() -> MatchedPair:
    k = MarketRef(venue=Venue.KALSHI, market_id="KXTEST-1", title="Team A beats Team B")
    p = MarketRef(venue=Venue.POLYMARKET, market_id="0xabc", title="Will Team A win?")
    return MatchedPair(kalshi=k, polymarket=p, confidence=0.9)


def test_kalshi_fee_peaks_at_midprice():
    # fee = ceil(0.07 * P * (1-P)) per contract, so 50c > 30c > 5c
    assert kalshi_taker_fee(0.50, 1) >= kalshi_taker_fee(0.30, 1) >= kalshi_taker_fee(0.05, 1)
    # spot value: 0.07 * 0.5 * 0.5 = 0.0175 -> ceil to 0.02
    assert kalshi_taker_fee(0.50, 1) == 0.02


def test_polymarket_sports_fee_formula():
    # sports_fees_v2 (verified 2026-07-11): fee = rate * C * (p*(1-p))^exp,
    # rate 0.05, exponent 1, NO ceil-to-cent (5-decimal rounding).
    assert polymarket_taker_fee(0.50, 1) == 0.0125
    assert polymarket_taker_fee(0.50, 100) == 1.25
    # symmetric in p <-> 1-p
    assert polymarket_taker_fee(0.30, 1) == polymarket_taker_fee(0.70, 1)
    # fee-free markets (geopolitics / feesEnabled=false) pass rate=0
    assert polymarket_taker_fee(0.50, 1, rate=0.0) == 0.0
    # minimum nonzero fee is 0.00001 USDC
    assert polymarket_taker_fee(0.0001, 0.01) == 0.00001


def test_quiz_question_two_scenario():
    """Yes 47c + No 51c = 2c gross edge; ~3c of fees kills it.

    (Kalshi fee at ~0.5 is 2c/contract after ceiling; with any fee at all
    on the other leg the net edge must be negative.)
    """
    gross_edge = round(1.0 - (0.47 + 0.51), 4)
    fees = round_trip_fees("kalshi", 0.47, "kalshi", 0.51)
    assert gross_edge == 0.02
    assert fees > gross_edge  # the trade is dead after fees


def test_gap_both_directions_and_candidate_flag():
    pair = _pair()
    kb = NormalizedBook(
        venue=Venue.KALSHI, market_id="KXTEST-1",
        yes_asks=[BookLevel(0.40, 100)], no_asks=[BookLevel(0.62, 100)],
    )
    pb = NormalizedBook(
        venue=Venue.POLYMARKET, market_id="0xabc",
        yes_asks=[BookLevel(0.45, 50)], no_asks=[BookLevel(0.50, 80)],
    )
    obs = compute_gaps(pair, kb, pb)
    assert {o.direction for o in obs} == {"K_yes/P_no", "P_yes/K_no"}

    d1 = next(o for o in obs if o.direction == "K_yes/P_no")
    # gross: 0.40 + 0.50 = 0.90 -> 10c gross edge; Kalshi fee at 0.40 is
    # ceil(0.07*0.4*0.6)=0.02, Polymarket sports fee at 0.50 is
    # 0.05*0.25=0.0125 -> net edge 0.10 - 0.0325 = 0.0675
    assert d1.gross_cost == 0.90
    assert d1.net_edge == 0.0675
    assert d1.is_candidate_arb
    assert d1.depth == 80  # min(kalshi yes size 100, poly no size 80)

    d2 = next(o for o in obs if o.direction == "P_yes/K_no")
    # gross: 0.45 + 0.62 = 1.07 -> negative edge, not a candidate
    assert not d2.is_candidate_arb


def test_per_market_fee_schedule_overrides_default():
    """A market that reported feeSchedule rate=0 must be priced fee-free
    even though the sports default is 0.05."""
    pair = _pair()
    pair.polymarket.taker_fee_rate = 0.0
    kb = NormalizedBook(
        venue=Venue.KALSHI, market_id="KXTEST-1",
        yes_asks=[BookLevel(0.40, 100)], no_asks=[BookLevel(0.62, 100)],
    )
    pb = NormalizedBook(
        venue=Venue.POLYMARKET, market_id="0xabc",
        yes_asks=[BookLevel(0.45, 50)], no_asks=[BookLevel(0.50, 80)],
    )
    d1 = next(o for o in compute_gaps(pair, kb, pb)
              if o.direction == "K_yes/P_no")
    assert d1.net_edge == 0.08  # only the 2c Kalshi leg remains


def test_yes_side_mismatch_is_vetoed():
    """Kalshi lists two markets per game with IDENTICAL titles; only
    yes_sub_title says which team YES pays on. Pairing YES=San Diego with
    a Polymarket market whose first outcome is the Blue Jays must score 0,
    while the correctly-oriented sibling must score high."""
    poly = MarketRef(
        venue=Venue.POLYMARKET, market_id="0xgame",
        title="Toronto Blue Jays vs. San Diego Padres "
              "[Toronto Blue Jays vs San Diego Padres]",
        yes_team="Toronto Blue Jays",
    )
    k_good = MarketRef(
        venue=Venue.KALSHI, market_id="KXMLBGAME-26JUL121610TORSD-TOR",
        title="Toronto vs San Diego Winner? (YES: Toronto)",
        yes_team="Toronto",
    )
    k_bad = MarketRef(
        venue=Venue.KALSHI, market_id="KXMLBGAME-26JUL121610TORSD-SD",
        title="Toronto vs San Diego Winner? (YES: San Diego)",
        yes_team="San Diego",
    )
    assert score_pair(k_bad, poly).confidence == 0.0
    assert score_pair(k_good, poly).confidence >= 0.7


def test_kalshi_bid_to_ask_inversion():
    """A NO bid at 0.55 must surface as a YES ask at 0.45."""
    from arbscanner.venues.kalshi import KalshiClient

    client = KalshiClient()
    # Monkeypatch the HTTP layer with a canned response.
    client._get = lambda path, params=None: {
        "orderbook_fp": {
            "yes_dollars": [["0.4000", "25.00"], ["0.3800", "10.00"]],
            "no_dollars": [["0.5500", "40.00"]],
        }
    }
    book = client.fetch_book("KXTEST-1")
    assert book.best_yes_ask().price == 0.45   # 1 - 0.55
    assert book.best_yes_ask().size == 40.0
    assert book.best_no_ask().price == 0.60    # 1 - 0.40 (best yes bid)
    assert book.best_no_ask().size == 25.0
