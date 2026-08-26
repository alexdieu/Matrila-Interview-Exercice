"""Le vérificateur. Cœur de l'exercice.

Un seul, appliqué identiquement à tous les candidats. Aucune décision
ne se prend ailleurs. Retourne toujours les preuves qui ont mené au
score : l'énoncé demande cette troisième sortie autant que le domaine
et la confiance.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin, urlsplit

from selectolax.parser import HTMLParser

from .config import (
    BLACKLIST_DOMAINS,
    CONFIDENCE_THRESHOLD,
    LEGAL_LINK_HINTS,
    SCORE_ADDRESS_AND_NAME,
    SCORE_GROUP_SITE,
    SCORE_NAME_ONLY,
    SCORE_SIREN_ON_DOMAIN,
    SCORE_VAT_CONTAINS_SIREN,
)
from .http import HttpClient
from .models import (
    Candidate,
    Company,
    Establishment,
    Evidence,
    PipelineResult,
    Status,
    VerificationResult,
)
from .normalize import (
    extract_other_sirens,
    find_target_siren,
    registrable_domain,
    strip_accents,
)

DETAIL_MAX_LEN = 160
MAX_LEGAL_PAGES = 2

# Malus des flags. Petits par construction : ils expliquent, ils ne
# décident pas. Un SIREN exact reste au-dessus du seuil même avec
# `lang_not_fr`. Le flag `looks_parked` est traité à part : disqualif.
_FLAG_MALUS = {
    "redirects_offsite": 0.10,
    "lang_not_fr": 0.10,
}


# --- Entrée publique -------------------------------------------------------


async def verify_candidate(
    company: Company, candidate: Candidate, http: HttpClient,
) -> VerificationResult:
    """Vérifie un candidat unique. Ne lève jamais."""
    # Blacklist en amont de tout téléchargement.
    if registrable_domain(candidate.domain) in BLACKLIST_DOMAINS:
        return VerificationResult(
            candidate=candidate, confidence=0.0,
            flags=("blacklisted",), fetch_ok=True,
        )
    # Pré-filtre DNS. La grande majorité des candidats G1/G2 ne
    # résolvent pas — inutile d'engager 5s de timeout HTTP × 2 (https
    # puis http) pour chacun. `resolve_dns` est cache-disque, donc un
    # re-run est instantané sur les domaines déjà testés.
    if not await http.resolve_dns(candidate.domain):
        return VerificationResult(
            candidate=candidate, confidence=0.0,
            fetch_ok=False, error="dns_no_resolve",
        )
    try:
        homepage = await _fetch_homepage(http, candidate.domain)
    except Exception as e:  # noqa: BLE001
        return VerificationResult(
            candidate=candidate, confidence=0.0,
            fetch_ok=False, error=f"fetch_error:{type(e).__name__}:{e}",
        )
    if homepage is None:
        return VerificationResult(
            candidate=candidate, confidence=0.0,
            fetch_ok=False, error="fetch_failed",
        )

    flags: list[str] = []
    if _redirects_offsite(candidate.domain, homepage["final_url"]):
        flags.append("redirects_offsite")
    if _lang_not_fr(homepage["html"], homepage["text"]):
        flags.append("lang_not_fr")

    # Rejet explicite si domaine parké : un site parked ne peut PAS
    # être le site officiel. Preuve dédiée pour l'audit, candidat
    # journalisé dans runners_up.
    parked_sig = _looks_parked_signature(homepage["text"])
    if parked_sig is not None:
        return VerificationResult(
            candidate=candidate,
            confidence=0.0,
            evidences=(Evidence(
                kind="parked_domain",
                location="/",
                detail=_truncate(parked_sig),
            ),),
            flags=tuple(flags) + ("looks_parked",),
            fetch_ok=True,
        )

    pages: list[dict[str, str]] = [{"path": "/", "text": homepage["text"]}]
    for full_url, path in _find_legal_links(homepage["html"],
                                            candidate.domain)[:MAX_LEGAL_PAGES]:
        try:
            leg = await _fetch_url(http, full_url)
        except Exception:
            leg = None
        if leg and leg.get("text"):
            pages.append({"path": path, "text": leg["text"]})

    return _score(company, candidate, pages, tuple(flags))


async def verify_all(
    company: Company,
    candidates: list[Candidate],
    http: HttpClient,
    *,
    threshold: float | None = None,
) -> PipelineResult:
    """Vérifie tous les candidats, journalise tous les résultats.

    - `runners_up` porte l'intégralité des VerificationResult évalués
      (y compris le gagnant en cas de FOUND), triés par confiance
      décroissante pour analyse de la zone grise.
    - Départage : (score desc, générateur alpha, domaine alpha).
      Le nom de générateur préfixé par G1_/G2_/... induit l'ordre de
      coût croissant.
    """
    import asyncio as _asyncio
    th = threshold if threshold is not None else CONFIDENCE_THRESHOLD
    # Ordre stable des candidats.
    ordered = sorted(candidates, key=lambda c: (c.generator, c.domain))
    # Parallèle : la concurrence globale est déjà bornée par le
    # sémaphore HTTP (15) et le rate-limiter par netloc.
    results: list[VerificationResult] = list(await _asyncio.gather(
        *(verify_candidate(company, cand, http) for cand in ordered)
    ))

    passing = [
        r for r in results
        if r.confidence >= th and r.fetch_ok
           and "blacklisted" not in r.flags
    ]
    # Départage : score desc, coût générateur, LONGUEUR du domaine
    # (préfère la racine courte), puis alpha. Voir pipeline._pick_winner
    # pour la justification (stabilité entre caches de contenu différent).
    all_ranked = tuple(sorted(results, key=lambda r: (
        -r.confidence, r.candidate.generator,
        len(r.candidate.domain), r.candidate.domain,
    )))
    if passing:
        passing.sort(key=lambda r: (
            -r.confidence, r.candidate.generator,
            len(r.candidate.domain), r.candidate.domain,
        ))
        winner = passing[0]
        return PipelineResult(
            company=company,
            status=Status.FOUND,
            domain=winner.candidate.domain,
            confidence=winner.confidence,
            evidences=winner.evidences,
            flags=winner.flags,
            generator=winner.candidate.generator,
            runners_up=all_ranked,
        )
    return PipelineResult(
        company=company,
        status=Status.ABSTAINED,
        runners_up=all_ranked,
    )


# --- Fetch -----------------------------------------------------------------


async def _fetch_homepage(http: HttpClient, domain: str) -> dict[str, Any] | None:
    """Essaie https puis http en repli. Retourne {text, html, final_url}.

    Un 2xx avec corps vide compte comme succès : le vérificateur en tire
    la détection parked. On ne rebascule sur http que si https a échoué
    au niveau réseau/HTTP (page None).
    """
    for scheme in ("https", "http"):
        page = await _fetch_url(http, f"{scheme}://{domain}/")
        if page is not None:
            return page
    return None


async def _fetch_url(http: HttpClient, url: str) -> dict[str, Any] | None:
    resp = await http.get(url)
    if not resp.ok or not resp.body:
        return None
    html = resp.text
    try:
        parser = HTMLParser(html)
        text = parser.body.text(separator=" ", strip=True) if parser.body else html
    except Exception:
        # Repli : dépouille HTML basique.
        text = re.sub(r"<[^>]+>", " ", html)
    text = re.sub(r"\s+", " ", text).strip()
    return {"text": text, "html": html, "final_url": resp.url or url}


def _find_legal_links(html: str, candidate_domain: str) -> list[tuple[str, str]]:
    """Extrait les <a> pointant vers des pages type mentions légales.

    Aucun chemin en dur : on inspecte le href et le texte des liens
    contre `LEGAL_LINK_HINTS`. Filtre les liens off-site.
    """
    try:
        parser = HTMLParser(html)
    except Exception:
        return []
    hint_re = re.compile("|".join(LEGAL_LINK_HINTS), re.IGNORECASE)
    base = f"https://{candidate_domain}/"
    cand_reg = registrable_domain(candidate_domain)
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    for a in parser.css("a"):
        href = (a.attributes.get("href") or "").strip()
        text = (a.text(strip=True) or "").strip()
        if not href:
            continue
        if not (hint_re.search(href) or hint_re.search(text)):
            continue
        full = urljoin(base, href)
        if cand_reg and registrable_domain(full) != cand_reg:
            continue
        if full in seen:
            continue
        seen.add(full)
        path = urlsplit(full).path or "/"
        out.append((full, path))
    return out


# --- Scoring ---------------------------------------------------------------


def _score(
    company: Company,
    candidate: Candidate,
    pages: list[dict[str, str]],
    flags: tuple[str, ...],
) -> VerificationResult:
    evidences: list[Evidence] = []
    # Dédup par (kind, location). Une preuve trouvée trois fois sur la
    # même page reste UNE preuve. C'est la sortie exigée par l'énoncé
    # (troisième colonne des résultats), donc elle doit être lisible.
    seen_ev: set[tuple[str, str]] = set()

    def add(kind: str, location: str, detail: str) -> None:
        key = (kind, location)
        if key in seen_ev:
            return
        seen_ev.add(key)
        evidences.append(Evidence(kind=kind, location=location, detail=detail))

    best = 0.0

    # 1) SIREN / SIRET / TVA
    for page in pages:
        matches = find_target_siren(page["text"], company.siren)
        for mt in matches:
            form = mt["form"]
            if form in ("siren", "siret"):
                score, kind = SCORE_SIREN_ON_DOMAIN, (
                    "siren_exact" if form == "siren" else "siret_exact"
                )
            else:
                score, kind = SCORE_VAT_CONTAINS_SIREN, "vat_contains_siren"
            add(kind, page["path"], _truncate(mt["match"]))
            if score > best:
                best = score

    # 2) Adresse + dénomination
    if best < SCORE_ADDRESS_AND_NAME:
        for page in pages:
            hit = _find_address_hit(company, page["text"])
            if hit is None:
                continue
            add("address_and_name", page["path"], _truncate(hit))
            if SCORE_ADDRESS_AND_NAME > best:
                best = SCORE_ADDRESS_AND_NAME
            break

    # 3) site_de_groupe : dénomination + (autre SIREN valide OU aucune
    #    adresse d'établissement de la cible sur la page).
    #    La 2e condition rattrape les sites de groupe/maison mère qui
    #    n'affichent aucun SIREN (fréquent hors des mentions légales
    #    françaises) mais qui mentionnent le nom de la filiale sans son
    #    adresse spécifique. Cas type : atlas-copco.fr pour ATLAS COPCO
    #    FRANCE, sans l'adresse française adjacente.
    if best < SCORE_GROUP_SITE:
        for page in pages:
            name_hit = _name_on_page(company, page["text"])
            if not name_hit:
                continue
            others = extract_other_sirens(page["text"], exclude=company.siren)
            target_addr = _target_address_on_page(company, page["text"])
            if others:
                reason = f"other_siren={others[0]}"
            elif target_addr is False:
                # Etablissements de la cible connus, aucun sur la page.
                reason = "no_target_address_of_known_etablissements"
            else:
                # target_addr True → adresse trouvée (déjà traité en
                # address_and_name). target_addr None → aucun etab connu,
                # on ne peut rien conclure.
                continue
            add("site_de_groupe", page["path"],
                f"{reason} denomination={name_hit!r}")
            if SCORE_GROUP_SITE > best:
                best = SCORE_GROUP_SITE
            break

    # 4) Dénomination seule
    if best < SCORE_NAME_ONLY:
        for page in pages:
            name_hit = _name_on_page(company, page["text"])
            if name_hit:
                add("name_only", page["path"],
                    f"denomination={name_hit!r}")
                if SCORE_NAME_ONLY > best:
                    best = SCORE_NAME_ONLY
                break

    # Malus des flags — expliquent mais ne rejettent pas.
    malus = sum(_FLAG_MALUS.get(f, 0.0) for f in flags)
    final = max(0.0, best - malus)

    return VerificationResult(
        candidate=candidate,
        confidence=round(final, 4),
        evidences=tuple(evidences),
        flags=flags,
        fetch_ok=True,
    )


def _truncate(s: str, n: int = DETAIL_MAX_LEN) -> str:
    s = s.strip()
    return s if len(s) <= n else s[: n - 1] + "…"


# --- Détections ------------------------------------------------------------


def _redirects_offsite(candidate_domain: str, final_url: str) -> bool:
    fr = registrable_domain(final_url)
    cr = registrable_domain(candidate_domain)
    return bool(fr and cr and fr != cr)


_PARKING_SIGNS = (
    "this domain is for sale", "buy this domain", "domain parking",
    "parked domain", "ce domaine est à vendre",
    "ce nom de domaine est à vendre", "godaddy.com", "sedo.com",
    "domain for sale", "acheter ce domaine",
)


def _looks_parked_signature(text: str) -> str | None:
    """Retourne l'extrait qui justifie la détection parked, ou None.

    Signal principal : phrase de vente/parking dans le texte.
    Signal secondaire : page quasi vide (< 60 chars de texte utile),
    typique d'une expiration récente renvoyant un splash de registrar.
    Sans ces signes, on ne déclare PAS parked : la disqualification
    est plus coûteuse qu'un simple malus.
    """
    lower = text.lower()
    for sig in _PARKING_SIGNS:
        if sig in lower:
            return f"parking_sign={sig!r}"
    if len(text.strip()) < 60:
        return f"empty_page (len={len(text.strip())})"
    return None


_HTML_LANG_RE = re.compile(
    r'<html[^>]*\blang\s*=\s*["\']?([a-zA-Z]{2})', re.IGNORECASE
)
_FR_STOPWORDS = frozenset({
    "le", "la", "les", "de", "des", "du", "et", "un", "une", "en",
    "à", "au", "aux", "pour", "notre", "nos", "vous", "sur", "avec",
    "dans", "sont", "est", "cette", "nous", "par", "ou", "que", "qui",
    "ce", "se", "son", "sa", "ses", "leur",
})


def _lang_not_fr(html: str, text: str) -> bool:
    """True si la page n'est probablement pas en français."""
    m = _HTML_LANG_RE.search(html)
    if m:
        return m.group(1).lower() != "fr"
    # Repli : densité de stopwords français.
    words = re.findall(r"[a-zà-öø-ÿ]+", text.lower())
    if len(words) < 50:
        # Trop court pour juger — on ne lève pas le flag.
        return False
    hits = sum(1 for w in words if w in _FR_STOPWORDS)
    return hits / len(words) < 0.03


