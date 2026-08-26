"""Étape 0 — enrichissement via l'API Recherche d'Entreprises (DINUM).

Gratuite, sans clé. Plafonnée localement à 5 appels/s (l'API tolère 7).
Chaque ligne du CSV ressort avec les champs enrichis et un
`enrichment_status` ∈ {ok, not_found, error:*}. Aucune erreur ne fait
planter le run — les échecs sont matérialisés dans le JSONL.
"""
from __future__ import annotations

import csv
import json
import random
import re
from pathlib import Path
from typing import Any

from .config import (
    INPUT_CSV,
    OUT_DIR,
    RECHERCHE_API_RPS,
    RECHERCHE_API_URL,
    SAMPLE_SEED,
)
from .http import HttpClient
from .models import Company, Establishment

ENRICHED_JSONL = OUT_DIR / "00_enriched.jsonl"


# --- Lecture / sélection ---------------------------------------------------


def read_companies(path: Path = INPUT_CSV) -> list[Company]:
    """Lit le CSV d'entrée. Encodage utf-8-sig (BOM), séparateur `;`."""
    out: list[Company] = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, delimiter=";")
        for row in reader:
            out.append(Company(
                siren=(row.get("siren") or "").strip(),
                denomination_csv=(row.get("denomination") or "").strip(),
                code_naf=_none_if_empty(row.get("code_naf")),
                ville_csv=_none_if_empty(row.get("ville")),
                code_postal_csv=_none_if_empty(row.get("code_postal")),
                tranche_effectif=_none_if_empty(row.get("tranche_effectif")),
                dirigeant_csv=_none_if_empty(row.get("dirigeant")),
            ))
    return out


def _none_if_empty(v: str | None) -> str | None:
    if v is None:
        return None
    v = v.strip()
    return v or None


def sample_deterministic(
    items: list[Company], n: int | None, seed: int = SAMPLE_SEED,
) -> list[Company]:
    """Tire N éléments au hasard, mêmes N chaque fois (seed fixé).

    Motivation : les 20 premières lignes du CSV sont massivement des
    filiales de grands groupes, non représentatives. Un échantillon
    aléatoire seedé donne une vue plus honnête du jeu de données.
    L'ordre du CSV est conservé dans la sortie pour la lecture humaine.
    """
    if n is None or n >= len(items):
        return list(items)
    rng = random.Random(seed)
    idx = sorted(rng.sample(range(len(items)), n))
    return [items[i] for i in idx]


# --- Appel API -------------------------------------------------------------


async def enrich_one(company: Company, http: HttpClient) -> Company:
    """Enrichit une entreprise. Ne lève jamais : renseigne
    `enrichment_status` avec la cause de l'échec."""
    url = (
        f"{RECHERCHE_API_URL}"
        f"?q={company.siren}&limite_matching_etablissements=100"
    )
    try:
        resp = await http.get(url, check_robots=False)
    except Exception as e:  # noqa: BLE001 — on capture pour marquer, jamais planter
        company.enrichment_status = f"error:{type(e).__name__}"
        return company
    if not resp.ok:
        company.enrichment_status = f"error:http_{resp.status}"
        return company
    try:
        data = resp.json()
    except Exception:
        company.enrichment_status = "error:bad_json"
        return company
    results = data.get("results") or []
    match = next((r for r in results if r.get("siren") == company.siren), None)
    if match is None:
        company.enrichment_status = "not_found"
        return company
    _apply_match(company, match)
    company.enrichment_status = "ok"
    return company


def _apply_match(company: Company, m: dict[str, Any]) -> None:
    # nom_raison_sociale prioritaire : plus propre pour G1. nom_complet
    # peut agréger sigle et enseignes entre parenthèses ("FOO () (BAR)")
    # ce qui pollue les variantes.
    nom_complet = m.get("nom_complet") or ""
    company.denomination_full = (
        m.get("nom_raison_sociale") or nom_complet or None
    )
    company.sigle = m.get("sigle")
    company.forme_juridique = m.get("nature_juridique")
    company.date_creation = m.get("date_creation")

    # Dirigeants (dédup ordre stable). G2 les fusionnera avec le CSV.
    dirs: list[str] = []
    for d in (m.get("dirigeants") or []):
        prenom = (d.get("prenoms") or "").strip()
        nom = (d.get("nom") or "").strip()
        full = f"{prenom} {nom}".strip()
        if full:
            dirs.append(full)
    company.dirigeants = tuple(dict.fromkeys(dirs))

    # Établissements : siège d'abord, puis matching_etablissements.
    # L'API expose au plus 100 (paramètre limite_matching_etablissements).
    # Au-delà, on ne va PAS chercher ailleurs — voir DECISIONS.md.
    etabs: list[Establishment] = []
    seen: set[str] = set()
    siege = m.get("siege")
    if siege:
        etabs.append(_make_etab(siege, is_siege=True))
        if siege.get("siret"):
            seen.add(siege["siret"])
    for e in (m.get("matching_etablissements") or []):
        siret = e.get("siret")
        if siret and siret in seen:
            continue
        etabs.append(_make_etab(e, is_siege=False))
        if siret:
            seen.add(siret)
    company.etablissements = tuple(etabs)

    # Noms commerciaux / enseignes.
    ncs: list[str] = []
    all_etabs = ([siege] if siege else []) + list(
        m.get("matching_etablissements") or []
    )
    for e in all_etabs:
        if not e:
            continue
        for k in ("nom_commercial", "enseigne_1", "enseigne_2", "enseigne_3"):
            v = e.get(k)
            if v:
                ncs.append(v.strip())
    company.noms_commerciaux = tuple(dict.fromkeys(x for x in ncs if x))

    # Aliases : parenthèses de nom_complet + split ' - ' des noms
    # commerciaux composés. C'est ici qu'on récupère le sigle réel
    # d'une PME industrielle quand l'API ne le pose pas en champ propre
    # ("SOC DISTRI POMPES ARROSAGES SODIPA (SODIPA)").
    company.aliases = tuple(_extract_aliases(nom_complet, company.noms_commerciaux))


