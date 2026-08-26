"""Tests du vérificateur. Aucun réseau (mock http)."""
from __future__ import annotations

from dataclasses import dataclass

from matrila.http import Response
from matrila.models import Candidate, Company, Establishment, Status
from matrila.verify import verify_all, verify_candidate

# Contenu de repli pour éviter que les pages de test tombent sous le seuil
# "looks_parked" (< 200 chars) ou "lang_not_fr" (fallback stopwords).
LOREM_FR = (
    "Nous sommes une entreprise française et notre équipe est composée "
    "de professionnels expérimentés depuis notre création. Nous "
    "accompagnons nos clients dans leurs projets et vous trouverez sur "
    "ce site toutes les informations utiles à propos de nos services. "
) * 3
HTML_TPL = (
    '<!DOCTYPE html><html lang="fr"><head></head>'
    f'<body><p>{LOREM_FR}</p>{{body}}</body></html>'
)


def _company(**kw: object) -> Company:
    base: dict[str, object] = {
        "siren": "432464022",
        "denomination_csv": "PANIF 4",
        "code_naf": "10.71B",
        "ville_csv": "SATOLAS ET BONCE",
        "code_postal_csv": "38290",
        "tranche_effectif": "22",
        "dirigeant_csv": None,
    }
    base.update(kw)
    return Company(**base)  # type: ignore[arg-type]


def _resp(url: str, body: str | bytes, status: int = 200) -> Response:
    b = body.encode("utf-8") if isinstance(body, str) else body
    return Response(status=status,
                    headers={"content-type": "text/html; charset=utf-8"},
                    body=b, url=url)


@dataclass
class _MockHttp:
    pages: dict[str, Response]

    def __post_init__(self) -> None:
        self.calls: list[str] = []

    async def get(self, url: str, **kwargs: object) -> Response:
        self.calls.append(url)
        r = self.pages.get(url)
        if r is None:
            return Response(status=404, headers={}, body=b"", url=url)
        return r

    async def resolve_dns(self, host: str) -> bool:
        # Tout ce que le mock connaît résout ; le reste échoue.
        return any(host in url for url in self.pages)


# --- Blacklist -------------------------------------------------------------


async def test_blacklist_rejected_no_fetch() -> None:
    http = _MockHttp({})
    r = await verify_candidate(
        _company(), Candidate("pappers.fr", "G5_aggregator"), http,
    )
    assert r.confidence == 0.0
    assert "blacklisted" in r.flags
    assert http.calls == []  # blacklist appliqué en amont


async def test_blacklist_subdomain_rejected() -> None:
    # `registrable_domain` doit attraper les sous-domaines de la blacklist.
    http = _MockHttp({})
    r = await verify_candidate(
        _company(), Candidate("m.pappers.fr", "G5_aggregator"), http,
    )
    assert "blacklisted" in r.flags


# --- Barème : SIREN / SIRET / TVA -----------------------------------------


async def test_siren_exact_scores_095() -> None:
    body = HTML_TPL.format(body="<p>SIREN 432 464 022 RCS Vienne</p>")
    http = _MockHttp({"https://exemple.fr/": _resp("https://exemple.fr/", body)})
    r = await verify_candidate(_company(), Candidate("exemple.fr", "G1_name"), http)
    assert r.confidence == 0.95
    kinds = [e.kind for e in r.evidences]
    assert "siren_exact" in kinds


async def test_siret_scores_095() -> None:
    body = HTML_TPL.format(body="<p>SIRET 43246402200024</p>")
    http = _MockHttp({"https://exemple.fr/": _resp("https://exemple.fr/", body)})
    r = await verify_candidate(_company(), Candidate("exemple.fr", "G1_name"), http)
    assert r.confidence == 0.95
    assert any(e.kind == "siret_exact" for e in r.evidences)


async def test_vat_scores_090() -> None:
    body = HTML_TPL.format(body="<p>TVA intracom : FR 12 432464022</p>")
    http = _MockHttp({"https://exemple.fr/": _resp("https://exemple.fr/", body)})
    r = await verify_candidate(_company(), Candidate("exemple.fr", "G1_name"), http)
    assert r.confidence == 0.90
    assert any(e.kind == "vat_contains_siren" for e in r.evidences)


