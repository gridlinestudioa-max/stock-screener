"""Plain data containers passed between the stages of the screen."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Profile:
    """Cheap, one-request-per-company data: identity, price and valuation."""

    ticker: str
    name: str = ""
    sector: str = ""
    industry: str = ""
    summary: str = ""
    market_cap: Optional[float] = None
    price: Optional[float] = None
    trailing_pe: Optional[float] = None
    forward_pe: Optional[float] = None
    revenue_growth_q: Optional[float] = None   # most recent quarter, year over year
    earnings_growth_q: Optional[float] = None  # most recent quarter, year over year
    quote_type: str = ""


@dataclass
class Financials:
    """Annual statements, oldest -> newest. Only fetched for companies that survive the cheap checks."""

    ticker: str
    fiscal_years: list = field(default_factory=list)
    revenue: list = field(default_factory=list)
    net_income: list = field(default_factory=list)
    ebit: Optional[float] = None
    ebitda: Optional[float] = None
    interest_expense: Optional[float] = None
    total_debt: Optional[float] = None
    cash: Optional[float] = None
    equity: Optional[float] = None


@dataclass
class Check:
    name: str
    passed: bool
    detail: str


@dataclass
class Narrative:
    """What the language model says about the business (the two qualitative questions)."""

    explainable: bool = False
    how_it_makes_money: str = ""
    revenue_drivers: list = field(default_factory=list)
    thesis_breakers: list = field(default_factory=list)
    unexplainable_reason: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        specific = [t for t in self.thesis_breakers if t and t.strip()]
        return (
            not self.error
            and self.explainable
            and bool(self.how_it_makes_money.strip())
            and len(specific) >= 2
        )

    @property
    def why_not(self) -> str:
        if self.error:
            return f"model call failed: {self.error}"
        if not self.explainable:
            return self.unexplainable_reason or "the business model couldn't be explained from the available description"
        return "fewer than two specific, checkable sell triggers"


@dataclass
class CompanyResult:
    profile: Profile
    financials: Optional[Financials] = None
    metrics: dict = field(default_factory=dict)
    checks: list = field(default_factory=list)
    tripwires: list = field(default_factory=list)
    narrative: Optional[Narrative] = None
    peer_pe: Optional[float] = None
    peer_group: str = ""
    score: Optional[float] = None
    tier: int = 0                      # 1 (clear fit) .. 4 (barely passes); 0 = not tiered
    fit_points: Optional[int] = None   # 0-10, see tiers.py
    fit_parts: list = field(default_factory=list)
    flags: list = field(default_factory=list)  # watch-outs; never change the tier

    @property
    def ticker(self) -> str:
        return self.profile.ticker

    def check(self, name: str) -> Optional[Check]:
        return next((c for c in self.checks if c.name == name), None)

    @property
    def failed(self) -> list:
        return [c.name for c in self.checks if not c.passed]
