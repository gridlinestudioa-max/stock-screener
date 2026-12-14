"""Writes the three outputs: results.csv (every company that got far enough to be judged),
shortlist.json (full detail for the shortlist, for other tools), and report.html (the readable version)."""
from __future__ import annotations

import csv
import html
import json
from dataclasses import asdict
from datetime import date
from pathlib import Path

from .config import Thresholds
from .fmt import money, mult, pct
from . import tiers as T
from .pipeline import ScreenResult

e = html.escape

CSV_FIELDS = [
    "ticker", "name", "sector", "industry", "market_cap", "price", "status", "failed_checks",
    "pe", "peer_median_pe", "revenue_cagr", "revenue_yoy", "net_income_latest", "net_income_yoy",
    "net_debt_to_ebitda", "interest_coverage", "tier", "fit_points", "watch_outs", "score", "how_it_makes_money",
]

DISCLAIMER = (
    "This is a screening tool, not investment advice. Figures come from Yahoo Finance through the unofficial "
    "yfinance library and can be wrong or stale. The business explanations and sell triggers are written by an AI "
    "model from a short company description. Tiers show how comfortably a company clears this checklist; they are "
    "not a prediction and not a recommendation. Read the company's filings before acting on anything here."
)


def _status(screen: ScreenResult, r) -> str:
    if r in screen.finalists:
        return "PASS: all six questions"
    if r in screen.unexplained:
        return f"numbers pass; business not explained: {r.narrative.why_not}"
    if r in screen.numbers_only:
        return "numbers pass (qualitative questions not run)"
    return "failed"


def _row(screen: ScreenResult, r) -> dict:
    m, p = r.metrics, r.profile
    return {
        "ticker": r.ticker, "name": p.name, "sector": p.sector, "industry": p.industry,
        "market_cap": p.market_cap, "price": p.price, "status": _status(screen, r),
        "failed_checks": ", ".join(r.failed),
        "pe": p.trailing_pe, "peer_median_pe": r.peer_pe,
        "revenue_cagr": m.get("revenue_cagr"), "revenue_yoy": m.get("revenue_yoy"),
        "net_income_latest": m.get("net_income_latest"), "net_income_yoy": m.get("net_income_yoy"),
        "net_debt_to_ebitda": m.get("net_debt_to_ebitda"), "interest_coverage": m.get("interest_coverage"),
        "tier": r.tier or "", "fit_points": r.fit_points, "watch_outs": " | ".join(r.flags),
        "score": r.score,
        "how_it_makes_money": r.narrative.how_it_makes_money if r.narrative else "",
    }


def write_csv(path: Path, screen: ScreenResult) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
        w.writeheader()
        for r in screen.results:
            w.writerow({k: ("" if v is None else v) for k, v in _row(screen, r).items()})


def write_json(path: Path, screen: ScreenResult) -> None:
    payload = {
        "finalists": [asdict(r) for r in screen.finalists],
        "numbers_pass_but_not_explained": [asdict(r) for r in screen.unexplained],
        "numbers_pass_qualitative_not_run": [asdict(r) for r in screen.numbers_only],
        "funnel": screen.funnel,
    }
    path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")


# ----------------------------------------------------------------------------------------- HTML

CSS = """
body{font:15px/1.5 -apple-system,Segoe UI,Roboto,sans-serif;max-width:980px;margin:2rem auto;padding:0 1rem;color:#1b1f23}
h1{font-size:1.6rem;margin-bottom:.2rem} h2{margin-top:2.2rem;border-bottom:1px solid #d0d7de;padding-bottom:.3rem}
.muted{color:#656d76} table{border-collapse:collapse;width:100%;margin:.6rem 0}
th,td{border-bottom:1px solid #e5e8eb;padding:.4rem .5rem;text-align:left;vertical-align:top}
th{font-weight:600;background:#f6f8fa} td.n,th.n{text-align:right;white-space:nowrap}
.card{border:1px solid #d0d7de;border-radius:8px;margin:1.2rem 0;padding:.2rem 1rem 1rem}
.card h3{margin:.8rem 0 .1rem} td.q{width:27%;font-weight:600}
.ok{color:#1a7f37;font-weight:600} .bad{color:#cf222e;font-weight:600}
ul{margin:.2rem 0 .2rem 1.2rem;padding:0}
.tier{display:inline-block;border-radius:10px;padding:0 .55rem;font-weight:600;font-size:.85rem} .t1{background:#dafbe1;color:#116329} .t2{background:#ddf4ff;color:#0550ae} .t3{background:#fff8c5;color:#7d4e00} .t4{background:#eaeef2;color:#424a53}
details>summary{cursor:pointer;font-weight:600;margin:.6rem 0} .flag{color:#7d4e00}
.note{background:#fff8c5;border:1px solid #d4a72c;border-radius:6px;padding:.6rem .8rem;margin:1rem 0}
"""


