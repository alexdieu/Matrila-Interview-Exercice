"""G3 — Wikidata via SPARQL, une seule requête pour tout le lot.

Wikidata expose le SIREN en `wdt:P1616` et le site officiel en
`wdt:P856`. On interroge par identifiant, jamais par nom. Un unique
POST SPARQL récupère tous les sites officiels connus pour les 500
SIRENs. Rendement attendu faible, coût réseau quasi nul.
"""
from __future__ import annotations

from ..http import HttpClient
from ..models import Candidate

GENERATOR_NAME = "G3_wikidata"
WIKIDATA_SPARQL = "https://query.wikidata.org/sparql"


async def generate_bulk(
    sirens: list[str], http: HttpClient,
) -> dict[str, list[Candidate]]:
    """Retourne un dict {siren: [Candidate, ...]}.

    La clé existe pour tout SIREN d'entrée, avec une liste vide en cas
    d'absence chez Wikidata. Une seule requête réseau, mise en cache.
    """
    from ..normalize import registrable_domain

    uniq = sorted({s for s in sirens if s and s.isdigit() and len(s) == 9})
    out: dict[str, list[Candidate]] = {s: [] for s in uniq}
    if not uniq:
        return out

    values = " ".join(f'"{s}"' for s in uniq)
    query = (
        "SELECT ?siren ?website WHERE {\n"
        f"  VALUES ?siren {{ {values} }}\n"
        "  ?item wdt:P1616 ?siren .\n"
        "  OPTIONAL { ?item wdt:P856 ?website }\n"
        "}"
    )

    resp = await http.post_form(
        WIKIDATA_SPARQL,
        {"query": query, "format": "json"},
        check_robots=False,
    )
    if not resp.ok:
        return out
    try:
        data = resp.json()
    except Exception:
        return out

    seen_per: dict[str, set[str]] = {s: set() for s in uniq}
    for b in data.get("results", {}).get("bindings", []):
        siren = (b.get("siren") or {}).get("value")
        website = (b.get("website") or {}).get("value")
        if not siren or not website or siren not in out:
            continue
        dom = registrable_domain(website)
        if not dom or dom in seen_per[siren]:
            continue
        out[siren].append(Candidate(
            domain=dom,
            generator=GENERATOR_NAME,
            context=f"wikidata_p856={website}",
        ))
        seen_per[siren].add(dom)
    return out