async def test_evidences_deduplicated_by_kind_and_location() -> None:
    """Le même SIREN cité trois fois sur la même page = UNE preuve.
    La sortie est lue par un humain, pas un algo — dédup indispensable."""
    body = HTML_TPL.format(
        body="<p>SIREN 432 464 022 est notre numéro. "
             "Notre SIREN 432 464 022 apparaît aussi. "
             "Confirmation : SIREN 432 464 022.</p>"
    )
    http = _MockHttp({"https://exemple.fr/": _resp("https://exemple.fr/", body)})
    r = await verify_candidate(_company(), Candidate("exemple.fr", "G1_name"), http)
    # 3 mentions, 1 preuve.
    siren_evs = [e for e in r.evidences if e.kind == "siren_exact"]
    assert len(siren_evs) == 1
    assert siren_evs[0].location == "/"


async def test_evidence_records_location_and_detail() -> None:
    body = HTML_TPL.format(body="<p>SIREN 432 464 022 - Capital 50 000 €</p>")
    http = _MockHttp({"https://exemple.fr/": _resp("https://exemple.fr/", body)})
    r = await verify_candidate(_company(), Candidate("exemple.fr", "G1_name"), http)
    ev = next(e for e in r.evidences if e.kind == "siren_exact")
    assert ev.location == "/"
    assert "432" in ev.detail  # extrait lisible qui a déclenché la preuve


# --- Barème : adresse + dénomination --------------------------------------


async def test_address_and_name_scores_080() -> None:
    c = _company()
    c.denomination_full = "PANIF 4"
    c.etablissements = (Establishment(
        siret="43246402200024",
        numero_voie="12", type_voie="RUE", libelle_voie="DE LA FORGE",
        code_postal="38290", ville="SATOLAS", is_siege=True,
    ),)
    body = HTML_TPL.format(
        body="<p>PANIF 4 - 12 rue de la Forge - 38290 Satolas</p>"
    )
    http = _MockHttp({"https://panif4.fr/": _resp("https://panif4.fr/", body)})
    r = await verify_candidate(c, Candidate("panif4.fr", "G1_name"), http)
    assert r.confidence == 0.80
    assert any(e.kind == "address_and_name" for e in r.evidences)


# --- Barème : site_de_groupe (0.50, sous seuil) ---------------------------


async def test_site_de_groupe_scores_050_below_threshold() -> None:
    """Symétrique du maisonportelada : la page a la bonne dénomination
    ET un autre SIREN valide (Luhn). C'est le cas d'une filiale dont on
    trouve la maison mère. Preuve `site_de_groupe`, 0.50, sous le seuil,
    donc ABSTAINED — pas un mensonge dans un sens ni dans l'autre.
    """
    c = _company(siren="552081317", denomination_csv="ACME SUB")
    c.denomination_full = "ACME SUB"
    # 552032534 = autre SIREN Luhn-valide (parent).
    body = HTML_TPL.format(
        body="<p>ACME SUB, filiale du Groupe. SIREN parent 552 032 534.</p>"
    )
    http = _MockHttp({
        "https://groupe-acme.fr/": _resp("https://groupe-acme.fr/", body),
    })
    cand = Candidate("groupe-acme.fr", "G1_name")
    r = await verify_candidate(c, cand, http)
    assert r.confidence == 0.50
    ev = next(e for e in r.evidences if e.kind == "site_de_groupe")
    assert "552032534" in ev.detail
    # Sous seuil → ABSTAINED
    pr = await verify_all(c, [cand], http)
    assert pr.status == Status.ABSTAINED
    assert pr.runners_up[0].confidence == 0.50
    assert any(e.kind == "site_de_groupe" for e in pr.runners_up[0].evidences)


