"""Runs the screen in stages, cheapest first, so we only download statements for companies that deserve them.

  1. drop S&P 500 members          (no network)
  2. fetch profiles                (1 request / company)
  3. size and sector limits        (no network)
  4. valuation vs own earnings and vs peers   (profile data only)
  5. fetch statements for survivors, then growth and debt checks
  6. ask Claude to explain the business and name the sell triggers (survivors only)
"""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional

from . import criteria as C
from . import tiers
from .config import Thresholds
from .models import CompanyResult, Narrative, Profile

Log = Callable[[str], None]


@dataclass
class ScreenResult:
    funnel: list = field(default_factory=list)       # [(stage label, count)]
    results: list = field(default_factory=list)      # every company that reached the valuation stage
    finalists: list = field(default_factory=list)    # passed all six questions
    unexplained: list = field(default_factory=list)  # passed the numbers; Claude couldn't explain / name triggers
    numbers_only: list = field(default_factory=list) # passed the numbers; qualitative stage not run (--no-llm)
    fetch_errors: int = 0
    fetch_attempts: int = 0
    error_reasons: Counter = field(default_factory=Counter)  # most common download errors
    sp500_excluded: int = 0


def _parallel(fn, items: list, workers: int, label: str, log: Log, reasons: Optional[Counter] = None):
    """Run fn over items in threads. Returns ({item: result-or-None}, number of exceptions)."""
    out, errors = {}, 0
    if not items:
        return out, errors

    def safe(x):
        try:
            return fn(x), None
        except Exception as exc:  # noqa: BLE001
            return None, exc

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futures = {ex.submit(safe, it): it for it in items}
        for i, fut in enumerate(as_completed(futures), 1):
            value, err = fut.result()
            out[futures[fut]] = value
            if err is not None:
                errors += 1
                if reasons is not None:
                    reasons[f"{type(err).__name__}: {str(err)[:160]}"] += 1
            if i % 100 == 0 or i == len(items):
                log(f"  {label}: {i}/{len(items)}")
    return out, errors


def _in_scope(p: Profile, th: Thresholds) -> bool:
    if p.market_cap is None or p.market_cap < th.min_market_cap:
        return False
    if th.max_market_cap is not None and p.market_cap > th.max_market_cap:
        return False
    return p.sector not in th.exclude_sectors


def run_screen(tickers: Iterable[str], sp500: set, provider, th: Thresholds,
               narrator: Optional[Callable[[CompanyResult], Narrative]] = None,
               workers: int = 6, log: Log = print) -> ScreenResult:
    out = ScreenResult()

    universe = list(dict.fromkeys(t.strip().upper() for t in tickers if t and t.strip()))
    out.funnel.append(("Tickers in universe", len(universe)))

    # 1. Not in the S&P 500 -------------------------------------------------------------------
    candidates = [t for t in universe if t not in sp500]
    out.sp500_excluded = len(universe) - len(candidates)
    out.funnel.append(("Not in the S&P 500", len(candidates)))

    # 2-3. Profiles, then size / sector limits ---------------------------------------------------
    log(f"Fetching profiles for {len(candidates)} companies...")
    profiles, errs = _parallel(provider.profile, candidates, workers, "profiles", log, out.error_reasons)
    out.fetch_errors += errs
    out.fetch_attempts += len(candidates)
    have = {t: p for t, p in profiles.items() if p is not None}
    out.funnel.append(("Profile data available", len(have)))
    sized = {t: p for t, p in have.items() if _in_scope(p, th)}
    out.funnel.append(("Within size and sector limits", len(sized)))

    # 4. Valuation: own earnings and peers -------------------------------------------------------
    peers = C.PeerStats(sized.values(), th)
    results = {}
    for t, p in sized.items():
        r = CompanyResult(profile=p)
        checks, r.peer_pe, r.peer_group, _ = C.check_valuation(p, peers, th)
        r.checks.extend(checks)
        results[t] = r
    priced_ok = [t for t, r in results.items() if all(c.passed for c in r.checks)]
    out.funnel.append(("Price not high vs own earnings or peers", len(priced_ok)))

    # 5. Statements for the survivors: growth, then debt ---------------------------------------
    log(f"Fetching statements for {len(priced_ok)} companies...")
    fins, errs = _parallel(provider.financials, priced_ok, workers, "statements", log, out.error_reasons)
    out.fetch_errors += errs
    out.fetch_attempts += len(priced_ok)
    for t in priced_ok:
        r = results[t]
        r.financials = fins.get(t)
        r.metrics = C.compute_metrics(r.profile, r.financials)
        r.checks.extend(C.check_growth(r.profile, r.financials, r.metrics, th))
        r.checks.append(C.check_leverage(r.financials, r.metrics, th))

    def passed(r, *names):
        return all((c := r.check(n)) is not None and c.passed for n in names)

    growing = [t for t in priced_ok if passed(results[t], "revenue_growth", "profit_growth")]
    out.funnel.append(("Revenue and profit growing", len(growing)))
    healthy = [t for t in growing if C.numbers_pass(results[t])]
    out.funnel.append(("Debt under control (passes every number)", len(healthy)))

    passers = [results[t] for t in healthy]
    for r in passers:
        r.tripwires = C.build_tripwires(r.profile, r.metrics, r.peer_pe, th)
    passers = tiers.assign_tiers(C.rank_results(passers))

    # 6. Qualitative questions (Claude) -------------------------------------------------------------
    if narrator is None:
        out.numbers_only = passers
    else:
        log(f"Asking the model about {len(passers)} companies...")
        by_ticker = {r.ticker: r for r in passers}
        narratives, _ = _parallel(lambda t: narrator(by_ticker[t]), list(by_ticker), min(workers, 4), "assessments", log)
        for r in passers:
            r.narrative = narratives.get(r.ticker) or Narrative(error="assessment failed")
        out.finalists = [r for r in passers if r.narrative.ok]
        out.unexplained = [r for r in passers if not r.narrative.ok]
        out.funnel.append(("Business explainable, with specific sell triggers", len(out.finalists)))

    out.results = sorted(results.values(), key=lambda r: r.ticker)
    return out