# --- Correspondance dénomination / adresse --------------------------------


def _name_on_page(company: Company, text: str) -> str | None:
    """Retourne la variante de nom trouvée sur la page, ou None.

    Priorité : denomination_full, denomination_csv, sigle, aliases.
    Comparaison sans accents, insensible à la casse. Longueur minimale
    de 4 caractères pour éviter les faux positifs sur les acronymes courts.
    """
    text_norm = strip_accents(text).lower()
    seen: set[str] = set()
    candidates_names: list[str] = []
    for n in (company.denomination_full, company.denomination_csv, company.sigle):
        if n and n.strip():
            candidates_names.append(n)
    candidates_names.extend(company.aliases)
    for name in candidates_names:
        norm = strip_accents(name).lower().strip()
        if len(norm) < 4 or norm in seen:
            continue
        seen.add(norm)
        if norm in text_norm:
            return name
    return None


_ADDRESS_ADJACENCY = 100  # chars entre voie et CP pour compter comme adresse


def _address_present(text_norm: str, voie: str, cp: str) -> bool:
    """True si `voie` et `cp` apparaissent tous les deux dans une fenêtre
    d'environ 100 caractères l'un de l'autre.

    Sans cette contrainte d'adjacence, un site de groupe qui liste
    plusieurs implantations peut faussement matcher : la voie d'un
    site et le code postal d'un autre suffisent, alors qu'elles ne
    forment PAS l'adresse cible. Cas type : atlas-copco.fr, où
    'Louis Blériot' et '95740' peuvent apparaître séparément.
    """
    if not voie or not cp:
        return False
    pos = 0
    voie_len = len(voie)
    n = len(text_norm)
    while True:
        i = text_norm.find(voie, pos)
        if i < 0:
            return False
        j = i + voie_len
        w0 = max(0, i - _ADDRESS_ADJACENCY)
        w1 = min(n, j + _ADDRESS_ADJACENCY)
        if text_norm.find(cp, w0, w1) != -1:
            return True
        pos = i + 1


