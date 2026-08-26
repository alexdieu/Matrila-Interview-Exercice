"""Tests des générateurs G1 / G2 / G3. Aucun réseau (mock pour G3)."""
from __future__ import annotations

from matrila.generators.guess_director import generate as g2
from matrila.generators.guess_name import generate as g1
from matrila.generators.wikidata import generate_bulk as g3
from matrila.models import Company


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


# --- G1 --------------------------------------------------------------------


def test_g1_uses_full_denomination_when_available() -> None:
    c = _company()
    c.denomination_full = "MAISON PORTELADA"
    domains = {cd.domain for cd in g1(c)}
    assert "maisonportelada.fr" in domains


def test_g1_falls_back_to_csv() -> None:
    c = _company(denomination_csv="PORTELADA")
    # Pas d'enrichissement → utilise le CSV.
    domains = {cd.domain for cd in g1(c)}
    assert "portelada.fr" in domains


def test_g1_uses_noms_commerciaux() -> None:
    c = _company()
    c.denomination_full = "PANIF 4"
    c.noms_commerciaux = ("MAISON PORTELADA",)
    domains = {cd.domain for cd in g1(c)}
    assert "maisonportelada.fr" in domains


def test_g1_uses_sigle() -> None:
    c = _company(denomination_csv="COMPAGNIE INDUSTRIELLE MACHIN")
    c.sigle = "CIMACH"
    domains = {cd.domain for cd in g1(c)}
    assert "cimach.fr" in domains


def test_g1_uses_alias_from_parenthesized_nom_complet() -> None:
    # Cas SODIPA : sigle absent du champ sigle, présent en parens de
    # nom_complet. Doit être extrait comme alias et alimenter G1.
    c = _company(denomination_csv="SOC DISTRI POMPES ARROSAGES SODIPA")
    c.denomination_full = "SOC DISTRI POMPES ARROSAGES SODIPA"
    c.sigle = None
    c.aliases = ("SODIPA",)
    domains = {cd.domain for cd in g1(c)}
    assert "sodipa.fr" in domains
    assert "sodipa.com" in domains


def test_g1_uses_dash_split_noms_commerciaux() -> None:
    # SERENSIA cas : nom_commercial composé "A - B - C".
    c = _company(denomination_csv="SERENSIA")
    c.denomination_full = "SERENSIA"
    c.aliases = ("SERENSIA", "ARADUS", "SERENSIA BY QUADIENT")
    domains = {cd.domain for cd in g1(c)}
    assert "aradus.fr" in domains


def test_g1_respects_max_per_generator() -> None:
    c = _company()
    c.denomination_full = "SOC ETUDES REALIS MATER INDUST"
    assert len(g1(c)) <= 10


def test_g1_first_candidate_is_fr() -> None:
    c = _company(denomination_csv="PORTELADA")
    cands = g1(c)
    assert cands[0].domain == "portelada.fr"
    assert cands[1].domain == "portelada.com"


def test_g1_records_generator_and_context() -> None:
    c = _company(denomination_csv="PORTELADA")
    cands = g1(c)
    assert cands[0].generator == "G1_name"
    assert "variant=portelada" in cands[0].context


# --- G2 --------------------------------------------------------------------


def test_g2_union_csv_and_api() -> None:
    c = _company(dirigeant_csv="VIRGINIE PORTELADA (MARILLAT)")
    c.dirigeants = ("JEAN DUPONT",)
    domains = {cd.domain for cd in g2(c)}
    assert "maisonportelada.fr" in domains
    assert "marillat.fr" in domains
    assert "dupont.fr" in domains


def test_g2_no_duplicate_between_csv_and_api() -> None:
    c = _company(dirigeant_csv="VIRGINIE PORTELADA")
    c.dirigeants = ("VIRGINIE PORTELADA",)
    domains = [cd.domain for cd in g2(c)]
    assert domains.count("portelada.fr") == 1


def test_g2_empty_when_no_director() -> None:
    c = _company(dirigeant_csv=None)
    c.dirigeants = ()
    assert g2(c) == []


def test_g2_only_fr_com_tlds() -> None:
    c = _company(dirigeant_csv="JEAN DUPONT")
    tlds = {cd.domain.split(".")[-1] for cd in g2(c)}
    assert tlds <= {"fr", "com"}


# --- G3 (mock) -------------------------------------------------------------


class _MockResp:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self.status = status
        self.body = body
        self.headers: dict[str, str] = {}
        self.url = ""
        self.from_cache = False

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 400

    @property
    def text(self) -> str:
        return self.body.decode("utf-8")

    def json(self) -> object:
        import json
        return json.loads(self.body)


class _MockHttp:
    def __init__(self, resp: _MockResp) -> None:
        self._resp = resp
        self.last_form: dict[str, str] | None = None

    async def post_form(self, url: str, form: dict[str, str],
                        **kwargs: object) -> _MockResp:
        self.last_form = form
        return self._resp


async def test_g3_bulk_parses_bindings() -> None:
    body = (b'{"results": {"bindings": ['
            b'{"siren": {"value": "432464022"},'
            b' "website": {"value": "https://www.panif4.fr/"}}'
            b']}}')
    http = _MockHttp(_MockResp(body))
    out = await g3(["432464022", "999999999"], http)  # type: ignore[arg-type]
    assert set(out.keys()) == {"432464022", "999999999"}
    assert out["999999999"] == []
    assert len(out["432464022"]) == 1
    assert out["432464022"][0].domain == "panif4.fr"
    assert out["432464022"][0].generator == "G3_wikidata"


async def test_g3_bulk_empty_bindings() -> None:
    http = _MockHttp(_MockResp(b'{"results": {"bindings": []}}'))
    out = await g3(["432464022"], http)  # type: ignore[arg-type]
    assert out["432464022"] == []


async def test_g3_bulk_skips_invalid_sirens() -> None:
    http = _MockHttp(_MockResp(b'{"results": {"bindings": []}}'))
    out = await g3(["", "abc", "12345678"], http)  # type: ignore[arg-type]
    assert out == {}


async def test_g3_bulk_single_query_all_sirens() -> None:
    http = _MockHttp(_MockResp(b'{"results": {"bindings": []}}'))
    await g3(["111111111", "222222222"], http)  # type: ignore[arg-type]
    assert http.last_form is not None
    q = http.last_form["query"]
    # Une seule requête, VALUES contient les deux SIRENs.
    assert '"111111111"' in q
    assert '"222222222"' in q
