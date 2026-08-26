"""Tests des fonctions pures. Aucun réseau."""
from __future__ import annotations

from matrila.normalize import (
    director_variants,
    extract_other_sirens,
    find_target_siren,
    luhn_ok,
    registrable_domain,
    split_director,
    strip_legal_forms,
    variants_from_name,
)


# --- strip_legal_forms -----------------------------------------------------


def test_strip_soc_ets_tancogne_keeps_last_token() -> None:
    # Piège central : retirer soc + ets sans vider la chaîne.
    assert strip_legal_forms("SOC ETS TANCOGNE") == "tancogne"


def test_strip_all_legal_returns_original() -> None:
    # Garde-fou : que des formes juridiques → on garde le nom d'origine.
    assert strip_legal_forms("SAS SARL") == "sas sarl"


def test_strip_truncated_denomination() -> None:
    # Dénomination INSEE tronquée à 30 caractères, réelle.
    assert (
        strip_legal_forms("SOC ETUDES REALIS MATER INDUST")
        == "etudes realis mater indust"
    )


def test_strip_head_and_tail() -> None:
    assert strip_legal_forms("ATLAS COPCO FRANCE") == "atlas copco"


def test_strip_empty_input() -> None:
    assert strip_legal_forms("") == ""
    assert strip_legal_forms(None) == ""  # type: ignore[arg-type]


# --- variants_from_name ----------------------------------------------------


def test_variants_gsbs_no_spaces() -> None:
    # G.S.B.S. : points supprimés, pas remplacés par espace.
    variants = variants_from_name("G.S.B.S.")
    assert "gsbs" in variants


def test_variants_orion_33_keeps_digit() -> None:
    variants = variants_from_name("ORION 33")
    assert "orion33" in variants
    assert "orion-33" in variants
    assert "orion" in variants  # premier token, 5 chars


def test_variants_acronym_for_multi_token() -> None:
    variants = variants_from_name("SOC ETUDES REALIS MATER INDUST")
    # 4 tokens après strip → acronyme "ermi" (etudes/realis/mater/indust)
    assert "ermi" in variants
    assert "etudesrealismaterindust" in variants
    assert "etudes-realis-mater-indust" in variants
    assert "etudes" in variants  # premier token, 6 chars


def test_variants_no_first_token_when_too_short() -> None:
    variants = variants_from_name("BEL AIR")
    # "bel" fait 3 chars → pas gardé comme premier token seul
    assert "bel" not in variants
    assert "belair" in variants


def test_variants_empty_input() -> None:
    assert variants_from_name("") == []


# --- split_director --------------------------------------------------------


def test_director_usage_and_birth() -> None:
    # Cas central : maisonportelada doit sortir de MARILLAT ou PORTELADA.
    usage, birth = split_director("VIRGINIE PORTELADA (MARILLAT)")
    assert usage == "portelada"
    assert birth == "marillat"


def test_director_no_parens() -> None:
    usage, birth = split_director("PHILIPPE CASGRAIN")
    assert usage == "casgrain"
    assert birth is None


def test_director_same_birth_and_usage() -> None:
    usage, birth = split_director("CHRISTOPHE COQUILLARD (COQUILLARD)")
    assert usage == "coquillard"
    assert birth == "coquillard"


def test_director_empty_or_none() -> None:
    assert split_director(None) == ("", None)
    assert split_director("") == ("", None)


# --- director_variants -----------------------------------------------------


def test_director_variants_include_maison_portelada() -> None:
    variants = director_variants("portelada", "marillat")
    for expected in (
        "portelada", "maisonportelada", "etsportelada", "groupeportelada",
        "marillat", "maisonmarillat", "etsmarillat", "groupemarillat",
    ):
        assert expected in variants


def test_director_variants_too_short() -> None:
    # 3 chars → aucun variant produit
    assert director_variants("eyk", None) == []


def test_director_variants_missing_dirigeant() -> None:
    # 156 lignes du CSV ont un dirigeant vide.
    usage, birth = split_director(None)
    assert director_variants(usage, birth) == []


# --- registrable_domain ----------------------------------------------------


def test_registrable_strips_subdomain() -> None:
    assert registrable_domain("www.maisonportelada.fr") == "maisonportelada.fr"


def test_registrable_multi_level_tld() -> None:
    assert registrable_domain("https://sub.example.co.uk/x") == "example.co.uk"


def test_registrable_blacklist_subdomain_match() -> None:
    # Doit ramener au domaine racine pour matcher la blacklist.
    assert registrable_domain("m.pappers.fr") == "pappers.fr"


def test_registrable_empty_input() -> None:
    assert registrable_domain("") == ""


# --- luhn_ok ---------------------------------------------------------------


def test_luhn_true_on_panif4() -> None:
    assert luhn_ok("432464022") is True


def test_luhn_false_on_bad() -> None:
    assert luhn_ok("123456789") is False


def test_luhn_false_on_non_digit() -> None:
    assert luhn_ok("abc123def") is False


# --- find_target_siren -----------------------------------------------------


def test_find_target_siren_hit() -> None:
    matches = find_target_siren("Notre SIREN est 432 464 022.", "432464022")
    forms = [m["form"] for m in matches]
    assert "siren" in forms


def test_find_target_siren_rejects_embedded() -> None:
    # 9 chiffres noyés dans une plus longue séquence : pas un SIREN.
    matches = find_target_siren("Numero 1432464022234", "432464022")
    assert matches == []


def test_find_target_siren_capital_prefix() -> None:
    # Cas exigé : un autre nombre sur la même ligne ne doit pas faire
    # rater le SIREN qui vient ensuite. Reconnaissance par groupements.
    matches = find_target_siren(
        "Capital 50 000 € - SIREN 432 464 022", "432464022"
    )
    forms = [m["form"] for m in matches]
    assert "siren" in forms
    assert len(matches) == 1


def test_find_target_siren_dotted_form() -> None:
    matches = find_target_siren("Ref: 432.464.022 RCS Vienne", "432464022")
    assert any(m["form"] == "siren" for m in matches)


def test_find_target_siren_only_matches_target() -> None:
    # Un autre SIREN 3+3+3 dans la page ne doit pas déclencher.
    matches = find_target_siren("Autres: 123 456 789", "432464022")
    assert matches == []


def test_find_target_siret_accepted() -> None:
    # SIRET = SIREN + 5 chiffres. Preuve équivalente.
    matches = find_target_siren("SIRET 43246402200024", "432464022")
    forms = [m["form"] for m in matches]
    assert forms == ["siret"]


def test_find_target_vat() -> None:
    matches = find_target_siren("TVA: FR12432464022", "432464022")
    assert any(m["form"] == "vat" for m in matches)


def test_find_target_vat_with_spaces() -> None:
    matches = find_target_siren("TVA FR 12 432464022", "432464022")
    assert any(m["form"] == "vat" for m in matches)


def test_find_target_no_double_count_on_siret() -> None:
    # Un SIRET ne doit pas générer aussi une preuve "siren nu".
    matches = find_target_siren("43246402200024", "432464022")
    forms = [m["form"] for m in matches]
    assert forms.count("siren") == 0
    assert forms.count("siret") == 1


# --- extract_other_sirens --------------------------------------------------


def test_extract_other_sirens_filters_by_luhn() -> None:
    text = "SIREN 432 464 022 et le faux 123456789"
    others = extract_other_sirens(text, exclude="")
    assert "432464022" in others
    assert "123456789" not in others


def test_extract_other_sirens_excludes_target() -> None:
    assert extract_other_sirens("SIREN 432 464 022", exclude="432464022") == []
