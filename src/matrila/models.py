"""Modèles du pipeline. Les trois états y sont dès la première ligne."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Status(str, Enum):
    """État final d'une entreprise. Exactement un des trois."""
    FOUND = "FOUND"
    ABSTAINED = "ABSTAINED"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class Establishment:
    """Adresse d'un établissement (siège ou secondaire)."""
    siret: str | None
    numero_voie: str | None
    type_voie: str | None
    libelle_voie: str | None
    code_postal: str | None
    ville: str | None
    is_siege: bool = False

    @property
    def full_address(self) -> str:
        parts = [self.numero_voie, self.type_voie, self.libelle_voie,
                 self.code_postal, self.ville]
        return " ".join(p for p in parts if p)


@dataclass(slots=True)
class Company:
    """Ligne d'entrée + enrichissement. Les champs enrichis sont optionnels
    et laissés à None quand l'API n'a rien retourné."""
    # Données du CSV.
    siren: str
    denomination_csv: str
    code_naf: str | None
    ville_csv: str | None
    code_postal_csv: str | None
    tranche_effectif: str | None
    dirigeant_csv: str | None

    # Enrichissement (API Recherche d'Entreprises).
    denomination_full: str | None = None      # nom non tronqué
    sigle: str | None = None
    # Alias extraits des parenthèses de nom_complet et des noms
    # commerciaux composés (souvent le sigle réel non exposé au champ
    # sigle, ou une marque alternative).
    aliases: tuple[str, ...] = ()
    noms_commerciaux: tuple[str, ...] = ()
    dirigeants: tuple[str, ...] = ()          # "PRENOM NOM"
    forme_juridique: str | None = None
    date_creation: str | None = None
    etablissements: tuple[Establishment, ...] = ()
    enrichment_status: str = "pending"        # ok | not_found | error

    @property
    def denomination(self) -> str:
        """Nom à utiliser prioritairement : non-tronqué si dispo."""
        return self.denomination_full or self.denomination_csv


@dataclass(frozen=True, slots=True)
class Candidate:
    """Un domaine candidat + sa provenance. Aucune décision ici."""
    domain: str                # "exemple.fr"
    generator: str             # "G1_name" | "G2_director" | ...
    context: str = ""          # justification lisible ("variant=maisonportelada")
    flags: tuple[str, ...] = ()  # looks_parked, lang_not_fr, redirects_offsite


@dataclass(frozen=True, slots=True)
class Evidence:
    """Une preuve trouvée à la vérification."""
    kind: str        # siren_exact, siret_exact, vat_contains_siren,
                     # address_and_name, site_de_groupe, name_only,
                     # parked_domain
    location: str    # "/", "/mentions-legales", ...
    detail: str = "" # extrait utile ("SIREN 432 464 022")


# Force des preuves, ordonnées de la plus forte à la plus faible.
EVIDENCE_STRENGTH: dict[str, int] = {
    "siren_exact": 5,
    "siret_exact": 5,
    "vat_contains_siren": 4,
    "address_and_name": 3,
    "site_de_groupe": 2,
    "name_only": 1,
    "parked_domain": 0,  # disqualifiante, jamais gagnante
}


def strongest_evidence_kind(evidences: "tuple[Evidence, ...]") -> str | None:
    if not evidences:
        return None
    return max(evidences, key=lambda e: EVIDENCE_STRENGTH.get(e.kind, 0)).kind


@dataclass(slots=True)
class VerificationResult:
    """Résultat de la vérification d'un candidat unique."""
    candidate: Candidate
    confidence: float                       # 0.0 si aucune preuve
    evidences: tuple[Evidence, ...] = ()
    flags: tuple[str, ...] = ()             # cumul candidat + inférés
    fetch_ok: bool = True                   # False → l'un des GET a explosé
    error: str | None = None


@dataclass(slots=True)
class PipelineResult:
    """Ligne finale, sortie du pipeline pour une entreprise."""
    company: Company
    status: Status
    domain: str | None = None
    confidence: float = 0.0
    evidences: tuple[Evidence, ...] = ()
    flags: tuple[str, ...] = ()
    generator: str | None = None
    error: str | None = None                # renseigné si FAILED
    # Concurrents écartés au départage (debug / visio).
    runners_up: tuple[VerificationResult, ...] = ()
