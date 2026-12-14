"""The two questions numbers can't answer, handled by Claude:

  * Can you explain how it makes money?
  * What would have to go wrong for you to sell?

Claude only sees the company's Yahoo Finance business description plus the screener's own numbers, and is told to
say "can't explain" rather than guess. It answers through a tool call so the output is always structured.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from typing import Optional

from .cache import DiskCache
from .fmt import mult, pct
from .models import CompanyResult, Narrative

DEFAULT_MODEL = "claude-sonnet-5-5"

SYSTEM = """You are an equity-research assistant helping an individual investor screen companies against a checklist. \
You are given one company's business description (from Yahoo Finance; it can be thin or promotional) and a few numbers \
computed by a screener. Answer by calling the record_assessment tool.

Rules:
- Use only the information provided. Do not add facts about the company from memory that the description does not \
support. If you are unsure, say so.
- "Explainable" means you can say, in two or three plain sentences, WHO pays the company, for WHAT, and how that turns \
into profit (subscriptions, per-unit sales, fees, advertising, contracts, and so on). If the description is too vague, \
is mostly buzzwords, or the company has no real revenue model yet, set explainable=false and say why in \
unexplainable_reason.
- thesis_breakers are the things that would have to go wrong for an owner to sell: 3 to 5 events specific to THIS \
business (losing a major customer, a pricing or reimbursement change, a regulatory ruling, a key product line shrinking, \
a new competitor undercutting it, reckless acquisitions...). Write each so a person could check it in a quarterly report \
or the news, and include a metric or threshold where you can. Do not repeat the generic numeric tripwires listed in the \
input; those are already covered.
- Plain language. No hype, no price targets, no buy or sell recommendation."""

TOOL = {
    "name": "record_assessment",
    "description": "Record the assessment of the company.",
    "input_schema": {
        "type": "object",
        "properties": {
            "explainable": {
                "type": "boolean",
                "description": "True only if the description makes clear who pays the company, for what, and how it earns a profit.",
            },
            "how_it_makes_money": {
                "type": "string",
                "description": "Two or three plain sentences. If not explainable, say what is unclear.",
            },
            "revenue_drivers": {
                "type": "array", "items": {"type": "string"},
                "description": "Two to four main sources of revenue or the levers that move it.",
            },
            "thesis_breakers": {
                "type": "array", "items": {"type": "string"},
                "description": "Three to five specific, checkable events that would justify selling.",
            },
            "unexplainable_reason": {
                "type": "string",
                "description": "Only when explainable is false: why the business model can't be explained.",
            },
        },
        "required": ["explainable", "how_it_makes_money", "thesis_breakers"],
    },
}


def build_payload(r: CompanyResult) -> dict:
    p, f, m = r.profile, r.financials, r.metrics
    return {
        "company": p.name,
        "ticker": p.ticker,
        "sector": p.sector,
        "industry": p.industry,
        "business_description": p.summary[:3500],
        "fiscal_years": f.fiscal_years if f else [],
        "annual_revenue_usd": f.revenue if f else [],
        "annual_net_income_usd": f.net_income if f else [],
        "revenue_cagr": pct(m.get("revenue_cagr")),
        "net_debt_to_ebitda": mult(m.get("net_debt_to_ebitda")),
        "trailing_pe": p.trailing_pe,
        "peer_median_pe": r.peer_pe,
        "generic_numeric_tripwires_already_covered": r.tripwires,
    }


def _to_narrative(data: dict) -> Narrative:
    return Narrative(
        explainable=bool(data.get("explainable")),
        how_it_makes_money=str(data.get("how_it_makes_money") or "").strip(),
        revenue_drivers=[str(x) for x in data.get("revenue_drivers") or []],
        thesis_breakers=[str(x) for x in data.get("thesis_breakers") or []],
        unexplainable_reason=str(data.get("unexplainable_reason") or "").strip(),
    )


class ClaudeNarrator:
    def __init__(self, model: str = DEFAULT_MODEL, client=None, cache: Optional[DiskCache] = None,
                 max_tokens: int = 4096):
        if client is None:
            import anthropic

            client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY
        self.client = client
        self.model = model
        self.cache = cache
        self.max_tokens = max_tokens

    def __call__(self, r: CompanyResult) -> Narrative:
        payload = build_payload(r)
        digest = hashlib.sha1(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:16]
        key = f"narr_{r.ticker}_{self.model}_{digest}"
        if self.cache is not None:
            hit = self.cache.get(key, ttl_hours=24 * 30)
            if hit:
                return Narrative(**hit)
        content = "Assess this company:\n\n" + json.dumps(payload, indent=2, default=str)
        try:
            block, why = None, ""
            for attempt in range(2):
                # Newer models reject a *forced* tool call ("tool_choice type tool/any not supported"), so we let the
                # model choose ("auto") and insist in the prompt. If it answers in plain text anyway, ask once more.
                resp = self.client.messages.create(
                    model=self.model,
                    max_tokens=self.max_tokens,
                    system=SYSTEM,
                    tools=[TOOL],
                    tool_choice={"type": "auto"},
                    messages=[{"role": "user", "content": content + (
                        "" if attempt == 0 else "\n\nYou must answer by calling the record_assessment tool.")}],
                )
                block = next((b for b in resp.content if getattr(b, "type", None) == "tool_use"), None)
                if block is not None:
                    break
                text = " ".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", None) == "text")
                why = f"stop_reason={getattr(resp, 'stop_reason', '?')}; said: {text[:120]!r}"
            if block is None:
                return Narrative(error=f"model did not call the tool ({why})")
            narrative = _to_narrative(dict(block.input))
        except Exception as exc:  # noqa: BLE001 - one bad company shouldn't kill the run
            return Narrative(error=f"{type(exc).__name__}: {exc}")
        if self.cache is not None:
            self.cache.set(key, asdict(narrative))
        return narrative
