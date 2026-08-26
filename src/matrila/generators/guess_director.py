"""G2 — devinette depuis le patronyme du dirigeant.

Union du champ `dirigeant` du CSV et de la liste `dirigeants` renvoyée
par l'API (dédupliquée, ordre stable). Pour PME familiales, le domaine
porte souvent le patronyme et non la raison sociale — c'est le chemin
qui produit `maisonportelada` pour PANIF 4.
"""
from __future__ import annotations

from ..config import MAX_CANDIDATES_PER_GENERATOR, TLDS_DIRECTOR
from ..models import Candidate, Company

GENERATOR_NAME = "G2_director"


def _collect_director_fields(company: Company) -> list[str]:
    """Union CSV + API, ordre stable, doublons éliminés."""
    out: list[str] = []
    seen: set[str] = set()
    if company.dirigeant_csv:
        out.append(company.dirigeant_csv)
        seen.add(company.dirigeant_csv.upper())
    for d in company.dirigeants:
        key = d.upper()
        if key not in seen:
            out.append(d)
            seen.add(key)
    return out


def generate(company: Company) -> list[Candidate]:
    from ..normalize import director_variants, split_director

    roots: list[str] = []
    seen_root: set[str] = set()
    for raw in _collect_director_fields(company):
        usage, birth = split_director(raw)
        for v in director_variants(usage, birth):
            if v not in seen_root:
                roots.append(v)
                seen_root.add(v)

    # BFS par TLD : diversifie les patronymes plutôt que d'épuiser
    # les slots sur les 2 TLDs d'un seul dirigeant.
    out: list[Candidate] = []
    seen_dom: set[str] = set()
    for tld in TLDS_DIRECTOR:
        for root in roots:
            dom = f"{root}.{tld}"
            if dom in seen_dom:
                continue
            out.append(Candidate(
                domain=dom,
                generator=GENERATOR_NAME,
                context=f"variant={root}",
            ))
            seen_dom.add(dom)
            if len(out) >= MAX_CANDIDATES_PER_GENERATOR:
                return out
    return out