def _find_address_hit(company: Company, text: str) -> str | None:
    """Cherche (voie ∧ code_postal adjacents) pour au moins un étab.

    L'énoncé demande "adresse d'un établissement (numéro + voie + code
    postal) ET dénomination". On exige que la dénomination soit aussi
    sur la même page. Voie et CP doivent être adjacents (fenêtre 100
    chars) pour éviter les faux positifs des sites groupe.
    """
    if _name_on_page(company, text) is None:
        return None
    text_norm = strip_accents(text).lower()
    for etab in company.etablissements:
        if not _etab_has_min_fields(etab):
            continue
        voie = strip_accents(etab.libelle_voie or "").lower().strip()
        cp = (etab.code_postal or "").strip()
        if _address_present(text_norm, voie, cp):
            numero = etab.numero_voie or ""
            marker = f"{numero} {etab.libelle_voie}".strip()
            return f"{marker}, {cp} {etab.ville or ''}".strip()
    return None


def _etab_has_min_fields(e: Establishment) -> bool:
    return bool(e.libelle_voie and e.code_postal)


def _target_address_on_page(company: Company, text: str) -> bool | None:
    """True si au moins un établissement connu a sa (voie+CP) adjacents
    sur la page. False si des établissements sont connus mais aucun
    n'apparaît (au sens strict adjacent). None si l'entreprise n'a
    aucun établissement exposé par l'API — dans ce cas on ne peut
    rien conclure et on ne déclenche pas site_de_groupe sur cette base.
    """
    usable = [e for e in company.etablissements if _etab_has_min_fields(e)]
    if not usable:
        return None
    text_norm = strip_accents(text).lower()
    for etab in usable:
        voie = strip_accents(etab.libelle_voie or "").lower().strip()
        cp = (etab.code_postal or "").strip()
        if _address_present(text_norm, voie, cp):
            return True
    return False
