"""Which tickers to look at, and which of them are in the S&P 500 (and therefore excluded)."""
from __future__ import annotations

import csv
import re
from io import StringIO
from pathlib import Path
from typing import Callable, Optional

from .cache import DiskCache

UA = "Mozilla/5.0 (compatible; stock-screener/0.1)"

NASDAQ_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
OTHER_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"

# Tried in order; the first one that returns a plausible list wins.
SP500_SOURCES = (
    ("Wikipedia", "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies", "html"),
    ("datasets/s-and-p-500-companies (GitHub)",
     "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv", "csv"),
)

_TICKER_RE = re.compile(r"^[A-Z]{1,5}(?:[.-][A-Z])?$")  # strict: used to clean the exchange listings
_USER_TICKER_RE = re.compile(r"^[A-Za-z0-9]{1,10}(?:[.-][A-Za-z0-9]{1,3})?$")  # lenient: never drop what you typed
_JUNK_NAME_RE = re.compile(
    r"\b(warrants?|rights?|units?|preferred|notes?|debentures?|depositary|acquisition corp\w*)\b", re.I
)


class UniverseError(RuntimeError):
    pass


def norm_ticker(s: str) -> str:
    """Yahoo Finance spells class shares with a hyphen (BRK-B), index lists use a dot (BRK.B)."""
    return s.strip().upper().replace(".", "-")


def parse_ticker_text(text: str) -> list:
    """Accepts a CSV with a Symbol/Ticker column, or tickers separated by newlines/commas/spaces."""
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    if not lines:
        return []
    header = [h.strip().lower() for h in next(csv.reader([lines[0]]))]
    col = next((i for i, h in enumerate(header) if h in ("symbol", "ticker")), None)
    out = []
    if col is not None:
        for row in csv.reader(lines[1:]):
            if len(row) > col and row[col].strip():
                out.append(norm_ticker(row[col]))
    else:
        for ln in lines:
            for tok in re.split(r"[,\s;]+", ln.strip()):
                if tok and _USER_TICKER_RE.match(tok):
                    out.append(norm_ticker(tok))
    return list(dict.fromkeys(out))


def read_ticker_file(path: str) -> list:
    return parse_ticker_text(Path(path).read_text(encoding="utf-8-sig"))


def _download(url: str) -> str:
    import requests

    resp = requests.get(url, headers={"User-Agent": UA}, timeout=30)
    resp.raise_for_status()
    return resp.text


# ---------------------------------------------------------------------------- S&P 500

def _parse_sp500_html(text: str) -> list:
    import pandas as pd

    for table in pd.read_html(StringIO(text)):
        if "Symbol" in table.columns:
            return list(dict.fromkeys(norm_ticker(str(s)) for s in table["Symbol"].dropna()))
    return []


def load_sp500(path: Optional[str] = None, cache: Optional[DiskCache] = None,
               log: Callable[[str], None] = print) -> set:
    """The exclusion list. This is a hard requirement, so failing to get it is an error, not a shrug."""
    if path:
        tickers = set(read_ticker_file(path))
        if len(tickers) < 400:
            log(f"WARNING: {path} has only {len(tickers)} tickers; the S&P 500 has about 500. "
                "Anything missing from that file will NOT be excluded.")
        return tickers

    if cache is not None:
        hit = cache.get("sp500", ttl_hours=24 * 7)
        if hit:
            return set(hit)

    problems = []
    for name, url, kind in SP500_SOURCES:
        try:
            text = _download(url)
            tickers = _parse_sp500_html(text) if kind == "html" else parse_ticker_text(text)
            if len(tickers) >= 400:
                if cache is not None:
                    cache.set("sp500", sorted(tickers))
                return set(tickers)
            problems.append(f"{name}: only {len(tickers)} tickers parsed")
        except Exception as exc:  # noqa: BLE001 - any failure just means "try the next source"
            problems.append(f"{name}: {type(exc).__name__}: {exc}")
    raise UniverseError(
        "Could not load the S&P 500 list, so I can't apply the 'not in S&P 500' rule.\n  "
        + "\n  ".join(problems)
        + "\nDownload a list yourself (one ticker per line, or a CSV with a 'Symbol' column) "
          "and pass it with --sp500-file."
    )


# ---------------------------------------------------------------------------- US listings

def parse_nasdaqtrader(text: str, symbol_col: str) -> list:
    """Parse one of Nasdaq Trader's pipe-delimited symbol directories into plain common-stock tickers."""
    out = []
    for row in csv.DictReader(StringIO(text), delimiter="|"):
        sym = (row.get(symbol_col) or "").strip()
        if not sym or sym.startswith("File Creation Time"):
            continue
        if (row.get("Test Issue") or "N").strip() != "N":
            continue
        if (row.get("ETF") or "N").strip() != "N":
            continue
        if (row.get("Financial Status") or "N").strip() != "N":  # deficient / delinquent filers
            continue
        if _JUNK_NAME_RE.search(row.get("Security Name") or ""):
            continue
        if not _TICKER_RE.match(sym):
            continue  # drops preferreds ("$"), odd suffixes, etc.
        out.append(norm_ticker(sym))
    return out


def load_us_universe(cache: Optional[DiskCache] = None, log: Callable[[str], None] = print) -> list:
    if cache is not None:
        hit = cache.get("us_universe", ttl_hours=24 * 7)
        if hit:
            return hit
    tickers = []
    try:
        tickers += parse_nasdaqtrader(_download(NASDAQ_URL), "Symbol")
        tickers += parse_nasdaqtrader(_download(OTHER_URL), "ACT Symbol")
    except Exception as exc:  # noqa: BLE001
        raise UniverseError(
            f"Could not download the Nasdaq/NYSE listing ({type(exc).__name__}: {exc}). "
            "Pass your own tickers with --tickers or --tickers-file."
        ) from exc
    tickers = sorted(set(tickers))
    if len(tickers) < 1000:
        raise UniverseError(f"Listing looks too small ({len(tickers)} tickers); refusing to continue.")
    if cache is not None:
        cache.set("us_universe", tickers)
    log(f"Loaded {len(tickers)} US-listed common-stock tickers.")
    return tickers
