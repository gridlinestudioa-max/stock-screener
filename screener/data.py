"""Market data via Yahoo Finance (the unofficial `yfinance` library).

Everything that touches the network is in YahooProvider. The two parsing functions below it are pure,
so if Yahoo renames a field you only need to fix them. To use another data vendor, write a class with
the same two methods (`profile(ticker)` and `financials(ticker)`) and hand it to the pipeline.
"""
from __future__ import annotations

import math
import random
import threading
import time
from dataclasses import asdict
from typing import Any, Optional

from .cache import DiskCache
from .models import Financials, Profile

# yfinance row labels, most-preferred first.
REVENUE = ["Total Revenue", "Operating Revenue"]
NET_INCOME = ["Net Income", "Net Income Common Stockholders"]
EBIT = ["EBIT", "Operating Income"]
EBITDA = ["EBITDA", "Normalized EBITDA"]
INTEREST = ["Interest Expense", "Interest Expense Non Operating"]
TOTAL_DEBT = ["Total Debt"]
CASH = ["Cash Cash Equivalents And Short Term Investments", "Cash And Cash Equivalents"]
EQUITY = ["Stockholders Equity", "Common Stock Equity"]


def _num(x: Any) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _row(df, labels):
    if df is None or getattr(df, "empty", True):
        return None
    for label in labels:
        if label in df.index:
            return df.loc[label]
    return None


def _latest(df, labels) -> Optional[float]:
    row = _row(df, labels)
    if row is None:
        return None
    for col in sorted(df.columns, reverse=True):
        v = _num(row[col])
        if v is not None:
            return v
    return None


def profile_from_info(ticker: str, info: dict) -> Optional[Profile]:
    if not info or info.get("quoteType") != "EQUITY":
        return None
    return Profile(
        ticker=ticker,
        name=info.get("longName") or info.get("shortName") or ticker,
        sector=info.get("sector") or "",
        industry=info.get("industry") or "",
        summary=info.get("longBusinessSummary") or "",
        market_cap=_num(info.get("marketCap")),
        price=_num(info.get("currentPrice") or info.get("regularMarketPrice")),
        trailing_pe=_num(info.get("trailingPE")),
        forward_pe=_num(info.get("forwardPE")),
        revenue_growth_q=_num(info.get("revenueGrowth")),
        earnings_growth_q=_num(info.get("earningsGrowth")),
        quote_type=info.get("quoteType") or "",
    )


def financials_from_frames(ticker: str, income, balance) -> Optional[Financials]:
    """Turn yfinance's annual income statement / balance sheet DataFrames into a Financials."""
    rev, ni = _row(income, REVENUE), _row(income, NET_INCOME)
    if rev is None or ni is None:
        return None
    dates = sorted(c for c in income.columns if _num(rev[c]) is not None and _num(ni[c]) is not None)[-5:]
    if not dates:
        return None
    interest = _latest(income, INTEREST)
    return Financials(
        ticker=ticker,
        fiscal_years=[str(getattr(d, "year", d)) for d in dates],
        revenue=[float(rev[d]) for d in dates],
        net_income=[float(ni[d]) for d in dates],
        ebit=_latest(income, EBIT),
        ebitda=_latest(income, EBITDA),
        interest_expense=abs(interest) if interest is not None else None,
        total_debt=_latest(balance, TOTAL_DEBT),  # includes lease obligations
        cash=_latest(balance, CASH),
        equity=_latest(balance, EQUITY),
    )


class Throttle:
    """Shared by every worker thread: spaces requests out, and when Yahoo says "slow down" it pauses
    everyone (30s, then 1, 2, 4 and at most 5 minutes if it keeps happening) instead of each thread
    hammering away on its own."""

    def __init__(self, min_interval: float = 0.2, clock=time.monotonic, sleep=time.sleep):
        self.min_interval = min_interval
        self._clock, self._sleep = clock, sleep
        self._lock = threading.Lock()
        self._next_ok = 0.0          # earliest time the next request may start
        self._cooldown_until = 0.0
        self._strikes = 0

    def wait(self) -> None:
        with self._lock:
            now = self._clock()
            start = max(now, self._next_ok)
            self._next_ok = start + self.min_interval
        if start > now:
            self._sleep(start - now)

    def penalize(self) -> float:
        """Yahoo refused a request. Returns the length of the pause everyone now observes."""
        with self._lock:
            now = self._clock()
            if now < self._cooldown_until:        # several threads hit the same wall: one pause, not three
                return self._cooldown_until - now
            self._strikes = min(self._strikes + 1, 5)
            pause = min(30 * 2 ** (self._strikes - 1), 300)
            self._cooldown_until = now + pause
            self._next_ok = max(self._next_ok, self._cooldown_until)
            return pause

    def success(self) -> None:
        with self._lock:
            if self._clock() >= self._cooldown_until:
                self._strikes = 0


def _is_rate_limit(exc: Exception) -> bool:
    text = f"{type(exc).__name__} {exc}".lower()
    return "ratelimit" in text or "too many requests" in text or "429" in text


def _call(fn, tries: int, throttle: Throttle):
    for attempt in range(tries):
        throttle.wait()
        try:
            result = fn()
        except Exception as exc:  # noqa: BLE001 - network flakiness and Yahoo refusals look alike
            if attempt == tries - 1:
                raise
            if _is_rate_limit(exc):
                throttle.penalize()
            else:
                time.sleep(1 + attempt + random.random())
            continue
        throttle.success()
        return result


class YahooProvider:
    PROFILE_TTL_H = 24          # prices and P/Es go stale fast
    FINANCIALS_TTL_H = 24 * 7   # statements change quarterly

    def __init__(self, cache: Optional[DiskCache] = None, retries: int = 4, throttle: Optional[Throttle] = None):
        self.cache = cache
        self.retries = retries
        self.throttle = throttle or Throttle()

    def profile(self, ticker: str) -> Optional[Profile]:
        key = f"profile_{ticker}"
        if self.cache is not None:
            hit = self.cache.get(key, ttl_hours=self.PROFILE_TTL_H)
            if hit is not None:
                return Profile(**hit) if hit else None
        import yfinance as yf

        def fetch():
            info = yf.Ticker(ticker).info
            if not info or "quoteType" not in info:
                # Yahoo answered with an empty shell. Treat it as a failure so it is retried and NOT cached
                # as "this company has no data".
                raise RuntimeError("empty response from Yahoo (probably throttled)")
            return info

        prof = profile_from_info(ticker, _call(fetch, self.retries, self.throttle))
        if self.cache is not None:
            self.cache.set(key, asdict(prof) if prof else {})
        return prof

    def financials(self, ticker: str) -> Optional[Financials]:
        key = f"fin_{ticker}"
        if self.cache is not None:
            hit = self.cache.get(key, ttl_hours=self.FINANCIALS_TTL_H)
            if hit:  # an empty entry from an older version meant "no data"; ignore it and ask Yahoo again
                return Financials(**hit)
        import yfinance as yf

        def pull():
            t = yf.Ticker(ticker)
            income, balance = t.income_stmt, t.balance_sheet
            if income is None or getattr(income, "empty", True):
                raise RuntimeError("empty income statement (probably throttled)")
            return income, balance

        income, balance = _call(pull, self.retries, self.throttle)
        fin = financials_from_frames(ticker, income, balance)
        if fin is None:
            seen = ", ".join(str(x) for x in list(income.index)[:12])
            raise RuntimeError(f"statements lack the revenue/net income rows I expect; rows seen: {seen}")
        if self.cache is not None:
            self.cache.set(key, asdict(fin))
        return fin