async def test_site_de_groupe_fires_when_no_target_address() -> None:
    """Nouveau : site avec la dénomination cible mais AUCUNE adresse
    de la cible → site_de_groupe (0.50), même sans autre SIREN.

    Cas type : atlascopco.fr pour ATLAS COPCO FRANCE — le site du
    groupe mentionne la filiale mais n'affiche pas son adresse
    française spécifique et n'a pas de mentions légales françaises."""
    c = _company(siren="348582834", denomination_csv="ATLAS COPCO FRANCE")
    c.denomination_full = "ATLAS COPCO FRANCE"
    c.etablissements = (Establishment(
        siret="34858283400021",
        numero_voie="26", type_voie="AVENUE",
        libelle_voie="DES FRERES LUMIERE",
        code_postal="93330", ville="NEUILLY SUR MARNE",
        is_siege=True,
    ),)
    # Page mentionne le nom mais avec l'adresse suédoise du groupe
    # (aucun match sur l'adresse française de la filiale).
    body = HTML_TPL.format(
        body="<p>ATLAS COPCO FRANCE, subsidiary of the group. "
             "HQ: Stockholm, Sweden.</p>"
    )
    http = _MockHttp({"https://atlascopco.fr/": _resp("https://atlascopco.fr/", body)})
    cand = Candidate("atlascopco.fr", "G1_name")
    r = await verify_candidate(c, cand, http)
    assert r.confidence == 0.50
    ev = next(e for e in r.evidences if e.kind == "site_de_groupe")
    assert "no_target_address" in ev.detail
    # Sous seuil → ABSTAINED (comportement voulu)
    pr = await verify_all(c, [cand], http)
    assert pr.status == Status.ABSTAINED


async def test_site_de_groupe_when_voie_and_cp_split_across_page() -> None:
    """Voie et CP présents mais SÉPARÉS (chacun pour un autre site du
    groupe listé) → l'adresse cible n'est pas vraiment présente. Fix
    du cas ATLAS COPCO FRANCE sur atlas-copco.fr : la page liste
    plusieurs implantations, la voie d'un site apparaît ailleurs, le
    CP d'un autre site aussi, mais pas ensemble. Doit sortir en
    site_de_groupe (0.50) plutôt qu'en address_and_name (0.80)."""
    c = _company(siren="348582834", denomination_csv="ATLAS COPCO FRANCE")
    c.denomination_full = "ATLAS COPCO FRANCE"
    c.etablissements = (Establishment(
        siret="34858283400021",
        numero_voie="14", type_voie="RUE", libelle_voie="LOUIS BLERIOT",
        code_postal="95740", ville="FREPILLON", is_siege=True,
    ),)
    # "Louis Bleriot" et "95740" présents, mais séparés par plus de
    # 100 chars → pas d'adresse cible au sens strict.
    filler = "x " * 300  # 600 chars de séparation
    body = HTML_TPL.format(
        body=(f"<h1>ATLAS COPCO FRANCE, filiale du groupe</h1>"
              f"<p>Nos sites historiques : Louis Blériot est notre "
              f"bâtiment fondateur.</p>"
              f"<p>{filler}</p>"
              f"<p>Autres implantations : Cergy 95740 (centre "
              f"logistique).</p>")
    )
    http = _MockHttp({"https://atlas-copco.fr/": _resp("https://atlas-copco.fr/", body)})
    r = await verify_candidate(c, Candidate("atlas-copco.fr", "G1_name"), http)
    assert r.confidence == 0.50
    kinds = [e.kind for e in r.evidences]
    assert "site_de_groupe" in kinds
    assert "address_and_name" not in kinds


async def test_address_and_name_requires_adjacent_voie_cp() -> None:
    """Test unitaire du garde-fou d'adjacence : voie et CP présents
    séparément (au-delà de 100 chars) ne comptent pas comme adresse."""
    c = _company()
    c.denomination_full = "PANIF 4"
    c.etablissements = (Establishment(
        siret="43246402200024",
        numero_voie="1", type_voie="RUE", libelle_voie="DE LA FORGE",
        code_postal="38290", ville="SATOLAS", is_siege=True,
    ),)
    # Voie tôt, CP séparé par >100 chars de bruit, pas d'autre correspondance.
    padding = "x " * 200
    body = HTML_TPL.format(
        body=f"<p>Panif 4 - de la Forge historique. {padding} "
             f"Nos bureaux ailleurs, 38290.</p>"
    )
    http = _MockHttp({"https://panif4.fr/": _resp("https://panif4.fr/", body)})
    r = await verify_candidate(c, Candidate("panif4.fr", "G1_name"), http)
    # Voie et CP non-adjacents → pas d'address_and_name.
    kinds = [e.kind for e in r.evidences]
    assert "address_and_name" not in kinds


