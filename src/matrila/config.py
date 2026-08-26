"""Constantes du pipeline. Un seul endroit, jamais dupliqué."""
from __future__ import annotations

from pathlib import Path

# --- Chemins ---------------------------------------------------------------

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"
OUT_DIR = ROOT / "out"
CACHE_DIR = ROOT / "cache"
INPUT_CSV = DATA_DIR / "entreprises_exercice_matrila.csv"

# --- Réseau ----------------------------------------------------------------

# Contact explicite, pas d'UA usurpé.
USER_AGENT = (
    "MatrilaExercice/0.1 (+mailto:alexdieuveult@gmail.com) "
    "python-httpx"
)

HTTP_TIMEOUT_S = 5.0
HTTP_CONCURRENCY = 15
# Rate-limit par domaine, valeurs par défaut. Overridable via http.py.
DEFAULT_PER_DOMAIN_RPS = 2.0
# Backoff exponentiel + jitter.
BACKOFF_INITIAL_S = 1.0
BACKOFF_MAX_S = 30.0
BACKOFF_FACTOR = 2.0

# API Recherche d'Entreprises (DINUM). 7/s autorisés, on plafonne à 5.
RECHERCHE_API_URL = "https://recherche-entreprises.api.gouv.fr/search"
RECHERCHE_API_RPS = 5.0

# Moteurs de recherche pour G4/G6. DDG bannit vite : 0.2 rps = une
# requête toutes les 5s. Sur un run 500, ça allonge à ~25 min mais
# stabilise. Fallback Mojeek quand DDG rate-limit malgré tout.
DDG_RPS = 0.2
MOJEEK_RPS = 0.2

# --- Vérification ----------------------------------------------------------

# Seuil unique. En dessous → ABSTAINED.
CONFIDENCE_THRESHOLD = 0.75

# Barème. Ordre = preuve la plus forte en premier.
SCORE_SIREN_ON_DOMAIN = 0.95
SCORE_VAT_CONTAINS_SIREN = 0.90
SCORE_ADDRESS_AND_NAME = 0.80
SCORE_GROUP_SITE = 0.50  # dénomination + autre SIREN valide → site_de_groupe
SCORE_NAME_ONLY = 0.30

# --- Génération ------------------------------------------------------------

MAX_CANDIDATES_PER_GENERATOR = 10
TLDS_NAME = ("fr", "com", "net", "eu")   # G1
TLDS_DIRECTOR = ("fr", "com")            # G2

# Seed unique pour tout tirage aléatoire déterministe (`--limit N`,
# `benchmark --sample N`). Un run n'exhibe pas d'aléa non seedé.
SAMPLE_SEED = 42

# Formes juridiques et préfixes administratifs. Retirés en tête ou queue,
# jamais si le retrait vide le nom (piège SOC ETS TANCOGNE).
LEGAL_TOKENS: frozenset[str] = frozenset({
    "sas", "sasu", "sarl", "sa", "eurl", "snc", "sci", "scop", "scm", "sce",
    "ste", "societe", "soc",
    "ets", "etablissements", "etablissement",
    "groupe", "cie", "compagnie",
    "france",
})

# --- Liste noire -----------------------------------------------------------
# On lit ces domaines sans état d'âme, on ne les renvoie JAMAIS comme
# réponse. Match sur le domaine enregistrable (registrable_domain).
BLACKLIST_DOMAINS: frozenset[str] = frozenset({
    "societe.com", "pappers.fr", "verif.com", "verif.fr",
    "infogreffe.fr", "annuaire-entreprises.data.gouv.fr",
    "manageo.fr", "kompass.com", "pagesjaunes.fr",
    "usinenouvelle.com", "e-pro.fr", "bilansgratuits.fr",
    "score3.fr", "dirigeant.com", "entreprises.lefigaro.fr",
    "societe-monaco.com", "corporama.com", "b-reputation.com",
    # Réseaux sociaux et généralistes.
    "linkedin.com", "facebook.com", "x.com", "twitter.com",
    "instagram.com", "youtube.com", "tiktok.com",
    "indeed.fr", "hellowork.com", "glassdoor.fr", "leboncoin.fr",
    "wikipedia.org", "wikidata.org",
    "mappy.com", "google.com", "yelp.fr", "tripadvisor.fr",
    "openstreetmap.org",
})

# Sentinelles anti-liens "légal" dans le vérificateur.
LEGAL_LINK_HINTS: tuple[str, ...] = (
    "mention", "legal", "cgv", "cgu", "impressum",
    "informations-legales", "a-propos", "apropos",
)
