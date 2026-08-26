"""G6 — Recherche du SIREN littéral.

La LCEN oblige les sites pro à afficher leur RCS. Requête `"432 464 022"`
(entre guillemets, format 3+3+3). Rappel faible : `noindex` fréquent sur
les mentions légales, mais quand ça touche, la preuve est déjà faite.
"""
from __future__ import annotations

from ..config import BLACKLIST_DOMAINS, MAX_CANDIDATES_PER_GENERATOR
from ..http import HttpClient
from ..models import Candidate, Company
from ..normalize import registrable_domain

GENERATOR_NAME = "G6_siren"


def _format_siren(siren: str) -> str:
    return f"{siren[:3]} {siren[3:6]} {siren[6:]}"


async def generate(company: Company, http: HttpClient) -> list[Candidate]:
    if not company.siren or len(company.siren) != 9 or not company.siren.isdigit():
        return []
    formatted = _format_siren(company.siren)
    query = f'"{formatted}"'
    from ._search_engines import search_with_fallback
    results = await search_with_fallback(query, http)

    out: list[Candidate] = []
    seen: set[str] = set()
    for rank, r in enumerate(results, start=1):
        dom = registrable_domain(r.get("href", ""))
        if not dom or dom in seen or dom in BLACKLIST_DOMAINS:
            continue
        seen.add(dom)
        out.append(Candidate(
            domain=dom, generator=GENERATOR_NAME,
            context=f"query={query!r} rank={rank}",
        ))
        if len(out) >= MAX_CANDIDATES_PER_GENERATOR:
            break
    return out
