"""The numeric checks. Pure functions: numbers in, pass/fail plus a plain-English reason out."""
from __future__ import annotations

import statistics
from collections import defaultdict
from typing import Iterable, Optional

from .config import Thresholds
from .fmt import money, mult, pct
from .models import Check, CompanyResult, Financials, Profile

# Every one of these must be present and passing for the numbers to "pass".
REQUIRED_CHECKS = ("valuation_pe", "valuation_peers", "revenue_growth", "profit_growth", "leverage")


def numbers_pass(r: CompanyResult) -> bool:
    return all((c := r.check(name)) is not None and c.passed for name in REQUIRED_CHECKS)


# ------------------------------------------------------------------------------ metrics

def _cagr(first, last, periods) -> Optional[float]:
    if periods <= 0 or first is None or last is None or first <= 0 or last <= 0:
        return None
    return (last / first) ** (1 / periods) - 1


def _yoy(prev, last) -> Optional[float]:
    if prev is None or last is None or prev <= 0:
        return None
    return last / prev - 1


def compute_metrics(p: Profile, f: Optional[Financials]) -> dict:
    m = {
        "revenue_cagr": None, "revenue_yoy": None,
        "net_income_latest": None, "net_income_yoy": None, "net_margin": None,
        "net_debt": None, "net_debt_to_ebitda": None, "interest_coverage": None,
    }
    if f is None:
        return m
    if len(f.revenue) >= 2:
        m["revenue_cagr"] = _cagr(f.revenue[0], f.revenue[-1], len(f.revenue) - 1)
        m["revenue_yoy"] = _yoy(f.revenue[-2], f.revenue[-1])
    if f.net_income:
        m["net_income_latest"] = f.net_income[-1]
        if f.revenue and f.revenue[-1] > 0:
            m["net_margin"] = f.net_income[-1] / f.revenue[-1]
    if len(f.net_income) >= 2:
        m["net_income_yoy"] = _yoy(f.net_income[-2], f.net_income[-1])
    if f.total_debt is not None and f.cash is not None:
        m["net_debt"] = f.total_debt - f.cash
        if f.ebitda and f.ebitda > 0:
            m["net_debt_to_ebitda"] = m["net_debt"] / f.ebitda
    if f.ebit is not None and f.interest_expense and f.interest_expense > 0:
        m["interest_coverage"] = f.ebit / f.interest_expense
    return m


# ------------------------------------------------------------------------------ peers

class PeerStats:
    """Median P/E of each industry (falling back to sector) among the companies being screened."""

    def __init__(self, profiles: Iterable[Profile], th: Thresholds):
        self.th = th
        self._industry = defaultdict(list)
        self._sector = defaultdict(list)
        for p in profiles:
            pe = p.trailing_pe
            if pe is None or not (0 < pe <= th.pe_sanity_cap):
                continue
            if p.industry:
                self._industry[p.industry].append((p.ticker, pe))
            if p.sector:
                self._sector[p.sector].append((p.ticker, pe))

    def median_pe(self, p: Profile):
        """-> (median P/E of peers, group description, number of peers); median is None if too few peers."""
        for kind, table, key in (("industry", self._industry, p.industry), ("sector", self._sector, p.sector)):
            peers = [pe for t, pe in table.get(key, []) if t != p.ticker]
            if len(peers) >= self.th.min_peers:
                return statistics.median(peers), f"{key} ({kind})", len(peers)
        return None, "", 0


# ------------------------------------------------------------------------------ checks

def check_valuation(p: Profile, peers: PeerStats, th: Thresholds):
    """-> (checks, peer median P/E, peer group label, peer count)"""
    pe = p.trailing_pe
    if pe is None or pe <= 0:
        return [
            Check("valuation_pe", False, "no positive trailing P/E (loss-making or missing)"),
            Check("valuation_peers", False, "can't compare to peers without a P/E"),
        ], None, "", 0

    fwd = f"; forward P/E {p.forward_pe:.1f}" if p.forward_pe and p.forward_pe > 0 else ""
    c_abs = Check("valuation_pe", pe <= th.max_pe, f"P/E {pe:.1f} (limit {th.max_pe:g}){fwd}")

    median, group, n = peers.median_pe(p)
    if median is None:
        c_rel = Check("valuation_peers", False, f"fewer than {th.min_peers} peers with a P/E to compare against")
    else:
        limit = median * th.max_pe_vs_peer_median
        c_rel = Check(
            "valuation_peers", pe <= limit,
            f"P/E {pe:.1f} vs peer median {median:.1f} ({n} peers, {group}); limit {limit:.1f}",
        )
    return [c_abs, c_rel], median, group, n