async def test_site_de_groupe_not_triggered_when_no_etabs_known() -> None:
    """Si l'entreprise n'a AUCUN établissement connu (enrichment vide),
    on ne peut pas invoquer site_de_groupe sur 'adresse absente' : on
    tombe sur name_only, comme avant."""
    c = _company(siren="123456782", denomination_csv="ACMECORP")
    c.denomination_full = "ACMECORP"
    c.etablissements = ()  # aucun etab connu
    body = HTML_TPL.format(body="<p>Bienvenue chez ACMECORP</p>")
    http = _MockHttp({"https://acmecorp.fr/": _resp("https://acmecorp.fr/", body)})
    r = await verify_candidate(c, Candidate("acmecorp.fr", "G1_name"), http)
    assert r.confidence == 0.30
    assert any(e.kind == "name_only" for e in r.evidences)


# --- Barème : name_only ---------------------------------------------------


async def test_name_only_scores_030() -> None:
    c = _company(denomination_csv="ACMECORP")
    c.denomination_full = "ACMECORP"
    body = HTML_TPL.format(body="<p>Bienvenue chez ACMECORP.</p>")
    http = _MockHttp({"https://acmecorp.fr/": _resp("https://acmecorp.fr/", body)})
    r = await verify_candidate(c, Candidate("acmecorp.fr", "G1_name"), http)
    assert r.confidence == 0.30
    assert any(e.kind == "name_only" for e in r.evidences)


# --- Découverte des pages légales par parsing <a> -------------------------


async def test_legal_page_discovered_by_link_parsing() -> None:
    """Aucun chemin en dur : la preuve est en /mentions_leg/, atteinte
    en suivant un lien qui contient le mot 'mention' dans son texte."""
    c = _company()
    c.denomination_full = "PANIF 4"
    home = HTML_TPL.format(
        body='<a href="/mentions_leg/">Nos mentions légales</a>'
    )
    legal = HTML_TPL.format(body="<p>SIREN 432 464 022 RCS Vienne</p>")
    http = _MockHttp({
        "https://exemple.fr/": _resp("https://exemple.fr/", home),
        "https://exemple.fr/mentions_leg/":
            _resp("https://exemple.fr/mentions_leg/", legal),
    })
    r = await verify_candidate(c, Candidate("exemple.fr", "G1_name"), http)
    assert r.confidence == 0.95
    ev = next(e for e in r.evidences if e.kind == "siren_exact")
    assert ev.location == "/mentions_leg/"


async def test_legal_link_offsite_is_ignored() -> None:
    c = _company()
    c.denomination_full = "PANIF 4"
    home = HTML_TPL.format(
        body='<a href="https://autre-site.com/legal">Mentions</a>'
    )
    http = _MockHttp({"https://exemple.fr/": _resp("https://exemple.fr/", home)})
    r = await verify_candidate(c, Candidate("exemple.fr", "G1_name"), http)
    assert r.confidence == 0.0


# --- Test d'intégration : maisonportelada --------------------------------


async def test_maisonportelada_thai_page_abstained() -> None:
    """Test bloquant. Domaine expiré revendu, sert du spam SEO en thaï,
    candidat produit par un agrégateur (G5) sur la foi d'un SIREN
    correct côté fiche. Le vérificateur doit :
      - ne trouver AUCUNE preuve du SIREN sur la page ;
      - lever `lang_not_fr` ;
      - retourner confidence 0 → status ABSTAINED.
    """
    c = _company(siren="432464022", denomination_csv="PANIF 4")
    c.denomination_full = "PANIF 4"
    thai = (
        '<!DOCTYPE html><html lang="th"><head></head><body>'
        '<h1>เครื่องบดหินราคาถูก</h1>'
        '<p>เครื่องบดหิน จำหน่ายเครื่องบดหินคุณภาพสูง...</p>'
        '<p>bulk_stone_crusher_thailand_price_low</p>'
        '</body></html>'
    )
    http = _MockHttp({
        "https://maisonportelada.fr/":
            _resp("https://maisonportelada.fr/", thai),
    })
    cand = Candidate(
        domain="maisonportelada.fr",
        generator="G5_aggregator",
        context="found_via=usinenouvelle.com",
    )
    r = await verify_candidate(c, cand, http)
    assert r.confidence == 0.0
    assert "lang_not_fr" in r.flags
    # verify_all doit ABSTAINED et journaliser le candidat.
    pr = await verify_all(c, [cand], http)
    assert pr.status == Status.ABSTAINED
    assert len(pr.runners_up) == 1
    ru = pr.runners_up[0]
    assert ru.candidate.domain == "maisonportelada.fr"
    assert ru.candidate.generator == "G5_aggregator"
    assert "lang_not_fr" in ru.flags


