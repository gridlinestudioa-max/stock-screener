"""Offline tests: synthetic companies with known outcomes, a fake data provider, and a stub Claude client."""
import json
from types import SimpleNamespace

import pandas as pd
import pytest

from screener import criteria as C
from screener.config import Thresholds, load_thresholds
from screener.data import financials_from_frames, profile_from_info
from screener.models import CompanyResult, Financials, Narrative, Profile
from screener.narrative import ClaudeNarrator
from screener.pipeline import run_screen
from screener.report import build_html, write_all
from screener.universe import parse_nasdaqtrader, parse_ticker_text

TH = Thresholds()


# ------------------------------------------------------------------------------ factories

def prof(t, pe=15.0, industry="Widgets", sector="Industrials", mcap=2e9, rev_q=0.08, **kw):
    return Profile(ticker=t, name=f"{t} Corp", sector=sector, industry=industry, summary=f"{t} makes widgets.",
                   market_cap=mcap, price=10.0, trailing_pe=pe, revenue_growth_q=rev_q, quote_type="EQUITY", **kw)


def fin(t, revenue=(100, 110, 121, 133), ni=(10, 11, 12.5, 14), debt=100.0, cash=50.0,
        ebit=20.0, ebitda=26.0, interest=2.0):
    return Financials(ticker=t, fiscal_years=["2021", "2022", "2023", "2024"][-len(revenue):],
                      revenue=list(revenue), net_income=list(ni), ebit=ebit, ebitda=ebitda,
                      interest_expense=interest, total_debt=debt, cash=cash)


class FakeProvider:
    def __init__(self, profiles, fins):
        self.profiles, self.fins = {p.ticker: p for p in profiles}, {f.ticker: f for f in fins}

    def profile(self, t):
        return self.profiles.get(t)

    def financials(self, t):
        return self.fins.get(t)


def good_narrator(r):
    return Narrative(explainable=True, how_it_makes_money="It sells widgets to factories.",
                     revenue_drivers=["widget volume"], thesis_breakers=["loses its biggest customer", "price war"])


# 6 peers in 'Widgets' with P/E 20 -> peer median 20. They have no statements, so they never pass.
FILLERS = [prof(f"F{i}", pe=20.0) for i in range(6)]


def scenario():
    profiles = FILLERS + [
        prof("GOOD", pe=15), prof("GOOD2", pe=10), prof("PRICEY", pe=22), prof("HOT", pe=40), prof("LOSS", pe=None),
        prof("SPX", pe=15), prof("FLAT", pe=15), prof("SHRINKQ", pe=15, rev_q=-0.05), prof("NIFALL", pe=15),
        prof("LEVERED", pe=15), prof("THINCOV", pe=15), prof("NETCASH", pe=15),
        prof("TINY", pe=15, mcap=50e6), prof("BANK", pe=15, sector="Financial Services"),
        prof("LONER", pe=15, industry="Unique", sector="Unique"),
    ]
    fins = [
        fin("GOOD"),
        fin("GOOD2", revenue=(100, 120, 144, 173), ni=(10, 12, 15, 19), debt=10, cash=60),
        fin("SPX"), fin("FLAT", revenue=(100, 100, 100, 100)), fin("SHRINKQ"),
        fin("NIFALL", ni=(10, 12, 14, 9)),
        fin("LEVERED", debt=500), fin("THINCOV", interest=10.0), fin("NETCASH", debt=20, cash=90),
        fin("LONER"), fin("TINY"), fin("BANK"),
    ]
    return FakeProvider(profiles, fins)


def run(narrator=good_narrator, **kw):
    tickers = [p for p in scenario().profiles]
    return run_screen(tickers, {"SPX"}, scenario(), TH, narrator, workers=2, log=lambda m: None, **kw)


# ------------------------------------------------------------------------------ pipeline

def test_sp500_member_is_never_considered():
    res = run()
    assert "SPX" not in {r.ticker for r in res.results}
    assert res.sp500_excluded == 1


def test_end_to_end_outcomes():
    res = run(narrator=lambda r: good_narrator(r) if r.ticker != "NETCASH"
              else Narrative(explainable=False, unexplainable_reason="description is all buzzwords"))
    by = {r.ticker: r for r in res.results}

    assert {r.ticker for r in res.finalists} == {"GOOD", "GOOD2"}
    assert [r.ticker for r in res.unexplained] == ["NETCASH"]
    assert res.unexplained[0].narrative.why_not == "description is all buzzwords"

    assert "valuation_pe" in by["HOT"].failed                        # P/E 40 > 25
    assert "valuation_peers" in by["PRICEY"].failed                  # 22 > peer median 20
    assert "valuation_pe" not in by["PRICEY"].failed
    assert "valuation_pe" in by["LOSS"].failed                       # no P/E
    assert "revenue_growth" in by["FLAT"].failed
    assert "revenue_growth" in by["SHRINKQ"].failed                  # latest quarter shrinking
    assert "profit_growth" in by["NIFALL"].failed
    assert "leverage" in by["LEVERED"].failed                        # 450 / 26 = 17x
    assert "leverage" in by["THINCOV"].failed                        # coverage 2x
    assert "valuation_peers" in by["LONER"].failed                   # no peers
    assert "TINY" not in by and "BANK" not in by                     # size / sector filters


