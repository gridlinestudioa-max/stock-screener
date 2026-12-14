"""Every yes/no cut-off the screener uses lives here, so you can tune it without touching the logic."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, fields
from typing import Optional


@dataclass
class Thresholds:
    # --- which companies are even considered ------------------------------------------
    min_market_cap: float = 300e6          # skip micro-caps
    max_market_cap: Optional[float] = None  # None = no ceiling
    # Debt and "profit" mean something different for banks/insurers, so they're skipped by default.
    exclude_sectors: tuple = ("Financial Services",)

    # --- "Are revenue and profit growing?" ---------------------------------------------
    min_years_of_data: int = 3             # annual statements needed to judge a trend
    min_revenue_cagr: float = 0.05         # compound annual revenue growth over the window
    min_revenue_yoy: float = 0.0           # latest year must grow by MORE than this
    min_profit_yoy: float = 0.0            # latest-year net income must grow by MORE than this

    # --- "Does it have a lot of debt?" -------------------------------------------------
    max_net_debt_to_ebitda: float = 3.0
    min_interest_coverage: float = 4.0     # EBIT / interest expense

    # --- "Is the price high vs earnings or peers?" -------------------------------------
    max_pe: float = 25.0                   # trailing P/E ceiling
    max_pe_vs_peer_median: float = 1.0     # 1.0 = no pricier than the peer median; 1.2 = up to 20% pricier
    min_peers: int = 5                     # peers needed for a meaningful median
    pe_sanity_cap: float = 150.0           # P/Es above this are ignored when computing peer medians


def load_thresholds(path: Optional[str]) -> Thresholds:
    th = Thresholds()
    if not path:
        return th
    with open(path, "rb") as fh:
        data = tomllib.load(fh)
    known = {f.name for f in fields(Thresholds)}
    unknown = set(data) - known
    if unknown:
        raise ValueError(f"Unknown setting(s) in {path}: {', '.join(sorted(unknown))}")
    if "exclude_sectors" in data:
        data["exclude_sectors"] = tuple(data["exclude_sectors"])
    for key, value in data.items():
        setattr(th, key, value)
    return th