def check_growth(p: Profile, f: Optional[Financials], m: dict, th: Thresholds):
    n = min(len(f.revenue), len(f.net_income)) if f else 0
    if f is None or n < th.min_years_of_data:
        why = f"only {n} fiscal years of data (need {th.min_years_of_data})"
        return [Check("revenue_growth", False, why), Check("profit_growth", False, why)]

    # ---- revenue
    cagr, yoy = m["revenue_cagr"], m["revenue_yoy"]
    problems = []
    if cagr is None:
        problems.append("growth rate can't be computed")
    elif cagr < th.min_revenue_cagr:
        problems.append(f"CAGR below {pct(th.min_revenue_cagr, signed=False)}")
    if yoy is None or yoy <= th.min_revenue_yoy:
        problems.append("latest year didn't grow enough")
    if p.revenue_growth_q is not None and p.revenue_growth_q < 0:
        problems.append("latest quarter is shrinking")
    detail = (f"revenue {money(f.revenue[0])} -> {money(f.revenue[-1])} over {n - 1} years "
              f"({pct(cagr)}/yr; latest year {pct(yoy)})")
    if p.revenue_growth_q is not None:
        detail += f"; latest quarter {pct(p.revenue_growth_q)} YoY"
    if problems:
        detail += " - " + "; ".join(problems)
    rev = Check("revenue_growth", not problems, detail)

    # ---- profit (net income)
    ni = f.net_income
    first, prev, last = ni[0], ni[-2], ni[-1]
    ni_yoy = m["net_income_yoy"]
    problems = []
    if last <= 0:
        problems.append("latest net income isn't positive")
    if last <= first:
        problems.append(f"no higher than {f.fiscal_years[0]}")
    yoy_ok = (last > prev) if ni_yoy is None else (ni_yoy > th.min_profit_yoy)
    if not yoy_ok:
        problems.append("latest year didn't grow enough")
    detail = (f"net income {money(first)} ({f.fiscal_years[0]}) -> {money(last)} ({f.fiscal_years[-1]}); "
              f"latest year {pct(ni_yoy) if ni_yoy is not None else 'n/m (prior year not positive)'}; "
              f"net margin {pct(m['net_margin'], signed=False)}")
    if p.earnings_growth_q is not None:
        detail += f"; latest quarter earnings {pct(p.earnings_growth_q)} YoY"
    if problems:
        detail += " - " + "; ".join(problems)
    return [rev, Check("profit_growth", not problems, detail)]


def check_leverage(f: Optional[Financials], m: dict, th: Thresholds) -> Check:
    if f is None or f.total_debt is None or f.cash is None:
        return Check("leverage", False, "balance-sheet debt or cash figures missing")
    nd = f.total_debt - f.cash
    base = f"debt {money(f.total_debt)}, cash {money(f.cash)}"
    if nd <= 0:
        return Check("leverage", True, f"net cash of {money(-nd)} ({base})")

    ratio, cov = m.get("net_debt_to_ebitda"), m.get("interest_coverage")
    if ratio is None:
        return Check("leverage", False, f"net debt {money(nd)} ({base}) but EBITDA is missing or not positive")
    problems = []
    if ratio > th.max_net_debt_to_ebitda:
        problems.append(f"net debt/EBITDA above {th.max_net_debt_to_ebitda:g}x")
    if cov is not None and cov < th.min_interest_coverage:
        problems.append(f"interest coverage below {th.min_interest_coverage:g}x")
    cov_txt = mult(cov) if cov is not None else "n/a (no interest expense reported)"
    detail = f"net debt {money(nd)} = {mult(ratio)} EBITDA ({base}); interest coverage {cov_txt}"
    if problems:
        detail += " - " + "; ".join(problems)
    return Check("leverage", not problems, detail)


# ------------------------------------------------------------------------------ sell triggers

def build_tripwires(p: Profile, m: dict, peer_pe: Optional[float], th: Thresholds) -> list:
    """Measurable 'sell if...' conditions derived from the same numbers the screen used."""
    t = [
        f"Revenue stops growing for a full year, or two quarters in a row come in down year over year "
        f"(last fiscal year: {pct(m.get('revenue_yoy'))}).",
        f"Net income falls more than 20% year over year, or turns negative "
        f"(last fiscal year: {money(m.get('net_income_latest'))}).",
    ]
    nd, ratio = m.get("net_debt"), m.get("net_debt_to_ebitda")
    if nd is not None and nd > 0 and ratio is not None:
        t.append(f"Net debt / EBITDA rises above {th.max_net_debt_to_ebitda + 1:g}x (now {mult(ratio)}).")
    else:
        t.append(f"The balance sheet swings from net cash to net debt above {th.max_net_debt_to_ebitda:g}x EBITDA "
                 "(for example a debt-funded acquisition or buyback).")
    cov = m.get("interest_coverage")
    if cov is not None:
        t.append(f"Interest coverage falls below {max(2.0, th.min_interest_coverage - 1):g}x (now {mult(cov)}).")
    if p.trailing_pe:
        limit = 1.5 * peer_pe if peer_pe else 1.4 * th.max_pe
        t.append(f"P/E expands above {limit:.0f} (now {p.trailing_pe:.1f}) without earnings growing to match.")
    return t


# ------------------------------------------------------------------------------ ordering

def _positions(values: list, higher_is_better: bool) -> list:
    worst = float("-inf") if higher_is_better else float("inf")
    keyed = [worst if v is None else v for v in values]
    n = len(keyed)
    order = sorted(range(n), key=lambda i: keyed[i], reverse=higher_is_better)
    pos = [0.0] * n
    i = 0
    while i < n:  # tied values share the average of the positions they span
        j = i
        while j + 1 < n and keyed[order[j + 1]] == keyed[order[i]]:
            j += 1
        for k in range(i, j + 1):
            pos[order[k]] = (i + j) / 2
        i = j + 1
    return pos


def rank_results(results: list) -> list:
    """Order by the average of three ranks: faster growth, cheaper vs peers, less leverage.
    This is a sort order for reading the list, not a recommendation."""
    if not results:
        return []

    def growth(r):
        return r.metrics.get("revenue_cagr")

    def cheapness(r):
        pe, peer = r.profile.trailing_pe, r.peer_pe
        return pe / peer if pe and peer else None

    def leverage(r):
        v = r.metrics.get("net_debt_to_ebitda")
        if v is None and (r.metrics.get("net_debt") or 1) <= 0:
            return -1.0  # net cash
        return v

    g = _positions([growth(r) for r in results], True)
    c = _positions([cheapness(r) for r in results], False)
    lv = _positions([leverage(r) for r in results], False)
    for i, r in enumerate(results):
        r.score = (g[i] + c[i] + lv[i]) / 3
    return sorted(results, key=lambda r: (r.score, r.ticker))
