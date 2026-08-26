"""G5 — Fiches d'agrégateurs.

Certaines fiches (societe.com, pappers.fr, usinenouvelle.com…) exposent
un SIREN ET un champ "site web" dans le même enregistrement. Excellent
générateur de candidats, preuve nulle.

Discipline critique :
- On ne renvoie JAMAIS le domaine de l'agrégateur lui-même
  (BLACKLIST_DOMAINS s'en charge en aval).
- On exige que le SIREN cible apparaisse sur la fiche avant d'en
  extraire quoi que ce soit — c'est ce qui empêche la mauvaise fiche
  d'un homonyme de polluer les candidats.
- C'est ce chemin précis qui produit `maisonportelada.fr` pour PANIF 4 :
  on le laisse traverser jusqu'au vérificateur, qui le tuera sur
  l'absence de SIREN au bout.
"""
from __future__ import annotations

import re

from selectolax.parser import HTMLParser

from ..config import BLACKLIST_DOMAINS, MAX_CANDIDATES_PER_GENERATOR
from ..http import HttpClient
from ..models import Candidate, Company
from ..normalize import find_target_siren, registrable_domain

GENERATOR_NAME = "G5_aggregator"

# On ne suit qu'un nombre raisonnable de fiches par entreprise.
MAX_AGGREGATOR_PAGES = 3


async def generate(
    company: Company, raw_results: list[dict], http: HttpClient,
) -> list[Candidate]:
    """Explore les résultats de G4 dont le domaine est en blacklist.

    Pour chacune :
      1. Fetch la page.
      2. Cherche le SIREN cible sur la page ; abandon si absent.
      3. Extrait les hrefs externes (non-agrégateur, non-blacklist)
         issus de `<a>` dont le libellé ou l'attribut suggère un site.
    """
    out: list[Candidate] = []
    seen_dom: set[str] = set()
    seen_pages = 0
    for r in raw_results:
        if seen_pages >= MAX_AGGREGATOR_PAGES:
            break
        url = r.get("href", "")
        agg_dom = registrable_domain(url)
        if not agg_dom or agg_dom not in BLACKLIST_DOMAINS:
            continue
        try:
            resp = await http.get(url)
        except Exception:
            continue
        if not resp.ok or not resp.body:
            continue
        seen_pages += 1
        html = resp.text
        # Confirmation : le SIREN cible DOIT être sur la fiche.
        if not find_target_siren(html, company.siren):
            continue
        for dom, anchor in _extract_external_links(html, agg_dom):
            if dom in seen_dom:
                continue
            seen_dom.add(dom)
            out.append(Candidate(
                domain=dom, generator=GENERATOR_NAME,
                context=f"aggregateur={agg_dom} source={url} anchor={anchor!r}",
            ))
            if len(out) >= MAX_CANDIDATES_PER_GENERATOR:
                return out
    return out


_SITE_HINTS_RE = re.compile(
    r"site|web|internet|officiel|homepage", re.IGNORECASE
)


def _extract_external_links(html: str, agg_domain: str) -> list[tuple[str, str]]:
    """Retourne (domaine, ancre) pour les liens externes plausibles.

    Heuristique : href externe, non-blacklist, hors agrégateur, ET soit
    l'ancre contient un mot évoquant "site", soit c'est le seul lien
    externe du bloc parent (dans la vie réelle, une fiche d'agrégateur
    a une petite section "site officiel" clairement identifiable).
    Pour simplifier : on garde tous les liens externes non-blacklist
    dont l'ancre matche `_SITE_HINTS_RE`, puis en fallback les autres.
    """
    try:
        parser = HTMLParser(html)
    except Exception:
        return []
    strong: list[tuple[str, str]] = []
    weak: list[tuple[str, str]] = []
    seen_dom: set[str] = set()
    for a in parser.css("a"):
        href = (a.attributes.get("href") or "").strip()
        if not href or not href.startswith(("http://", "https://")):
            continue
        dom = registrable_domain(href)
        if not dom or dom == agg_domain or dom in BLACKLIST_DOMAINS:
            continue
        if dom in seen_dom:
            continue
        seen_dom.add(dom)
        anchor = (a.text(strip=True) or "").strip()[:80]
        title = (a.attributes.get("title") or "").strip()
        if _SITE_HINTS_RE.search(anchor) or _SITE_HINTS_RE.search(title):
            strong.append((dom, anchor))
        else:
            weak.append((dom, anchor))
    # On préfère les liens explicitement "site officiel", et on ne
    # tombe sur les faibles qu'en repli.
    return strong + weak[: max(0, MAX_CANDIDATES_PER_GENERATOR - len(strong))]
