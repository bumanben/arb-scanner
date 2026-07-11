# Cross-Venue Divergence Scanner

Measures fee-adjusted price divergences between Kalshi and Polymarket
sports markets: how often gaps exist, how wide, how deep, and how long
they live before closing. Read-only, no credentials required.

## Setup

```bash
pip install -r requirements.txt
python -m pytest tests/ -v        # verify the math offline first
```

## First run (do these in order)

1. **Verify fee schedules** against both venues' current published docs,
   then update `arbscanner/fees.py` and its `FEE_SCHEDULE_VERIFIED` date.
   Wrong fees = fake findings. This is non-negotiable.
2. **Find the real Kalshi series tickers** for the sports you want
   (browse kalshi.com, read tickers off market URLs, or GET /series) and
   pass them via `--series`. The defaults in `venues/kalshi.py` are
   placeholders.
3. **Fill out the team alias table** in `arbscanner/matching.py` for your
   sport (full MLB is ~30 rows). Match coverage lives and dies here.
4. Start scanning:

```bash
python run_scanner.py run --tag mlb --series KXMLBGAME --poll 15 --pm-types moneyline
```

(`--pm-types moneyline` keeps Polymarket discovery to game-winner
markets; without it the mlb tag drags in ~1400 player props, spreads,
and totals that can only produce junk matches.)

5. In another terminal, review matches and verify settlement equivalence:

```bash
python run_scanner.py pairs            # list matches by confidence
python run_scanner.py rules PAIR_ID    # checklist for reading both rulebooks
python run_scanner.py verify PAIR_ID   # only after reading both
python run_scanner.py stats            # dataset summary + top episodes
```

## What the data answers (the writeup outline)

- Distribution of gross and net (fee-adjusted) gaps across pairs
- % of observations with positive net edge, split verified vs unverified
- **Episode lifetimes**: how long does a candidate arb persist? (headline)
- Depth: how many contracts do candidates actually support?
- Timing: do episodes cluster pre-game vs in-play vs market open?
- Lead/lag: which venue's price moves first? (stage-2 extension —
  requires storing mid prices per venue per cycle; schema supports it)

## Honest-methodology notes (put these in the paper)

- Top-of-book only for now; walking full depth is a listed extension.
- Polling at 15s undercounts short-lived episodes — report lifetimes as
  right-censored at the poll interval, and say so.
- Positive net edge is a *candidate*: it assumes settlement equivalence
  (hence the human-verification workflow), simultaneous fills (leg risk),
  and current fee schedules.
- Unverified pairs are logged and labeled, not dropped: "apparent arbs on
  non-equivalent contracts" is itself a finding.

## Structure

```
arbscanner/
  models.py        normalized types (books, pairs, gap observations)
  fees.py          per-venue taker fee models  <- verify before trusting
  venues/
    kalshi.py      public REST client + bid->ask normalization
    polymarket.py  Gamma discovery + CLOB books
  matching.py      contract matcher w/ confidence + human verification
  gaps.py          both-direction fee-adjusted gap math
  storage.py       SQLite: pairs, observations, episodes (lifetimes)
run_scanner.py     CLI: run / pairs / rules / verify / stats
tests/             offline fixtures for fee + normalization math
```