def test_ordering_rewards_growth_cheapness_and_low_debt():
    res = run()
    # GOOD2 is faster-growing, cheaper and net cash. NETCASH ties GOOD on growth and price but has no net debt.
    assert [r.ticker for r in res.finalists] == ["GOOD2", "NETCASH", "GOOD"]


def test_tied_values_share_a_rank():
    assert C._positions([5, 5, 1], higher_is_better=True) == [0.5, 0.5, 2.0]
    assert C._positions([None, 2, 2], higher_is_better=False) == [2.0, 0.5, 0.5]


def test_funnel_is_monotonic_after_universe_step():
    res = run()
    counts = [n for label, n in res.funnel if label != "Tickers in universe"]
    assert counts == sorted(counts, reverse=True)


def test_without_llm_numbers_only():
    res = run(narrator=None)
    assert res.finalists == [] and res.unexplained == []
    assert {r.ticker for r in res.numbers_only} == {"GOOD", "GOOD2", "NETCASH"}


def test_failed_model_call_is_not_a_finalist():
    def boom(r):
        raise RuntimeError("api down")
    res = run(narrator=boom)
    assert res.finalists == []
    assert all(not r.narrative.ok for r in res.unexplained)


def test_provider_exception_is_counted_not_fatal():
    class Flaky(FakeProvider):
        def financials(self, t):
            if t == "GOOD":
                raise TimeoutError("yahoo")
            return super().financials(t)
    sc = scenario()
    prov = Flaky(list(sc.profiles.values()), list(sc.fins.values()))
    res = run_screen(list(prov.profiles), {"SPX"}, prov, TH, good_narrator, workers=2, log=lambda m: None)
    assert res.fetch_errors == 1
    assert "GOOD" not in {r.ticker for r in res.finalists}


# ------------------------------------------------------------------------------ criteria edge cases

def test_net_cash_passes_leverage_even_without_ebitda():
    f = fin("X", debt=10, cash=50, ebitda=None)
    assert C.check_leverage(f, C.compute_metrics(prof("X"), f), TH).passed


def test_net_debt_with_no_ebitda_fails():
    f = fin("X", debt=100, cash=10, ebitda=None)
    assert not C.check_leverage(f, C.compute_metrics(prof("X"), f), TH).passed


def test_too_little_history_fails_growth():
    f = fin("X", revenue=(100, 120), ni=(10, 12))
    checks = C.check_growth(prof("X"), f, C.compute_metrics(prof("X"), f), TH)
    assert not any(c.passed for c in checks)


def test_turnaround_to_profit_counts_as_growing():
    f = fin("X", ni=(-5, -2, -1, 4))
    m = C.compute_metrics(prof("X"), f)
    assert {c.name: c.passed for c in C.check_growth(prof("X"), f, m, TH)}["profit_growth"]


def test_thresholds_are_tunable():
    f = fin("X", revenue=(100, 101, 102, 103))
    p = prof("X")
    m = C.compute_metrics(p, f)
    assert not C.check_growth(p, f, m, TH)[0].passed
    loose = Thresholds(min_revenue_cagr=0.0)
    assert C.check_growth(p, f, m, loose)[0].passed


def test_tripwires_mention_current_numbers():
    f = fin("X")
    m = C.compute_metrics(prof("X"), f)
    text = " ".join(C.build_tripwires(prof("X"), m, 20.0, TH))
    assert "Net debt / EBITDA rises above 4x" in text and "P/E expands above 30" in text


# ------------------------------------------------------------------------------ Claude stage

class StubClient:
    def __init__(self, tool_input=None, exc=None):
        self.calls, self._in, self._exc = [], tool_input, exc
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        if self._exc:
            raise self._exc
        return SimpleNamespace(content=[SimpleNamespace(type="tool_use", input=self._in)])


def make_result():
    r = CompanyResult(profile=prof("GOOD"), financials=fin("GOOD"), peer_pe=20.0)
    r.metrics = C.compute_metrics(r.profile, r.financials)
    r.tripwires = C.build_tripwires(r.profile, r.metrics, 20.0, TH)
    return r