def _mark(check) -> str:
    if check is None:
        return '<span class="bad">&#10007;</span> not evaluated'
    sym, cls = ("&#10003;", "ok") if check.passed else ("&#10007;", "bad")
    return f'<span class="{cls}">{sym}</span> {e(check.detail)}'


def _ul(items) -> str:
    return "<ul>" + "".join(f"<li>{e(i)}</li>" for i in items) + "</ul>" if items else ""


def _summary_table(rows) -> str:
    head = ("<tr><th>#</th><th>Ticker</th><th>Company</th><th>Sector</th><th class=n>Mkt cap</th>"
            "<th class=n>P/E</th><th class=n>Peer P/E</th><th class=n>Rev CAGR</th><th class=n>Net debt/EBITDA</th>"
            "<th class=n>Fit</th><th class=n>Watch-outs</th></tr>")
    body = []
    for i, r in enumerate(rows, 1):
        p, m = r.profile, r.metrics
        nd = m.get("net_debt_to_ebitda")
        nd_txt = mult(nd) if nd is not None else ("net cash" if (m.get("net_debt") or 1) <= 0 else "n/a")
        pe = f"{p.trailing_pe:.1f}" if p.trailing_pe else "n/a"
        ppe = f"{r.peer_pe:.1f}" if r.peer_pe else "n/a"
        body.append(
            f"<tr><td>{i}</td><td><b>{e(r.ticker)}</b></td><td>{e(p.name)}</td><td>{e(p.sector)}</td>"
            f"<td class=n>{money(p.market_cap)}</td><td class=n>{pe}</td><td class=n>{ppe}</td>"
            f"<td class=n>{pct(m.get('revenue_cagr'))}</td><td class=n>{nd_txt}</td>"
            f"<td class=n>{r.fit_points}/10</td><td class=n>{len(r.flags) or ''}</td></tr>"
        )
    return f"<div style=\"overflow-x:auto\"><table>{head}{''.join(body)}</table></div>"


def _card(r, as_of: str) -> str:
    p = r.profile
    n = r.narrative
    if n is not None:
        how = f"<p>{e(n.how_it_makes_money)}</p>{_ul(n.revenue_drivers)}"
        breakers = _ul(n.thesis_breakers)
    else:
        how = '<span class="muted">Not run (--no-llm). Re-run with an ANTHROPIC_API_KEY to answer this.</span>'
        breakers = ""
    sell = (f"<div class=muted>Measurable tripwires from the numbers:</div>{_ul(r.tripwires)}"
            + (f"<div class=muted>Specific to this business:</div>{breakers}" if breakers else ""))
    rows = [
        ("Fit with the checklist", _fit_block(r)),
        ("1. Can you explain how it makes money?", how),
        ("2. Are revenue and profit growing?", _mark(r.check("revenue_growth")) + "<br>" + _mark(r.check("profit_growth"))),
        ("3. Does it have a lot of debt?", _mark(r.check("leverage"))),
        ("4. Is the price high vs earnings or peers?", _mark(r.check("valuation_pe")) + "<br>" + _mark(r.check("valuation_peers"))),
        ("5. What would have to go wrong for you to sell?", sell),
        ("6. Not in the S&amp;P 500?", f'<span class="ok">&#10003;</span> Not in the S&amp;P 500 list loaded on {e(as_of)}'),
    ]
    trs = "".join(f"<tr><td class=q>{q}</td><td>{a}</td></tr>" for q, a in rows)
    sub = " &middot; ".join(x for x in (e(p.sector), e(p.industry), money(p.market_cap)) if x)
    return (f'<div class=card><h3>{e(r.ticker)} &mdash; {e(p.name)}</h3><div class=muted>{sub}</div>'
            f"<table>{trs}</table></div>")


def _fit_block(r) -> str:
    if not r.tier:
        return '<span class="muted">not scored</span>'
    parts = " &middot; ".join(f"{e(x['label'])} <b>{x['points']}/2</b> <span class=muted>({e(x['why'])})</span>"
                              for x in r.fit_parts)
    flags = ("<div class=flag><b>Worth a second look:</b></div>" + _ul(r.flags)) if r.flags else ""
    return (f'<span class="tier t{r.tier}">{e(T.TIER_NAMES[r.tier])}</span> <b>{r.fit_points}/10</b>'
            f"<div>{parts}</div>{flags}")