_PAREN_RE = re.compile(r"\(([^)]+)\)")


def _extract_aliases(nom_complet: str,
                     noms_commerciaux: tuple[str, ...]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    def add(a: str) -> None:
        a = a.strip()
        if not a or a.upper() in seen:
            return
        out.append(a)
        seen.add(a.upper())
    if nom_complet:
        for m in _PAREN_RE.finditer(nom_complet):
            content = m.group(1).strip()
            if not content:
                continue
            for part in content.split(" - "):
                add(part)
    for nc in noms_commerciaux:
        if " - " in nc:
            for part in nc.split(" - "):
                add(part)
    return out


def _make_etab(e: dict[str, Any], is_siege: bool) -> Establishment:
    return Establishment(
        siret=e.get("siret"),
        numero_voie=e.get("numero_voie"),
        type_voie=e.get("type_voie"),
        libelle_voie=e.get("libelle_voie"),
        code_postal=e.get("code_postal"),
        ville=(e.get("libelle_commune") or e.get("commune")),
        is_siege=is_siege,
    )


async def enrich_all(companies: list[Company], http: HttpClient) -> list[Company]:
    """Séquentiel. Le rate-limit par domaine (5/s) est configuré en
    amont sur `HttpClient`. Paralléliser gagnerait peu (débit borné) et
    coûterait en lisibilité — 500 lignes à 5/s = 100 s au pire."""
    out: list[Company] = []
    for c in companies:
        out.append(await enrich_one(c, http))
    return out


# --- Persistance -----------------------------------------------------------


def write_enriched(
    companies: list[Company], path: Path = ENRICHED_JSONL,
) -> None:
    """JSONL trié par SIREN pour un fichier déterministe."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(companies, key=lambda c: c.siren)
    with open(path, "w", encoding="utf-8") as f:
        for c in ordered:
            f.write(json.dumps(_to_dict(c), ensure_ascii=False, sort_keys=True))
            f.write("\n")


def read_enriched(path: Path = ENRICHED_JSONL) -> list[Company]:
    out: list[Company] = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if s:
                out.append(_from_dict(json.loads(s)))
    return out


def _to_dict(c: Company) -> dict[str, Any]:
    return {
        "siren": c.siren,
        "denomination_csv": c.denomination_csv,
        "code_naf": c.code_naf,
        "ville_csv": c.ville_csv,
        "code_postal_csv": c.code_postal_csv,
        "tranche_effectif": c.tranche_effectif,
        "dirigeant_csv": c.dirigeant_csv,
        "denomination_full": c.denomination_full,
        "sigle": c.sigle,
        "aliases": list(c.aliases),
        "noms_commerciaux": list(c.noms_commerciaux),
        "dirigeants": list(c.dirigeants),
        "forme_juridique": c.forme_juridique,
        "date_creation": c.date_creation,
        "etablissements": [
            {
                "siret": e.siret,
                "numero_voie": e.numero_voie,
                "type_voie": e.type_voie,
                "libelle_voie": e.libelle_voie,
                "code_postal": e.code_postal,
                "ville": e.ville,
                "is_siege": e.is_siege,
            }
            for e in c.etablissements
        ],
        "enrichment_status": c.enrichment_status,
    }


def _from_dict(d: dict[str, Any]) -> Company:
    return Company(
        siren=d["siren"],
        denomination_csv=d["denomination_csv"],
        code_naf=d.get("code_naf"),
        ville_csv=d.get("ville_csv"),
        code_postal_csv=d.get("code_postal_csv"),
        tranche_effectif=d.get("tranche_effectif"),
        dirigeant_csv=d.get("dirigeant_csv"),
        denomination_full=d.get("denomination_full"),
        sigle=d.get("sigle"),
        aliases=tuple(d.get("aliases") or []),
        noms_commerciaux=tuple(d.get("noms_commerciaux") or []),
        dirigeants=tuple(d.get("dirigeants") or []),
        forme_juridique=d.get("forme_juridique"),
        date_creation=d.get("date_creation"),
        etablissements=tuple(
            Establishment(
                siret=e.get("siret"),
                numero_voie=e.get("numero_voie"),
                type_voie=e.get("type_voie"),
                libelle_voie=e.get("libelle_voie"),
                code_postal=e.get("code_postal"),
                ville=e.get("ville"),
                is_siege=bool(e.get("is_siege", False)),
            )
            for e in d.get("etablissements", [])
        ),
        enrichment_status=d.get("enrichment_status", "pending"),
    )


# Utilisé par la CLI (import évite un import cyclique).
__all__ = [
    "ENRICHED_JSONL",
    "enrich_all",
    "enrich_one",
    "read_companies",
    "read_enriched",
    "sample_deterministic",
    "write_enriched",
]
