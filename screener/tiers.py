"""Tiers: how comfortably each company that passed every check clears the checklist.

Every company that reaches this stage already passed all five number checks (revenue growth, profit growth,
debt, P/E, P/E vs peers). The tier says by how much. Each check scores

    0  just scrapes through     1  comfortable     2  clear margin

so a company can earn 0-10 points. The bands below are measured against fixed numbers (not against the other
companies on the list), so a tier means the same thing from one week to the next.

Watch-outs are separate from the score. They are things worth a second look (a profit jump that may be a
one-off, a P/E so low it deserves an explanation) and never move a company up or down a tier.

This describes fit with the checklist. It is not a prediction and not a recommendation.
"""
from __future__ import annotations

from .fmt import pct
from .models import CompanyResult

# ---- bands ------------------------------------------------------------------------------------------
REV_STRONG, REV_SOLID = 0.12, 0.08           # revenue growth per year (CAGR)
PROFIT_STRONG, PROFIT_SOLID = 0.15, 0.05     # latest-year net income growth
PROFIT_BASE_EFFECT = 1.0                     # more than +100% usually means a low base, so it can't score 2
DEBT_STRONG, DEBT_SOLID = 1.0, 2.0           # net debt / EBITDA (net cash always scores 2)
COVER_STRONG, COVER_SOLID = 10.0, 6.0        # EBIT / interest; the weaker of the two debt measures counts
PE_STRONG, PE_SOLID = 15.0, 20.0             # trailing P/E
REL_STRONG, REL_SOLID = 0.75, 0.90           # P/E divided by the peer median
LOW_PE_FLAG = 6.0

TIER_RULES = (
    (1, "Tier 1: clear fit", "8+ points and nothing that only just scrapes through"),
    (2, "Tier 2: good fit", "6-7 points (or 8+ with one check that only just passes)"),
    (3, "Tier 3: passes, thinner margins", "4-5 points"),
    (4, "Tier 4: barely passes", "0-3 points"),
)
TIER_NAMES = {n: name for n, name, _ in TIER_RULES}
CHECK_LABELS = {
    "revenue_growth": "Revenue growth", "profit_growth": "Profit growth", "leverage": "Debt",
    "valuation_pe": "P/E", "valuation_peers": "P/E vs peers",
}


def _band(value: float, strong: float, solid: float, lower_is_better: bool = False) -> int:
    if lower_is_better:
        return 2 if value <= strong else 1 if value <= solid else 0
    return 2 if value >= strong else 1 if value >= solid else 0


def _part(name: str, points: int, why: str) -> dict:
    return {"name": name, "label": CHECK_LABELS[name], "points": points, "why": why}


def score_parts(r: CompanyResult) -> list:
    m, p = r.metrics, r.profile
    parts = []

    cagr = m.get("revenue_cagr")
    parts.append(_part("revenue_growth", _band(cagr, REV_STRONG, REV_SOLID) if cagr is not None else 0,
                       f"{pct(cagr, signed=False)} a year" if cagr is not None else "n/a"))

    yoy = m.get("net_income_yoy")
    if yoy is None:
        parts.append(_part("profit_growth", 0, "latest year can't be measured against a positive prior year"))
    else:
        pts = _band(yoy, PROFIT_STRONG, PROFIT_SOLID)
        if yoy > PROFIT_BASE_EFFECT:
            pts = min(pts, 1)
        parts.append(_part("profit_growth", pts, f"{pct(yoy)} in the latest year"))

    nd, ratio, cov = m.get("net_debt"), m.get("net_debt_to_ebitda"), m.get("interest_coverage")
    if nd is not None and nd <= 0:
        parts.append(_part("leverage", 2, "net cash"))
    elif ratio is None:
        parts.append(_part("leverage", 0, "n/a"))
    else:
        pts = _band(ratio, DEBT_STRONG, DEBT_SOLID, lower_is_better=True)
        why = f"{ratio:.1f}x EBITDA"
        if cov is not None:
            pts = min(pts, _band(cov, COVER_STRONG, COVER_SOLID))
            why += f", interest covered {cov:.0f}x"
        parts.append(_part("leverage", pts, why))

    pe = p.trailing_pe
    parts.append(_part("valuation_pe", _band(pe, PE_STRONG, PE_SOLID, lower_is_better=True) if pe else 0,
                       f"P/E {pe:.1f}" if pe else "n/a"))
    if pe and r.peer_pe:
        rel = pe / r.peer_pe
        parts.append(_part("valuation_peers", _band(rel, REL_STRONG, REL_SOLID, lower_is_better=True),
                           f"{rel:.0%} of the peer median"))
    else:
        parts.append(_part("valuation_peers", 0, "n/a"))
    return parts


def tier_for(parts: list) -> int:
    total = sum(x["points"] for x in parts)
    if total >= 8 and all(x["points"] > 0 for x in parts):
        return 1
    if total >= 6:
        return 2
    if total >= 4:
        return 3
    return 4


def watch_outs(r: CompanyResult) -> list:
    m, p, f = r.metrics, r.profile, r.financials
    out = []
    yoy = m.get("net_income_yoy")
    if f is not None and f.net_income and yoy is None:
        out.append("Profit recovered from a loss or near zero in the prior year, so the jump may reflect a low base.")
    elif yoy is not None and yoy > PROFIT_BASE_EFFECT:
        out.append(f"Net income grew {pct(yoy, signed=False)} in one year. Check for a one-off gain or a low base.")
    if p.trailing_pe and p.trailing_pe < LOW_PE_FLAG:
        out.append(f"P/E of {p.trailing_pe:.1f} is very low. Find out why the market prices it that way "
                   "(peak cyclical earnings and one-off gains are common reasons).")
    if p.earnings_growth_q is not None and p.earnings_growth_q < 0:
        out.append(f"Latest quarter's earnings are {pct(p.earnings_growth_q)} against a year earlier.")
    if "(sector)" in (r.peer_group or ""):
        out.append("Peer comparison uses the whole sector, because the industry had too few peers.")
    if f is not None and 0 < len(f.revenue) < 4:
        out.append(f"Only {len(f.revenue)} fiscal years of data sit behind the growth figures.")
    return out


def assign_tiers(results: list) -> list:
    """Score every result, then sort: tier first, then points, then the earlier average-rank score."""
    for r in results:
        r.fit_parts = score_parts(r)
        r.fit_points = sum(x["points"] for x in r.fit_parts)
        r.tier = tier_for(r.fit_parts)
        r.flags = watch_outs(r)
    return sorted(results, key=lambda r: (r.tier, -r.fit_points, r.score if r.score is not None else 99, r.ticker))


def group_by_tier(results: list) -> dict:
    groups = {n: [] for n, _, _ in TIER_RULES}
    for r in results:
        groups.setdefault(r.tier, []).append(r)
    return groups
