"""Persistance des résultats du pipeline.

- `out/resultats.csv`       : sortie exigée par l'énoncé.
- `out/pipeline_state.jsonl`: état complet (avec runners_up) pour stats.
- `out/pipeline_log.jsonl`  : journal par tour de cascade.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from .config import OUT_DIR
from .models import (
    Candidate, Company, Evidence, PipelineResult, Status,
    VerificationResult,
)

RESULTATS_CSV = OUT_DIR / "resultats.csv"
PIPELINE_STATE_JSONL = OUT_DIR / "pipeline_state.jsonl"
PIPELINE_LOG_JSONL = OUT_DIR / "pipeline_log.jsonl"
AUDIT_ADDR_CSV = OUT_DIR / "audit_address_and_name.csv"
AUDIT_SIREN_CSV = OUT_DIR / "audit_siren_exact.csv"


# --- resultats.csv (sortie exigée) ---------------------------------------


def write_resultats(
    results: dict[str, PipelineResult],
    companies: list[Company],
    path: Path = RESULTATS_CSV,
) -> None:
    """Écrit dans l'ordre du CSV d'entrée. UTF-8 avec BOM, CRLF, sep `;`,
    format aligné sur le CSV d'origine."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";", lineterminator="\r\n")
        w.writerow(["siren", "denomination", "statut", "domaine",
                    "confiance", "preuves", "generateur", "flags"])
        for c in companies:
            r = results.get(c.siren)
            if r is None:
                w.writerow([c.siren, c.denomination_csv,
                            Status.FAILED.value, "", "", "", "", "missing"])
                continue
            found = r.status == Status.FOUND
            w.writerow([
                c.siren,
                c.denomination_csv,
                r.status.value,
                r.domain or "",
                f"{r.confidence:.4f}" if found else "",
                _format_evidences(r.evidences) if found else "",
                r.generator or "",
                " ".join(r.flags),
            ])


def _format_evidences(evidences: tuple[Evidence, ...]) -> str:
    """"siren_exact_sur_/mentions-legales+adresse_sur_/"."""
    return "+".join(f"{e.kind}_sur_{e.location}" for e in evidences)


# --- pipeline_state.jsonl -------------------------------------------------