def test_narrator_parses_forced_tool_call():
    client = StubClient({"explainable": True, "how_it_makes_money": "Sells widgets.",
                         "revenue_drivers": ["volume"], "thesis_breakers": ["a", "b", "c"]})
    n = ClaudeNarrator("m", client=client)(make_result())
    assert n.ok and n.thesis_breakers == ["a", "b", "c"]
    kw = client.calls[0]
    assert kw["tool_choice"] == {"type": "tool", "name": "record_assessment"}
    assert "GOOD makes widgets." in kw["messages"][0]["content"]


def test_narrator_needs_two_specific_triggers():
    client = StubClient({"explainable": True, "how_it_makes_money": "Sells widgets.", "thesis_breakers": ["only one"]})
    n = ClaudeNarrator("m", client=client)(make_result())
    assert not n.ok and "sell triggers" in n.why_not


def test_narrator_swallows_api_errors():
    n = ClaudeNarrator("m", client=StubClient(exc=RuntimeError("boom")))(make_result())
    assert not n.ok and n.error.startswith("RuntimeError")


def test_narrator_uses_cache(tmp_path):
    from screener.cache import DiskCache
    cache = DiskCache(tmp_path)
    client = StubClient({"explainable": True, "how_it_makes_money": "Sells widgets.", "thesis_breakers": ["a", "b"]})
    narr = ClaudeNarrator("m", client=client, cache=cache)
    narr(make_result()); narr(make_result())
    assert len(client.calls) == 1


# ------------------------------------------------------------------------------ report

def test_report_escapes_model_text_and_writes_files(tmp_path):
    def evil(r):
        return Narrative(explainable=True, how_it_makes_money="<script>alert(1)</script>",
                         thesis_breakers=["<b>x</b>", "y"])
    res = run(narrator=evil)
    paths = write_all(str(tmp_path), res, TH, ran_llm=True)
    page = paths["html"].read_text()
    assert "<script>alert(1)</script>" not in page and "&lt;script&gt;" in page
    assert "GOOD2" in page and "SPX" not in page

    rows = paths["csv"].read_text().splitlines()
    assert rows[0].startswith("ticker,name") and any(r.startswith("GOOD,") and "PASS" in r for r in rows)
    data = json.loads(paths["json"].read_text())
    assert [c["profile"]["ticker"] for c in data["finalists"]] == ["GOOD2", "NETCASH", "GOOD"]


def test_no_llm_report_says_questions_not_run():
    page = build_html(run(narrator=None), TH, ran_llm=False)
    assert "not run" in page.lower()


# ------------------------------------------------------------------------------ universe / config / yahoo parsing

def test_parse_nasdaqtrader_keeps_only_common_stock():
    text = ("Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares\n"
            "AAAA|Alpha Inc. - Common Stock|Q|N|N|100|N|N\n"
            "BBBB|Beta ETF|G|N|N|100|Y|N\n"
            "CCCC|Gamma Corp. - Warrants|S|N|N|100|N|N\n"
            "DDDD|Delta Inc. - Common Stock|Q|Y|N|100|N|N\n"
            "EEEE|Epsilon Inc. - Common Stock|Q|N|D|100|N|N\n"
            "BRK.B|Berkshire - Class B|Q|N|N|100|N|N\n"
            "File Creation Time: 1214202612:00||||||\n")
    assert parse_nasdaqtrader(text, "Symbol") == ["AAAA", "BRK-B"]


def test_parse_ticker_text_formats():
    assert parse_ticker_text("aapl, msft\nBRK.B") == ["AAPL", "MSFT", "BRK-B"]
    assert parse_ticker_text("Symbol,Security\nAAPL,Apple Inc.\nBRK.B,Berkshire\n") == ["AAPL", "BRK-B"]


def test_typed_tickers_are_never_silently_dropped():
    assert parse_ticker_text("SHRINKQ, GOOD2 ,F0") == ["SHRINKQ", "GOOD2", "F0"]


def test_config_rejects_unknown_keys(tmp_path):
    f = tmp_path / "t.toml"
    f.write_text("max_pe = 18\nmax_pee = 3\n")
    with pytest.raises(ValueError, match="max_pee"):
        load_thresholds(str(f))
    f.write_text('max_pe = 18\nexclude_sectors = ["Utilities"]\n')
    th = load_thresholds(str(f))
    assert th.max_pe == 18 and th.exclude_sectors == ("Utilities",)


def test_yahoo_frames_parse_like_yfinance_output():
    cols = [pd.Timestamp(f"{y}-12-31") for y in (2024, 2023, 2022, 2021)]  # yfinance: newest first
    income = pd.DataFrame(
        {cols[0]: [133, 14, 20, 26, -2], cols[1]: [121, 12.5, 18, 24, -2], cols[2]: [110, 11, 16, 21, -2],
         cols[3]: [100, 10, None, None, None]},
        index=["Total Revenue", "Net Income", "EBIT", "EBITDA", "Interest Expense"])
    balance = pd.DataFrame({cols[0]: [100, 50], cols[1]: [90, 40]},
                           index=["Total Debt", "Cash Cash Equivalents And Short Term Investments"])
    f = financials_from_frames("X", income, balance)
    assert f.revenue == [100, 110, 121, 133] and f.fiscal_years == ["2021", "2022", "2023", "2024"]
    assert (f.ebit, f.ebitda, f.interest_expense) == (20, 26, 2)   # interest stored as a positive number
    assert (f.total_debt, f.cash) == (100, 50)


