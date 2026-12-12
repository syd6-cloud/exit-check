#!/usr/bin/env python3
"""Exit Check CLI.

    python exit_check.py <wallet>                 # report, riskiest first
    python exit_check.py <wallet> --json out.json # also save raw JSON
    python exit_check.py <wallet> --watch 600 --alert-drop 10
"""
import argparse
import json
import sys
import time

from exitcheck_core import ApiError, check_wallet, usd


def fmt_report(rep: dict) -> str:
    L = []
    L.append(f"EXIT CHECK  wallet {rep['wallet']}")
    L.append(f"checked {rep['checked_at_utc']} UTC | {rep['token_accounts_with_balance']} tokens held | {rep['analysed']} long-tail positions analysed")
    t = rep["totals"]
    L.append(f"Quoted value {usd(t['quoted_usd'])} | Realistic exit {usd(t['exit_usd'])} | Exit gap {t['exit_gap_pct']:.1f}%")
    L.append("-" * 100)
    L.append(f"{'RISK':8} {'TOKEN':12} {'QUOTED':>12} {'EXIT NOW':>12} {'GAP':>7} {'LIQUIDITY':>12}  POOLS")
    for x in rep["tokens"]:
        sym = (x["symbol"] or "?")[:12]
        if x["status"] == "ok":
            pools = ", ".join(f"{p['dex'] or '?'} {usd(p['reserve_usd'])}" for p in x["pools_used"][:3])
            if len(x["pools_used"]) > 3:
                pools += f" +{len(x['pools_used']) - 3}"
            L.append(f"{x['risk_level']:8} {sym:12} {usd(x['quoted_usd']):>12} {usd(x['exit_usd']):>12} {x['exit_gap_pct']:>6.1f}% {usd(x['total_reserve_usd']):>12}  {pools}")
        elif x["status"] == "suspect":
            L.append(f"{x['risk_level']:8} {sym:12} {usd(x['quoted_usd']):>12} {'~0':>12} {'n/a':>7} {usd(x['total_reserve_usd']):>12}  excluded from totals")
        elif x["status"] == "no_pools":
            L.append(f"{x['risk_level']:8} {sym:12} {usd(x['quoted_usd']):>12} {'n/a':>12} {'n/a':>7} {'none':>12}  no pool above the minimum")
        else:
            L.append(f"{x['risk_level']:8} {sym:12} {'':>12} {'':>12} {'':>7} {'':>12}  {x['status']}: {x['error']}")
        for s in x["signals"]:
            L.append(f"{'':9}! {s}")
    L.append("-" * 100)
    notes = []
    if rep.get("suspect_spam_tokens"):
        notes.append(f"{rep['suspect_spam_tokens']} tokens look like spam with spoofed pools (shown as SUSPECT, excluded from totals)")
    if rep["skipped_majors"]:
        notes.append("skipped majors/stables: " + ", ".join(rep["skipped_majors"]))
    if rep["skipped_not_long_tail"]:
        notes.append(f"skipped {len(rep['skipped_not_long_tail'])} deep-liquidity tokens")
    if rep["unpriced_tokens"]:
        notes.append(f"{rep['unpriced_tokens']} tokens with no market found (no price and no pool above the minimum, often spam airdrops)")
    if rep["dust_positions"]:
        notes.append(f"{rep['dust_positions']} dust positions under $1")
    if rep["more_not_analysed"]:
        notes.append(f"{rep['more_not_analysed']} smaller positions not analysed (raise --max)")
    if rep["price_error"]:
        notes.append("price lookup error: " + rep["price_error"])
    for n in notes:
        L.append("note: " + n)
    a = rep["assumptions"]
    L.append(f"method: constant-product estimate across the {a['max_pools']} deepest pools (>= {usd(a['min_pool_reserve_usd'])}), fee {a['fee']*100:.2f}%. Estimate, not a quote.")
    L.append(rep["attribution"])
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser(description="Exit Check: can you actually sell your long-tail Solana tokens?")
    ap.add_argument("wallet")
    ap.add_argument("--max", type=int, default=25, help="max positions to analyse (largest first)")
    ap.add_argument("--min-value", type=float, default=1.0, help="ignore positions worth less than this (USD)")
    ap.add_argument("--json", help="write the full report as JSON to this file")
    ap.add_argument("--watch", type=int, default=0, help="re-check every N seconds")
    ap.add_argument("--alert-drop", type=float, default=10.0, help="alert when a token's exit value drops more than this percent between checks")
    args = ap.parse_args()

    def progress(i, n, sym):
        print(f"  checking {i}/{n} {sym}...", file=sys.stderr)

    prev: dict[str, float] = {}
    while True:
        try:
            rep = check_wallet(args.wallet, max_tokens=args.max, min_value_usd=args.min_value, progress=progress)
        except ApiError as e:
            print(f"error: {e}", file=sys.stderr)
            if not args.watch:
                return 2
            time.sleep(args.watch)
            continue
        print(fmt_report(rep))
        if args.json:
            with open(args.json, "w") as fh:
                json.dump(rep, fh, indent=2)
        if args.watch:
            for x in rep["tokens"]:
                if x["status"] != "ok":
                    continue
                old = prev.get(x["mint"])
                if old and old > 0:
                    drop = (1 - x["exit_usd"] / old) * 100
                    if drop >= args.alert_drop:
                        print(f"ALERT {x['symbol']}: exit value fell {drop:.1f}% ({usd(old)} -> {usd(x['exit_usd'])}). Your bag is getting hard to sell.")
                prev[x["mint"]] = x["exit_usd"]
            time.sleep(args.watch)
        else:
            return 0


if __name__ == "__main__":
    sys.exit(main())
