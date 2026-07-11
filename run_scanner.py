#!/usr/bin/env python3
"""CLI for the cross-venue divergence scanner.

Usage:
  python run_scanner.py run [--tag mlb] [--series KXMLBGAME ...] [--poll 15]
  python run_scanner.py pairs                # list matched pairs + confidence
  python run_scanner.py verify PAIR_ID       # mark a pair human-verified
  python run_scanner.py rules PAIR_ID        # print both rules blobs to review
  python run_scanner.py stats                # dataset summary
"""

from __future__ import annotations

import argparse
import logging
import sys

from arbscanner.scanner import Scanner
from arbscanner.storage import Store

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["run", "pairs", "verify", "rules", "stats"])
    ap.add_argument("pair_id", nargs="?", default=None)
    ap.add_argument("--db", default="arb_scanner.db")
    ap.add_argument("--tag", default="mlb", help="Polymarket tag slug")
    ap.add_argument("--series", nargs="*", default=None, help="Kalshi series tickers")
    ap.add_argument("--poll", type=float, default=15.0)
    ap.add_argument("--pm-fee-rate", type=float, default=None,
                    help="Fallback Polymarket taker fee rate for markets that "
                         "don't report a feeSchedule (fee = rate*C*p*(1-p)); "
                         "default is the verified sports rate 0.05")
    ap.add_argument("--pm-types", nargs="*", default=None,
                    help="Filter Polymarket sportsMarketType values, e.g. "
                         "'moneyline' (recommended for game-winner scans; "
                         "omit to keep every market under the tag)")
    args = ap.parse_args()

    store = Store(args.db)

    if args.command == "run":
        scanner = Scanner(
            store,
            kalshi_series=args.series,
            polymarket_tag=args.tag,
            poll_seconds=args.poll,
            polymarket_fee_rate=args.pm_fee_rate,
            polymarket_types=set(args.pm_types) if args.pm_types else None,
        )
        try:
            scanner.run_forever()
        except KeyboardInterrupt:
            print("\nstopped.", store.summary())

    elif args.command == "pairs":
        rows = store.conn.execute(
            """SELECT pair_id, confidence, human_verified, kalshi_title,
                      polymarket_title
               FROM pairs ORDER BY confidence DESC"""
        ).fetchall()
        for pid, conf, ver, kt, pt in rows:
            flag = "VERIFIED" if ver else "unverified"
            print(f"[{conf:.2f}] [{flag}] {pid}\n    K: {kt}\n    P: {pt}")

    elif args.command == "verify":
        if not args.pair_id:
            sys.exit("verify requires PAIR_ID (see 'pairs')")
        store.mark_verified(args.pair_id)
        print(f"marked verified: {args.pair_id}")
        print("(only do this after reading BOTH rules blobs: 'rules PAIR_ID')")

    elif args.command == "rules":
        if not args.pair_id:
            sys.exit("rules requires PAIR_ID (see 'pairs')")
        row = store.conn.execute(
            "SELECT kalshi_id, polymarket_id FROM pairs WHERE pair_id = ?",
            (args.pair_id,),
        ).fetchone()
        if not row:
            sys.exit("unknown pair_id")
        print("Fetch and read both venues' full settlement rules for:")
        print(f"  Kalshi ticker:     {row[0]}  -> kalshi.com market page")
        print(f"  Polymarket cond.:  {row[1]}  -> polymarket.com market page")
        print("Checklist: settlement source, tie/OT rules, postponement,")
        print("           cancellation, and exact question semantics.")

    elif args.command == "stats":
        s = store.summary()
        for k, v in s.items():
            print(f"{k:>22}: {v}")
        rows = store.conn.execute(
            """SELECT e.pair_id, e.direction, e.max_edge, e.max_depth,
                      e.first_seen, e.last_seen,
                      (julianday(e.last_seen) - julianday(e.first_seen)) * 86400.0
               FROM episodes e ORDER BY e.max_edge DESC LIMIT 10"""
        ).fetchall()
        if rows:
            print("\nTop candidate episodes (edge, depth, lifetime):")
            for pid, d, edge, depth, fs, ls, life in rows:
                print(f"  {edge:+.4f} x{depth:>7.1f}  {life:>7.1f}s  {d}  {pid}")


if __name__ == "__main__":
    main()
