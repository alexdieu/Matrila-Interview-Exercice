"""G4 — Moteur de recherche (DuckDuckGo via `ddgs`).

Coûteux : la détection de bot se déclenche bien avant 30 req/min. On
plafonne à 0.4 rps (une requête toutes les 2.5s) et on cache
agressivement. Un échec de recherche PROPAGE une exception → FAILED
au niveau pipeline (pas ABSTAINED).

Le générateur G5 (aggregators) consomme les mêmes résultats bruts,
d'où le helper `search_raw` partagé.
"""
from __future__ import annotations

from ..config import BLACKLIST_DOMAINS, MAX_CANDIDATES_PER_GENERATOR
from ..http import HttpClient
from ..models import Candidate, Company
from ..normalize import registrable_domain, strip_accents, strip_legal_forms

GENERATOR_NAME = "G4_search"


def _query_for(company: Company) -> str:
    name = company.denomination or ""
    ville = company.ville_csv or ""
    q = f"{name} {ville}".strip()
    return q


async def search_raw(company: Company, http: HttpClient) -> list[dict]:
    """Retourne les résultats bruts (list[{title, href, body, engine}]).

    Partagé entre G4 (filtrage tokens+non-blacklist) et G5 (extraction
    de sites via fiches d'agrégateurs). Utilise DDG puis Mojeek en
    repli via `_search_engines.search_with_fallback`. Une seule
    requête par entreprise (cached).
    """
    from ._search_engines import search_with_fallback
    query = _query_for(company)
    if not query:
        return []
    return await search_with_fallback(query, http)


def generate(company: Company, raw_results: list[dict]) -> list[Candidate]:
    """Filtre les résultats non-blacklist dont le domaine contient un
    token du nom (>=4 chars). Le filtrage évite les faux positifs sur
    des noms très courts (`DUPUY` matcherait n'importe quel domaine)."""
    query = _query_for(company)
    stripped = strip_legal_forms(company.denomination)
    tokens = [t for t in stripped.split() if len(t) >= 4]
    out: list[Candidate] = []
    seen: set[str] = set()
    for rank, r in enumerate(raw_results, start=1):
        url = r.get("href", "")
        dom = registrable_domain(url)
        if not dom or dom in seen:
            continue
        if dom in BLACKLIST_DOMAINS:
            continue  # les agrégateurs partent à G5
        dom_norm = strip_accents(dom).lower()
        if tokens and not any(t in dom_norm for t in tokens):
            # Aucun token du nom dans le domaine → probablement un
            # article/blog qui parle de l'entreprise, pas son site.
            continue
        seen.add(dom)
        out.append(Candidate(
            domain=dom, generator=GENERATOR_NAME,
            context=f"query={query!r} rank={rank}",
        ))
        if len(out) >= MAX_CANDIDATES_PER_GENERATOR:
            break
    return out
