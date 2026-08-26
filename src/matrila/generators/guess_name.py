"""G1 — devinette depuis la raison sociale.

Fonction pure. Croise `variants_from_name` avec les TLDs de config.
Aucune décision : ratisse large, laisse le vérificateur trancher.
"""
from __future__ import annotations

from ..config import MAX_CANDIDATES_PER_GENERATOR, TLDS_NAME
from ..models import Candidate, Company

GENERATOR_NAME = "G1_name"


def generate(company: Company) -> list[Candidate]:
    """Renvoie des candidats à partir de la raison sociale complète
    (fallback : dénomination CSV). Sigle et noms commerciaux servent de
    sources supplémentaires quand ils existent."""
    from ..normalize import variants_from_name

    # Ordre : raison sociale d'abord (elle génère le variant le plus
    # naturel), puis sigle et alias (souvent la vraie racine du domaine
    # sur les PME industrielles — SODIPA plutôt que SOC DISTRI ...),
    # puis noms commerciaux.
    seeds: list[str] = []
    if company.denomination:
        seeds.append(company.denomination)
    if company.sigle:
        seeds.append(company.sigle)
    for a in company.aliases:
        seeds.append(a)
    for nc in company.noms_commerciaux:
        seeds.append(nc)

    roots: list[str] = []
    seen_root: set[str] = set()
    for s in seeds:
        for v in variants_from_name(s):
            if v not in seen_root:
                roots.append(v)
                seen_root.add(v)

    # BFS par TLD : on remplit d'abord tous les roots en .fr, puis
    # .com, etc. Diversifie les racines au lieu de brûler les 10 slots
    # sur les TLDs d'un seul mot.
    out: list[Candidate] = []
    seen_dom: set[str] = set()
    for tld in TLDS_NAME:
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