def _tier_overview(groups: dict) -> str:
    rows = "".join(f'<tr><td><span class="tier t{n}">{e(name)}</span></td><td>{e(rule)}</td>'
                   f'<td class=n>{len(groups.get(n, []))}</td></tr>' for n, name, rule in T.TIER_RULES)
    how = (
        "<details><summary>How the points are scored</summary>"
        "<p>Every company here already passed all five number checks. Each check now scores "
        "<b>0</b> (just scrapes through), <b>1</b> (comfortable) or <b>2</b> (clear margin), for 0 to 10 in total. "
        "The bands are fixed numbers, not a ranking against the other companies, so a tier means the same thing every week.</p>"
        "<ul>"
        f"<li>Revenue growth per year: 2 at {T.REV_STRONG:.0%} or more, 1 at {T.REV_SOLID:.0%} or more</li>"
        f"<li>Profit growth in the latest year: 2 at {T.PROFIT_STRONG:.0%} or more, 1 at {T.PROFIT_SOLID:.0%} or more; "
        f"a jump above {T.PROFIT_BASE_EFFECT:.0%} counts at most 1 because it usually reflects a low starting point</li>"
        f"<li>Debt: net cash scores 2; otherwise 2 at {T.DEBT_STRONG:g}x net debt/EBITDA or less, 1 at {T.DEBT_SOLID:g}x or less; "
        f"interest cover below {T.COVER_STRONG:g}x caps it at 1 and below {T.COVER_SOLID:g}x at 0</li>"
        f"<li>P/E: 2 at {T.PE_STRONG:g} or less, 1 at {T.PE_SOLID:g} or less</li>"
        f"<li>P/E vs peers: 2 at {T.REL_STRONG:.0%} of the peer median or less, 1 at {T.REL_SOLID:.0%} or less</li>"
        "</ul><p>Watch-outs (a profit jump that may be a one-off, a very low P/E, a falling latest quarter) are shown "
        "next to each company but never change its tier.</p></details>"
    )
    return f"<table><tr><th>Tier</th><th>What it means</th><th class=n>Companies</th></tr>{rows}</table>{how}"


def _tier_sections(results: list, as_of: str) -> list:
    groups = T.group_by_tier(results)
    parts = [_tier_overview(groups)]
    for n, name, rule in T.TIER_RULES:
        rows = groups.get(n, [])
        if not rows:
            continue
        parts.append(f'<h3 id="tier{n}"><span class="tier t{n}">{e(name)}</span> ({len(rows)})</h3>')
        parts.append(_summary_table(rows))
        cards = "".join(_card(r, as_of) for r in rows)
        parts.append(f'<details{" open" if n <= 2 else ""}><summary>Full write-ups for {e(name)}</summary>{cards}</details>')
    return parts


def build_html(screen: ScreenResult, th: Thresholds, ran_llm: bool, as_of: str = "") -> str:
    as_of = as_of or date.today().isoformat()
    funnel = "".join(f"<tr><td>{e(label)}</td><td class=n>{n}</td></tr>" for label, n in screen.funnel)
    parts = [
        f"<!doctype html><meta charset=utf-8><meta name=viewport content=\"width=device-width, initial-scale=1\">"
        f"<meta name=robots content=noindex><title>Screener report {e(as_of)}</title><style>{CSS}</style>",
        f"<h1>Screener report</h1><div class=muted>{e(as_of)} &middot; {screen.sp500_excluded} S&amp;P 500 members excluded"
        + (f" &middot; {screen.fetch_errors} data fetches failed" if screen.fetch_errors else "") + "</div>",
        f"<div class=note>{e(DISCLAIMER)}</div>",
        "<h2>How many companies survived each question</h2>",
        f"<table><tr><th>Stage</th><th class=n>Companies</th></tr>{funnel}</table>",
    ]

    if ran_llm:
        parts.append(f"<h2>Passed all six questions ({len(screen.finalists)})</h2>")
        if screen.finalists:
            parts.append('<div class=muted>Grouped into tiers by how comfortably each company clears the checklist. '
                         "Within a tier, the order is by points, then by average rank on growth, cheapness and low debt. "
                         "A reading order, not a ranking of which to buy.</div>")
            parts.extend(_tier_sections(screen.finalists, as_of))
        else:
            parts.append("<p>Nothing passed everything with the current thresholds. "
                         "Loosen them in a config file (see thresholds.example.toml).</p>")
        if screen.unexplained:
            parts.append(f"<h2>Passed the numbers but the business wasn't explained ({len(screen.unexplained)})</h2>")
            parts.append("<table><tr><th>Ticker</th><th>Company</th><th>Why it was dropped</th></tr>"
                         + "".join(f"<tr><td><b>{e(r.ticker)}</b></td><td>{e(r.profile.name)}</td>"
                                   f"<td>{e(r.narrative.why_not)}</td></tr>" for r in screen.unexplained)
                         + "</table>")
    else:
        parts.append(f"<h2>Passed the numbers ({len(screen.numbers_only)})</h2>")
        parts.append('<div class=note>The qualitative questions (how it makes money, what would make you sell) '
                     "were not run. Re-run without --no-llm to answer them.</div>")
        if screen.numbers_only:
            parts.extend(_tier_sections(screen.numbers_only, as_of))

    return "\n".join(parts)


def write_all(out_dir: str, screen: ScreenResult, th: Thresholds, ran_llm: bool) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = {"csv": out / "results.csv", "json": out / "shortlist.json", "html": out / "report.html"}
    write_csv(paths["csv"], screen)
    write_json(paths["json"], screen)
    paths["html"].write_text(build_html(screen, th, ran_llm), encoding="utf-8")
    return paths
