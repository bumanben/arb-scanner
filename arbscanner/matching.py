"""Cross-venue contract matching.

The single hardest correctness problem in the project. Two markets that
LOOK identical ("Yankees beat Red Sox 7/15") can settle differently:
extra-innings rules, postponement handling, different settlement sources,
"advances" vs "wins". A wrong match turns 'riskless' arbitrage into a
naked bet on the fine print.

Strategy (deliberately conservative):
  1. Extract structured features from titles: team names (via alias
     table), date hints. Fuzzy string similarity is an assist, never
     the decider.
  2. Produce a confidence score in [0, 1]. Pairs above AUTO_THRESHOLD
     still start as human_verified=False.
  3. The scanner only counts a pair's gaps as "verified" after a human
     reads both rules_text blobs and flips the flag (CLI in run_scanner).
     Unverified pairs are still logged - labeled - because 'gaps on
     near-matches' is itself a finding for the writeup.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from .models import MarketRef, MatchedPair

AUTO_THRESHOLD = 0.85

# Team alias table. Extend per sport as you go; this is the file that
# absorbs the real-world messiness ("NYY", "N.Y. Yankees", "Yankees").
#
# Full MLB, built 2026-07-11 against LIVE data from both venues:
#   Kalshi KXMLBGAME yes_sub_title spellings (city-style, with quirks:
#     "Chicago C"/"Chicago WS", "Los Angeles A"/"Los Angeles D",
#     "New York M"/"New York Y", "A's", "St. Louis"),
#   Polymarket moneyline outcomes (full names: "Tampa Bay Rays").
# Rules of thumb: never add a bare shared-city alias ("chicago",
# "new york", "los angeles"); skip abbreviations that are English words
# ("was" for Washington); word-boundary matching keeps "chicago c" from
# firing inside "chicago cubs" (no boundary before "ubs").
TEAM_ALIASES: dict[str, set[str]] = {
    # AL East
    "yankees": {"yankees", "new york yankees", "nyy", "ny yankees", "new york y"},
    "red sox": {"red sox", "boston red sox", "bos", "boston"},
    "blue jays": {"blue jays", "toronto blue jays", "tor", "toronto"},
    "orioles": {"orioles", "baltimore orioles", "bal", "baltimore"},
    "rays": {"rays", "tampa bay rays", "tb", "tampa bay"},
    # AL Central
    "guardians": {"guardians", "cleveland guardians", "cle", "cleveland"},
    "tigers": {"tigers", "detroit tigers", "det", "detroit"},
    "royals": {"royals", "kansas city royals", "kc", "kansas city"},
    "twins": {"twins", "minnesota twins", "min", "minnesota"},
    "white sox": {"white sox", "chicago white sox", "cws", "chicago ws"},
    # AL West
    "astros": {"astros", "houston astros", "hou", "houston"},
    "mariners": {"mariners", "seattle mariners", "sea", "seattle"},
    "rangers": {"rangers", "texas rangers", "tex", "texas"},
    "angels": {"angels", "los angeles angels", "laa", "la angels", "los angeles a"},
    "athletics": {"athletics", "oakland athletics", "a's", "oak", "oakland"},
    # NL East
    "mets": {"mets", "new york mets", "nym", "ny mets", "new york m"},
    "braves": {"braves", "atlanta braves", "atl", "atlanta"},
    "phillies": {"phillies", "philadelphia phillies", "phi", "philadelphia"},
    "marlins": {"marlins", "miami marlins", "mia", "miami"},
    "nationals": {"nationals", "washington nationals", "wsh", "washington"},
    # NL Central
    "cubs": {"cubs", "chicago cubs", "chc", "chicago c"},
    "cardinals": {"cardinals", "st. louis cardinals", "stl", "st. louis", "st louis"},
    "brewers": {"brewers", "milwaukee brewers", "mil", "milwaukee"},
    "pirates": {"pirates", "pittsburgh pirates", "pit", "pittsburgh"},
    "reds": {"reds", "cincinnati reds", "cin", "cincinnati"},
    # NL West
    "dodgers": {"dodgers", "los angeles dodgers", "lad", "la dodgers", "los angeles d"},
    "padres": {"padres", "san diego padres", "sd", "san diego"},
    "giants": {"giants", "san francisco giants", "sf", "san francisco"},
    "diamondbacks": {"diamondbacks", "arizona diamondbacks", "d-backs", "dbacks",
                     "ari", "az", "arizona"},
    "rockies": {"rockies", "colorado rockies", "col", "colorado"},
}

_CANON = {alias: canon for canon, aliases in TEAM_ALIASES.items() for alias in aliases}


def _extract_teams(title: str) -> set[str]:
    t = title.lower()
    found = set()
    for alias, canon in _CANON.items():
        if re.search(rf"\b{re.escape(alias)}\b", t):
            found.add(canon)
    return found


def _extract_date_tokens(title: str) -> set[str]:
    """Cheap date hints: '7/15', 'jul 15', '2026-07-15' -> normalized tokens."""
    t = title.lower()
    tokens = set()
    for m in re.finditer(r"\b(\d{1,2})[/-](\d{1,2})\b", t):
        tokens.add(f"{int(m.group(1))}/{int(m.group(2))}")
    months = "jan feb mar apr may jun jul aug sep oct nov dec".split()
    for i, mon in enumerate(months, start=1):
        for m in re.finditer(rf"\b{mon}[a-z]*\.?\s+(\d{{1,2}})\b", t):
            tokens.add(f"{i}/{int(m.group(1))}")
    return tokens


@dataclass
class MatchScore:
    confidence: float
    notes: str


def _canon_team(label: str) -> str:
    """Canonical team for a short label like 'San Diego' or
    'Toronto Blue Jays'; '' if zero or multiple teams found."""
    teams = _extract_teams(label)
    return next(iter(teams)) if len(teams) == 1 else ""


def score_pair(a: MarketRef, b: MarketRef) -> MatchScore:
    """Score how likely two markets settle identically. Conservative."""
    teams_a, teams_b = _extract_teams(a.title), _extract_teams(b.title)
    dates_a, dates_b = _extract_date_tokens(a.title), _extract_date_tokens(b.title)
    fuzzy = SequenceMatcher(None, a.title.lower(), b.title.lower()).ratio()

    notes = []
    score = 0.0

    # Orientation: when both venues say which team YES pays out on
    # (Kalshi yes_sub_title, Polymarket outcomes[0]), a mismatch means the
    # contracts are OPPOSITE sides of the same game - title similarity is
    # maximal, settlement is inverted, and treating it as a match turns
    # the 'arb' into paying both spreads to hold a guaranteed loser.
    # Hard veto; the mirrored economics are already covered because
    # compute_gaps checks both directions of the correctly-oriented pair.
    yes_a, yes_b = _canon_team(a.yes_team), _canon_team(b.yes_team)
    if yes_a and yes_b:
        if yes_a != yes_b:
            return MatchScore(
                confidence=0.0,
                notes=f"YES-SIDE MISMATCH: {yes_a} vs {yes_b} - opposite "
                      "sides of the same event, not a match",
            )
        score += 0.15
        notes.append(f"YES sides agree: {yes_a}")

    if teams_a and teams_a == teams_b:
        score += 0.55
        notes.append(f"teams match: {sorted(teams_a)}")
    elif teams_a & teams_b:
        score += 0.25
        notes.append(f"partial team overlap: {sorted(teams_a & teams_b)}")

    # Event times (UTC from both venues) beat date tokens scraped from
    # titles - Kalshi game titles carry no date at all, and its
    # close_time is days after the game. Beware the semantics gap:
    # Kalshi's occurrence_datetime is ~game END while Polymarket's
    # gameStartTime is the start, so genuine same-game pairs sit ~3h
    # apart; hence the 6h window. KNOWN LIMIT: a doubleheader (two games,
    # same teams, same day, ~5h apart) can fall inside the window for
    # the wrong game - exactly the fine print the human verification
    # step exists to catch.
    if a.event_time and b.event_time:
        delta_h = abs((a.event_time - b.event_time).total_seconds()) / 3600.0
        if delta_h <= 6.0:
            score += 0.25
            notes.append(f"event times agree ({delta_h:.1f}h apart)")
        elif delta_h > 20.0:
            score -= 0.6  # different days => different games
            notes.append(f"EVENT TIME MISMATCH ({delta_h:.0f}h apart)")
        else:
            notes.append(f"event times {delta_h:.1f}h apart; verify")
    elif dates_a and dates_b:
        if dates_a & dates_b:
            score += 0.25
            notes.append(f"date match: {sorted(dates_a & dates_b)}")
        else:
            score -= 0.4  # explicit date disagreement is a strong veto
            notes.append("DATE MISMATCH - likely different games")
    else:
        notes.append("no event times or date tokens; verify close times")

    score += 0.20 * fuzzy
    notes.append(f"fuzzy title sim: {fuzzy:.2f}")

    # Red-flag settlement words that often mean non-equivalent contracts.
    for word in ("advance", "series", "spread", "by more than", "at least"):
        if (word in a.title.lower()) != (word in b.title.lower()):
            score -= 0.3
            notes.append(f"asymmetric qualifier: '{word}'")

    return MatchScore(confidence=max(0.0, min(1.0, score)), notes="; ".join(notes))


def match_markets(
    kalshi_markets: list[MarketRef],
    polymarket_markets: list[MarketRef],
    min_confidence: float = 0.5,
) -> list[MatchedPair]:
    """Greedy best-match: for each Kalshi market, best Polymarket candidate."""
    pairs: list[MatchedPair] = []
    for km in kalshi_markets:
        best: tuple[float, MarketRef, str] | None = None
        for pm in polymarket_markets:
            s = score_pair(km, pm)
            if best is None or s.confidence > best[0]:
                best = (s.confidence, pm, s.notes)
        if best and best[0] >= min_confidence:
            pairs.append(
                MatchedPair(
                    kalshi=km,
                    polymarket=best[1],
                    confidence=best[0],
                    match_notes=best[2],
                )
            )
    return pairs