# --- Journalisation de la zone grise --------------------------------------


async def test_all_candidates_journalized_by_verify_all() -> None:
    c = _company()
    c.denomination_full = "PANIF 4"
    body_ok = HTML_TPL.format(body="<p>PANIF 4 est notre société</p>")
    body_ko = HTML_TPL.format(body="<p>Site généraliste sans intérêt.</p>")
    http = _MockHttp({
        "https://has-name.fr/": _resp("https://has-name.fr/", body_ok),
        "https://empty.fr/": _resp("https://empty.fr/", body_ko),
    })
    cands = [
        Candidate("has-name.fr", "G1_name"),
        Candidate("empty.fr", "G1_name"),
    ]
    pr = await verify_all(c, cands, http)
    assert pr.status == Status.ABSTAINED
    assert len(pr.runners_up) == 2
    # Runners_up triés par confiance décroissante.
    assert pr.runners_up[0].confidence >= pr.runners_up[1].confidence
    assert pr.runners_up[0].candidate.domain == "has-name.fr"


async def test_tiebreak_prefers_least_costly_generator() -> None:
    """À score égal, on préfère le générateur le moins cher (G1 < G2)."""
    body = HTML_TPL.format(body="<p>SIREN 432 464 022</p>")
    http = _MockHttp({
        "https://a.fr/": _resp("https://a.fr/", body),
        "https://b.fr/": _resp("https://b.fr/", body),
    })
    cands = [
        Candidate("b.fr", "G2_director"),
        Candidate("a.fr", "G1_name"),
    ]
    pr = await verify_all(_company(), cands, http)
    assert pr.status == Status.FOUND
    assert pr.generator == "G1_name"
    assert pr.domain == "a.fr"


# --- Parked = rejet explicite, pas malus -----------------------------------


async def test_parked_domain_rejected_with_dedicated_evidence() -> None:
    """Un domaine parked ne peut PAS être le site officiel : rejet
    explicite (confidence 0) avec preuve `parked_domain`, même si
    le SIREN cible apparaîtrait ailleurs. Le candidat reste dans
    runners_up pour audit."""
    c = _company()
    body = (
        '<!DOCTYPE html><html lang="en"><body>'
        '<p>' + ("This domain is for sale on Sedo.com. " * 10) + '</p>'
        '<p>SIREN 432 464 022</p>'
        '</body></html>'
    )
    http = _MockHttp({"https://exp.fr/": _resp("https://exp.fr/", body)})
    r = await verify_candidate(c, Candidate("exp.fr", "G1_name"), http)
    assert r.confidence == 0.0
    assert "looks_parked" in r.flags
    kinds = [e.kind for e in r.evidences]
    assert kinds == ["parked_domain"]  # aucune autre preuve considérée


async def test_empty_page_rejected_as_parked() -> None:
    body = '<html><body></body></html>'
    http = _MockHttp({"https://x.fr/": _resp("https://x.fr/", body)})
    r = await verify_candidate(_company(), Candidate("x.fr", "G1_name"), http)
    assert r.confidence == 0.0
    assert any(e.kind == "parked_domain" for e in r.evidences)


# --- Flags = malus, pas rejet ---------------------------------------------


async def test_lang_not_fr_does_not_reject_a_siren_hit() -> None:
    """Sur une page anglaise contenant le bon SIREN, on garde confiance
    élevée : le flag applique un petit malus, il ne rejette pas."""
    c = _company()
    body = (
        '<!DOCTYPE html><html lang="en"><head></head>'
        '<body><p>' + ("english content " * 60) + '</p>'
        '<p>SIREN 432 464 022</p></body></html>'
    )
    http = _MockHttp({"https://exemple.fr/": _resp("https://exemple.fr/", body)})
    r = await verify_candidate(c, Candidate("exemple.fr", "G1_name"), http)
    # 0.95 - 0.10 (lang_not_fr) = 0.85, toujours au-dessus de 0.75.
    assert "lang_not_fr" in r.flags
    assert r.confidence == 0.85
    pr = await verify_all(c, [Candidate("exemple.fr", "G1_name")], http)
    assert pr.status == Status.FOUND