def write_pipeline_state(
    results: dict[str, PipelineResult],
    path: Path = PIPELINE_STATE_JSONL,
) -> None:
    """État complet par SIREN, trié pour déterminisme."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for siren in sorted(results):
            f.write(json.dumps(_pr_to_dict(results[siren]),
                                ensure_ascii=False, sort_keys=True))
            f.write("\n")


def read_pipeline_state(
    path: Path = PIPELINE_STATE_JSONL,
) -> list[PipelineResult]:
    out: list[PipelineResult] = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if s:
                out.append(_pr_from_dict(json.loads(s)))
    return out


def _pr_to_dict(r: PipelineResult) -> dict[str, Any]:
    return {
        "siren": r.company.siren,
        "denomination_csv": r.company.denomination_csv,
        "denomination_full": r.company.denomination_full,
        "status": r.status.value,
        "domain": r.domain,
        "confidence": r.confidence,
        "generator": r.generator,
        "evidences": [_ev_to_dict(e) for e in r.evidences],
        "flags": list(r.flags),
        "error": r.error,
        "runners_up": [_vr_to_dict(v) for v in r.runners_up],
    }


def _pr_from_dict(d: dict[str, Any]) -> PipelineResult:
    # Reconstitue un Company minimal (suffisant pour stats).
    c = Company(
        siren=d["siren"],
        denomination_csv=d["denomination_csv"],
        code_naf=None, ville_csv=None, code_postal_csv=None,
        tranche_effectif=None, dirigeant_csv=None,
        denomination_full=d.get("denomination_full"),
    )
    return PipelineResult(
        company=c,
        status=Status(d["status"]),
        domain=d.get("domain"),
        confidence=d.get("confidence") or 0.0,
        evidences=tuple(_ev_from_dict(e) for e in d.get("evidences", [])),
        flags=tuple(d.get("flags") or []),
        generator=d.get("generator"),
        error=d.get("error"),
        runners_up=tuple(_vr_from_dict(v) for v in d.get("runners_up", [])),
    )


def _ev_to_dict(e: Evidence) -> dict[str, str]:
    return {"kind": e.kind, "location": e.location, "detail": e.detail}


def _ev_from_dict(d: dict[str, str]) -> Evidence:
    return Evidence(kind=d["kind"], location=d["location"],
                    detail=d.get("detail", ""))


def _vr_to_dict(v: VerificationResult) -> dict[str, Any]:
    return {
        "candidate": {
            "domain": v.candidate.domain,
            "generator": v.candidate.generator,
            "context": v.candidate.context,
            "flags": list(v.candidate.flags),
        },
        "confidence": v.confidence,
        "evidences": [_ev_to_dict(e) for e in v.evidences],
        "flags": list(v.flags),
        "fetch_ok": v.fetch_ok,
        "error": v.error,
    }


def _vr_from_dict(d: dict[str, Any]) -> VerificationResult:
    c = d["candidate"]
    return VerificationResult(
        candidate=Candidate(
            domain=c["domain"], generator=c["generator"],
            context=c.get("context", ""),
            flags=tuple(c.get("flags") or []),
        ),
        confidence=d.get("confidence") or 0.0,
        evidences=tuple(_ev_from_dict(e) for e in d.get("evidences", [])),
        flags=tuple(d.get("flags") or []),
        fetch_ok=bool(d.get("fetch_ok", True)),
        error=d.get("error"),
    )


# --- pipeline_log.jsonl ---------------------------------------------------


def write_pipeline_log(
    log: list[dict[str, Any]], path: Path = PIPELINE_LOG_JSONL,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for entry in log:
            f.write(json.dumps(entry, ensure_ascii=False, sort_keys=True))
            f.write("\n")


def read_pipeline_log(
    path: Path = PIPELINE_LOG_JSONL,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if s:
                out.append(json.loads(s))
    return out


# --- Audit ----------------------------------------------------------------


def write_audit_files(
    results: list[PipelineResult],
    *,
    sample_seed: int,
    sample_n_siren: int = 20,
    force: bool = False,
) -> dict[str, int]:
    """Écrit les deux CSV d'audit avec colonne verdict vide.

    - `audit_address_and_name.csv` : tous les FOUND dont la preuve la
      plus forte est address_and_name (à examiner en priorité).
    - `audit_siren_exact.csv` : échantillon déterministe de N FOUND
      dont la preuve la plus forte est siren_exact/siret_exact (pour
      cross-checker la précision de la preuve la plus solide).

    N'écrase JAMAIS un fichier existant sans `force=True` : les
    annotations manuelles seraient perdues.
    """
    import csv
    import random
    from .models import Status, strongest_evidence_kind

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}

    addr = [
        r for r in results
        if r.status == Status.FOUND
        and strongest_evidence_kind(r.evidences) == "address_and_name"
    ]
    addr.sort(key=lambda r: r.company.siren)
    counts["address_and_name"] = _write_audit_csv(
        AUDIT_ADDR_CSV, addr, kind_filter=("address_and_name",),
        force=force,
    )

    strong = [
        r for r in results
        if r.status == Status.FOUND
        and strongest_evidence_kind(r.evidences) in ("siren_exact", "siret_exact")
    ]
    strong.sort(key=lambda r: r.company.siren)
    n = min(sample_n_siren, len(strong))
    if n > 0:
        rng = random.Random(sample_seed)
        idx = sorted(rng.sample(range(len(strong)), n))
        sampled = [strong[i] for i in idx]
    else:
        sampled = []
    counts["siren_exact"] = _write_audit_csv(
        AUDIT_SIREN_CSV, sampled,
        kind_filter=("siren_exact", "siret_exact"),
        force=force,
    )
    return counts


def _write_audit_csv(
    path: Path,
    results: list[PipelineResult],
    kind_filter: tuple[str, ...],
    force: bool,
) -> int:
    import csv
    import sys as _sys
    if path.exists() and not force:
        print(f"[audit] {path} existe déjà, préservation des annotations "
              f"(--force pour écraser)", file=_sys.stderr)
        return -1
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";", lineterminator="\r\n")
        w.writerow(["siren", "denomination", "domain", "location",
                    "detail", "verdict", "motif"])
        for r in results:
            ev = next(
                (e for e in r.evidences if e.kind in kind_filter), None,
            )
            if ev is None:
                continue
            w.writerow([
                r.company.siren,
                r.company.denomination_csv or "",
                r.domain or "",
                ev.location,
                ev.detail,
                "",  # verdict : ok / ko / autre (à remplir à la main)
                "",  # motif : site_de_groupe / homonyme / annuaire /
                     # domaine_mort / sous_traitant / autre
            ])
    return len(results)


def read_audit_verdicts(path: Path) -> list[tuple[str, str, str]]:
    """Retourne [(siren, verdict, motif)] pour les lignes annotées.

    Verdict normalisé plus tard côté stats. Motif = catégorie d'erreur
    quand verdict=ko (site_de_groupe / homonyme / annuaire / domaine_mort
    / sous_traitant / autre). Ne raise jamais.
    """
    import csv
    out: list[tuple[str, str, str]] = []
    if not path.exists():
        return out
    with open(path, encoding="utf-8-sig") as f:
        reader = csv.DictReader(f, delimiter=";")
        for row in reader:
            v = (row.get("verdict") or "").strip().lower()
            m = (row.get("motif") or "").strip().lower()
            if v:
                out.append((row.get("siren", ""), v, m))
    return out
