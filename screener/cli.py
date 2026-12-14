"""Command line entry point:  python -m screener --help"""
from __future__ import annotations

import argparse
import os
import sys
from dataclasses import replace

from .cache import DiskCache
from .config import load_thresholds
from .data import YahooProvider
from .narrative import DEFAULT_MODEL, ClaudeNarrator
from .pipeline import run_screen
from .report import write_all
from .universe import UniverseError, load_sp500, load_us_universe, parse_ticker_text, read_ticker_file


def _log(msg: str) -> None:
    print(msg, flush=True)


def _drop_reasons(screen) -> list:
    """For the companies that got as far as the statements, how many failed each check."""
    reached = [r for r in screen.results if r.check("revenue_growth") is not None]
    if not reached:
        return []
    labels = (("revenue_growth", "revenue not growing enough"),
              ("profit_growth", "profit not growing"),
              ("leverage", "too much debt, or no debt data"))
    lines = [f"\nOf the {len(reached)} that passed on price, how many failed each check "
             "(a company can fail several):"]
    for key, label in labels:
        n = sum(1 for r in reached if (c := r.check(key)) is not None and not c.passed)
        lines.append(f"  {n:>6}  {label}")
    lines.append(f"  {sum(1 for r in reached if r.financials is None):>6}  had no usable financial statements at all")
    return lines


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="screener",
        description="Screen US stocks outside the S&P 500 for: understandable business, growing revenue and profit, "
                    "manageable debt, a reasonable price, and clear reasons you'd sell.",
    )
    ap.add_argument("--tickers", help="comma-separated tickers to screen instead of the whole US market")
    ap.add_argument("--tickers-file", help="file of tickers (one per line, or a CSV with a Symbol/Ticker column)")
    ap.add_argument("--limit", type=int, help="only screen the first N tickers (handy for a trial run)")
    ap.add_argument("--sp500-file", help="your own S&P 500 list, instead of downloading one")
    ap.add_argument("--config", help="TOML file that overrides the default thresholds")
    ap.add_argument("--min-mcap", type=float, help="minimum market cap in dollars (default 300,000,000)")
    ap.add_argument("--no-llm", action="store_true",
                    help="skip the Claude step (numbers only; no business explanation or sell triggers)")
    ap.add_argument("--model", default=os.environ.get("SCREENER_MODEL", DEFAULT_MODEL),
                    help=f"Claude model for the qualitative questions (default {DEFAULT_MODEL})")
    ap.add_argument("--out-dir", default="out", help="where to write results (default ./out)")
    ap.add_argument("--cache-dir", default=".cache", help="download cache (default ./.cache)")
    ap.add_argument("--refresh", action="store_true", help="ignore cached downloads")
    ap.add_argument("--max-error-rate", type=float, default=0.25,
                    help="exit with code 3 (results incomplete) if more than this share of downloads failed (default 0.25)")
    ap.add_argument("--workers", type=int, default=3, help="parallel downloads (default 3; Yahoo throttles if you go high)")
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)

    if not args.no_llm and not os.environ.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY isn't set. Set it to get the business explanations and sell triggers, "
              "or pass --no-llm to run the numbers only.", file=sys.stderr)
        return 2

    th = load_thresholds(args.config)
    if args.min_mcap is not None:
        th = replace(th, min_market_cap=args.min_mcap)

    cache = DiskCache(args.cache_dir, refresh=args.refresh)
    try:
        sp500 = load_sp500(args.sp500_file, cache, _log)
        if args.tickers:
            tickers = parse_ticker_text(args.tickers)
        elif args.tickers_file:
            tickers = read_ticker_file(args.tickers_file)
        else:
            tickers = load_us_universe(cache, _log)
    except UniverseError as exc:
        print(f"\n{exc}", file=sys.stderr)
        return 1

    if args.limit:
        tickers = tickers[: args.limit]

    narrator = None if args.no_llm else ClaudeNarrator(args.model, cache=cache)
    screen = run_screen(tickers, sp500, YahooProvider(cache), th, narrator, workers=args.workers, log=_log)
    paths = write_all(args.out_dir, screen, th, ran_llm=not args.no_llm)

    print("\nFunnel:")
    for label, n in screen.funnel:
        print(f"  {n:>6}  {label}")
    if screen.error_reasons:
        print("\nMost common download errors:")
        for msg, n in screen.error_reasons.most_common(4):
            print(f"  {n:>6}  {msg}")
    for line in _drop_reasons(screen):
        print(line)
    shortlist = screen.numbers_only if args.no_llm else screen.finalists
    print(f"\n{len(shortlist)} company(ies) on the shortlist:" if shortlist else "\nNothing passed every question.")
    for r in shortlist[:15]:
        print(f"  {r.ticker:<6} {r.profile.name}")
    if screen.fetch_errors:
        print(f"\n{screen.fetch_errors} data fetches failed (rate limits or missing data); re-run to retry them - "
              "successful downloads are cached.")
    print(f"\nOpen {paths['html']} for the full write-up. Spreadsheet: {paths['csv']}")

    if screen.fetch_attempts and screen.fetch_errors / screen.fetch_attempts > args.max_error_rate:
        print(f"\nINCOMPLETE: {screen.fetch_errors} of {screen.fetch_attempts} downloads failed, so the lists above "
              "may be missing companies. Re-run to resume (successful downloads are cached).", file=sys.stderr)
        return 3
    return 0
