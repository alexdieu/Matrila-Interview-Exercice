"""Fonctions pures. Sans I/O. Testables unitairement.

Toute logique métier qui ne dépend pas du réseau vit ici.
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

import tldextract

from .config import LEGAL_TOKENS

# Snapshot embarqué. Aucune requête à la Public Suffix List au runtime.
_TLD = tldextract.TLDExtract(suffix_list_urls=(), fallback_to_snapshot=True)


# --- Texte -----------------------------------------------------------------


def strip_accents(s: str) -> str:
    nfkd = unicodedata.normalize("NFKD", s)
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def _base_normalize(s: str) -> str:
    """Minuscules, sans accents, points supprimés (G.S.B.S. → gsbs),
    autre ponctuation remplacée par espace, espaces réduits."""
    s = strip_accents(s).lower()
    s = s.replace(".", "")           # dots retirés, pas remplacés
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def strip_legal_forms(name: str) -> str:
    """Retire les formes juridiques en tête ou queue.

    Garde-fou : si le retrait vide le nom (ex: "SAS SARL"), on rend le
    nom d'origine normalisé plutôt qu'une chaîne vide. C'est le piège
    "SOC ETS TANCOGNE" — retrait de "soc" puis "ets" laisse "tancogne",
    et c'est exactement ce qu'on veut.
    """
    norm = _base_normalize(name or "")
    if not norm:
        return ""
    tokens = norm.split()
    original = list(tokens)
    while tokens and tokens[0] in LEGAL_TOKENS:
        tokens = tokens[1:]
    while tokens and tokens[-1] in LEGAL_TOKENS:
        tokens = tokens[:-1]
    if not tokens:
        return " ".join(original)
    return " ".join(tokens)


def variants_from_name(name: str) -> list[str]:
    """Racines de domaine à essayer (sans TLD)."""
    stripped = strip_legal_forms(name)
    if not stripped:
        return []
    tokens = stripped.split()
    out: list[str] = []
    seen: set[str] = set()

    def add(v: str) -> None:
        if v and 3 <= len(v) <= 30 and v not in seen:
            out.append(v)
            seen.add(v)

    add("".join(tokens))
    add("-".join(tokens))
    if len(tokens) >= 3:
        add("".join(t[0] for t in tokens))
    if tokens and len(tokens[0]) >= 4:
        add(tokens[0])
    return out


# --- Dirigeant -------------------------------------------------------------

_DIRECTOR_RE = re.compile(
    r"^\s*(?P<usage>[^()]+?)\s*(?:\((?P<birth>[^)]+)\))?\s*$"
)


def split_director(field: str | None) -> tuple[str, str | None]:
    """"PRENOM NOM (NOM DE NAISSANCE)" → ("nom", "naissance").

    Retourne ("", None) si le champ est vide ou incompréhensible.
    """
    if not field:
        return ("", None)
    m = _DIRECTOR_RE.match(field)
    if not m:
        return ("", None)
    usage_tokens = _base_normalize(m.group("usage")).split()
    usage = usage_tokens[-1] if usage_tokens else ""
    birth: str | None = None
    if m.group("birth"):
        birth_tokens = _base_normalize(m.group("birth")).split()
        if birth_tokens:
            birth = birth_tokens[-1]
    return (usage, birth)


def director_variants(usage: str, birth: str | None) -> list[str]:
    """Racines de domaine à partir d'un patronyme (>=4 chars requis).

    Ordre stable : nom d'usage d'abord, puis nom de naissance. Les
    doublons sont éliminés en préservant le premier ordre d'apparition.
    """
    out: list[str] = []
    seen: set[str] = set()
    for name in (usage, birth):
        if not name or len(name) < 4:
            continue
        for prefix in ("", "maison", "ets", "groupe"):
            v = f"{prefix}{name}"
            if v not in seen:
                out.append(v)
                seen.add(v)
    return out


# --- Domaine ---------------------------------------------------------------


@lru_cache(maxsize=4096)
def registrable_domain(host_or_url: str) -> str:
    """"www.foo.co.uk/x" → "foo.co.uk". "" si non parsable."""
    if not host_or_url:
        return ""
    ext = _TLD(host_or_url.strip().lower())
    return ext.top_domain_under_public_suffix or ""


# --- SIREN / SIRET / TVA ---------------------------------------------------
#
# Reconnaissance par groupements plutôt que par collapse global. Le
# collapse écrasait la règle de borne : deux nombres adjacents
# ("12 432 464 022") fusionnaient et masquaient le SIREN. Ici on ne
# recolle que si le texte porte un motif reconnu : 3+3+3, 3+3+3+5,
# FR+2+9, ou compact 9 ou 14 chiffres.

# Séparateur inter-chiffres autorisé : espace ASCII, tab, NBSP ( ), point.
_SEP = "[.\\s ]"

_SIREN_SPACED = re.compile(
    r"(?<!\d)(\d{3})" + _SEP + r"(\d{3})" + _SEP + r"(\d{3})(?!\d)"
)
_SIRET_SPACED = re.compile(
    r"(?<!\d)(\d{3})" + _SEP + r"(\d{3})" + _SEP + r"(\d{3})"
    + _SEP + r"?(\d{5})(?!\d)"
)
_SIREN_COMPACT = re.compile(r"(?<!\d)(\d{9})(?!\d)")
_SIRET_COMPACT = re.compile(r"(?<!\d)(\d{9})(\d{5})(?!\d)")
_VAT = re.compile(r"FR\s?(\d{2})\s?(\d{9})(?!\d)", re.IGNORECASE)


def luhn_ok(digits: str) -> bool:
    """Standard Luhn. Usage strictement limité au filtrage des séquences
    de 9 chiffres extraites d'une page web (détection du cas
    `site_de_groupe`). NE PAS utiliser sur le SIREN du CSV, qui fait
    autorité — certains SIREN historiques (La Poste, etc.) échouent."""
    if not digits.isdigit():
        return False
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def find_target_siren(text: str, target: str) -> list[dict]:
    """Cherche un SIREN cible dans un texte, par reconnaissance de motifs.

    Retourne une liste de {form, match} avec form ∈ {siren, siret, vat}.
    Ordre de priorité : SIRET (plus spécifique) → VAT → SIREN. Les
    matches contenus dans un match plus large déjà relevé sont ignorés
    (évite de compter deux fois le même SIREN sous une forme différente).
    """
    if not target or not target.isdigit() or len(target) != 9:
        return []
    out: list[dict] = []
    covered: list[tuple[int, int]] = []

    def _not_covered(s: int, e: int) -> bool:
        return not any(cs <= s and e <= ce for cs, ce in covered)

    def _emit(form: str, m: re.Match[str]) -> None:
        out.append({"form": form, "match": m.group(0)})
        covered.append((m.start(), m.end()))

    for m in _SIRET_SPACED.finditer(text):
        if m.group(1) + m.group(2) + m.group(3) == target:
            _emit("siret", m)
    for m in _SIRET_COMPACT.finditer(text):
        if m.group(1) == target and _not_covered(m.start(), m.end()):
            _emit("siret", m)
    for m in _VAT.finditer(text):
        if m.group(2) == target and _not_covered(m.start(), m.end()):
            _emit("vat", m)
    for m in _SIREN_SPACED.finditer(text):
        if m.group(1) + m.group(2) + m.group(3) == target \
                and _not_covered(m.start(), m.end()):
            _emit("siren", m)
    for m in _SIREN_COMPACT.finditer(text):
        if m.group(1) == target and _not_covered(m.start(), m.end()):
            _emit("siren", m)
    return out


def extract_other_sirens(text: str, exclude: str) -> list[str]:
    """SIRENs présents dans le texte sous un motif reconnu, passant
    Luhn, différents de `exclude`. Sert au vérificateur à repérer un
    SIREN tiers valide pour le cas `site_de_groupe`.
    """
    out: list[str] = []
    seen: set[str] = set()
    covered: list[tuple[int, int]] = []

    def _add(s: str, start: int, end: int) -> None:
        if s == exclude or s in seen or not luhn_ok(s):
            return
        if any(cs <= start and end <= ce for cs, ce in covered):
            return
        out.append(s)
        seen.add(s)
        covered.append((start, end))

    for m in _SIRET_SPACED.finditer(text):
        _add(m.group(1) + m.group(2) + m.group(3), m.start(), m.end())
    for m in _SIRET_COMPACT.finditer(text):
        _add(m.group(1), m.start(), m.end())
    for m in _VAT.finditer(text):
        _add(m.group(2), m.start(), m.end())
    for m in _SIREN_SPACED.finditer(text):
        _add(m.group(1) + m.group(2) + m.group(3), m.start(), m.end())
    for m in _SIREN_COMPACT.finditer(text):
        _add(m.group(1), m.start(), m.end())
    return out