def test_yahoo_missing_rows_degrade_gracefully():
    income = pd.DataFrame({pd.Timestamp("2024-12-31"): [100]}, index=["Total Revenue"])
    assert financials_from_frames("X", income, pd.DataFrame()) is None  # no net income row


def test_profile_from_info_filters_non_equities_and_bad_numbers():
    assert profile_from_info("SPY", {"quoteType": "ETF"}) is None
    p = profile_from_info("X", {"quoteType": "EQUITY", "trailingPE": "Infinity", "marketCap": 5e8,
                                "longName": "X Inc", "sector": "Tech"})
    assert p.trailing_pe is None and p.market_cap == 5e8 and p.name == "X Inc"


# ------------------------------------------------------------------------------ command line wiring

def test_cli_end_to_end_with_fake_provider(tmp_path, monkeypatch, capsys):
    from screener import cli
    monkeypatch.setattr(cli, "YahooProvider", lambda cache: scenario())
    sp = tmp_path / "sp500.txt"
    sp.write_text("SPX\n")
    tickers = ",".join(scenario().profiles)
    rc = cli.main(["--tickers", tickers, "--sp500-file", str(sp), "--no-llm", "--out-dir", str(tmp_path / "out"),
                   "--cache-dir", str(tmp_path / "cache"), "--workers", "2"])
    assert rc == 0
    assert (tmp_path / "out" / "report.html").exists() and (tmp_path / "out" / "results.csv").exists()
    printed = capsys.readouterr().out
    assert "GOOD2" in printed and "SPX" not in printed


def test_cli_requires_api_key_unless_no_llm(monkeypatch, capsys):
    from screener import cli
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert cli.main(["--tickers", "AAA"]) == 2
    assert "--no-llm" in capsys.readouterr().err


def test_cli_stops_if_sp500_list_unavailable(monkeypatch, tmp_path, capsys):
    from screener import cli
    from screener.universe import UniverseError

    def fail(*a, **k):
        raise UniverseError("no list")
    monkeypatch.setattr(cli, "load_sp500", fail)
    assert cli.main(["--tickers", "AAA", "--no-llm", "--cache-dir", str(tmp_path)]) == 1
    assert "no list" in capsys.readouterr().err


# ------------------------------------------------------------------------------ incomplete-data guard (weekly page)

def test_cli_flags_incomplete_run_when_many_downloads_fail(tmp_path, monkeypatch, capsys):
    from screener import cli

    class Throttled(FakeProvider):
        def profile(self, t):
            if t.startswith("F") or t in ("GOOD", "HOT"):   # 8 of 21 tickers time out
                raise TimeoutError("yahoo rate limit")
            return super().profile(t)

    sc = scenario()
    monkeypatch.setattr(cli, "YahooProvider", lambda cache: Throttled(list(sc.profiles.values()), list(sc.fins.values())))
    sp = tmp_path / "sp.txt"; sp.write_text("SPX\n")
    rc = cli.main(["--tickers", ",".join(sc.profiles), "--sp500-file", str(sp), "--no-llm",
                   "--out-dir", str(tmp_path / "o"), "--cache-dir", str(tmp_path / "c"), "--workers", "2"])
    assert rc == 3
    assert "INCOMPLETE" in capsys.readouterr().err
    assert (tmp_path / "o" / "report.html").exists()          # still written, so you can look at it


def test_few_failures_are_tolerated(tmp_path, monkeypatch):
    from screener import cli

    class OneBad(FakeProvider):
        def profile(self, t):
            if t == "HOT":
                raise TimeoutError("blip")
            return super().profile(t)

    sc = scenario()
    monkeypatch.setattr(cli, "YahooProvider", lambda cache: OneBad(list(sc.profiles.values()), list(sc.fins.values())))
    sp = tmp_path / "sp.txt"; sp.write_text("SPX\n")
    rc = cli.main(["--tickers", ",".join(sc.profiles), "--sp500-file", str(sp), "--no-llm",
                   "--out-dir", str(tmp_path / "o"), "--cache-dir", str(tmp_path / "c"), "--workers", "2"])
    assert rc == 0


def test_report_is_unlisted_and_phone_friendly():
    page = build_html(run(narrator=None), TH, ran_llm=False)
    assert 'name=robots content=noindex' in page and 'name=viewport' in page
