"""Pipeline en cascade.

Round 1 (G1+G2+G3) sur toutes les entreprises.
Round 2 (G4+G5)   sur le reliquat ABSTAINED du round 1.
Round 3 (G6)       sur le reliquat du round 2.
Round 4 (G7, OSM)  derrière `--enable-osm`, sur le reliquat final.

Chaque round journalise combien d'entreprises passent d'ABSTAINED à
FOUND — c'est le gain net du générateur ajouté.

Une exception au niveau `search` marque l'entreprise FAILED (pas
ABSTAINED) : c'est la différence entre "verdict assumé" et "pipeline
cassé sur cette ligne".
"""
from __future__ import annotations

import asyncio
import sys
from collections import Counter
from typing import Any

from .config import CONFIDENCE_THRESHOLD
from .http import HttpClient
from .models import (
    Candidate, Company, PipelineResult, Status, VerificationResult,
)
from .verify import verify_candidate


async def run_pipeline(
    companies: list[Company],
    http: HttpClient,
    *,
    threshold: float = CONFIDENCE_THRESHOLD,
    enable_osm: bool = False,
    log_progress: bool = True,
) -> tuple[dict[str, PipelineResult], list[dict[str, Any]]]:
    """Exécute la cascade complète.

    Retourne (résultats indexés par SIREN, journal de la cascade).
    """
    from .generators import (
        aggregators, guess_director, guess_name,
        search, siren_search, wikidata,
    )

    results: dict[str, PipelineResult] = {
        c.siren: PipelineResult(company=c, status=Status.ABSTAINED)
        for c in companies
    }
    log: list[dict[str, Any]] = []

    # ---------- Round 1 : G1 + G2 + G3 sur tout le monde ----------
    _p(log_progress, f"[round 1] G1+G2+G3 sur {len(companies)} entreprises")
    wikidata_map = await wikidata.generate_bulk(
        [c.siren for c in companies], http,
    )
    round1_cands: list[list[Candidate]] = []
    total_r1 = 0
    for c in companies:
        cands = _dedup(
            guess_name.generate(c)
            + guess_director.generate(c)
            + list(wikidata_map.get(c.siren, []))
        )
        round1_cands.append(cands)
        total_r1 += len(cands)
    # Batched parallel : 500 entreprises × ~10 candidats = trop de
    # coroutines pendantes en même temps (DNS OS finit par saturer).
    # 25 par batch : chaque batch tourne en parallèle, batches
    # séquentiels. Log le progrès pour visibilité.
    BATCH = 25
    finished: list[PipelineResult] = []
    for i in range(0, len(companies), BATCH):
        batch_c = companies[i:i + BATCH]
        batch_cands = round1_cands[i:i + BATCH]
        _p(log_progress, f"  round 1 batch {i//BATCH+1}/"
                          f"{(len(companies)+BATCH-1)//BATCH} "
                          f"({len(batch_c)} entreprises)")
        results_batch = await asyncio.gather(*[
            _verify_and_merge(c, cands, results[c.siren], http, threshold)
            for c, cands in zip(batch_c, batch_cands)
        ])
        finished.extend(results_batch)
    for c, pr in zip(companies, finished):
        results[c.siren] = pr
    log.append(_round_stats(1, ["G1_name", "G2_director", "G3_wikidata"],
                              results, total_r1, transitions=None))

    # ---------- Round 2 : G4 + G5 sur ABSTAINED ----------
    remainder = [c for c in companies
                 if results[c.siren].status == Status.ABSTAINED]
    _p(log_progress, f"[round 2] G4+G5 sur {len(remainder)} entreprises abstained")
    total_r2 = 0
    prev_found = _count(results)[Status.FOUND]
    for idx, c in enumerate(remainder, start=1):
        if log_progress and idx % 25 == 0:
            _p(True, f"  round 2 [{idx}/{len(remainder)}] "
                     f"cands_so_far={total_r2}")
        try:
            raw = await search.search_raw(c, http)
            g4 = search.generate(c, raw)
            g5 = await aggregators.generate(c, raw, http)
        except Exception as e:  # noqa: BLE001
            results[c.siren].status = Status.FAILED
            results[c.siren].error = f"search_error:{type(e).__name__}:{e}"
            continue
        cands = _dedup(g4 + g5)
        total_r2 += len(cands)
        results[c.siren] = await _verify_and_merge(
            c, cands, results[c.siren], http, threshold,
        )
    transitions_r2 = _count(results)[Status.FOUND] - prev_found
    log.append(_round_stats(2, ["G4_search", "G5_aggregator"], results,
                              total_r2, transitions=transitions_r2))

    # ---------- Round 3 : G6 sur ABSTAINED ----------
    remainder = [c for c in companies
                 if results[c.siren].status == Status.ABSTAINED]
    _p(log_progress, f"[round 3] G6 sur {len(remainder)} entreprises abstained")
    total_r3 = 0
    prev_found = _count(results)[Status.FOUND]
    for idx, c in enumerate(remainder, start=1):
        if log_progress and idx % 25 == 0:
            _p(True, f"  round 3 [{idx}/{len(remainder)}]")
        try:
            cands = await siren_search.generate(c, http)
        except Exception as e:  # noqa: BLE001
            results[c.siren].status = Status.FAILED
            results[c.siren].error = f"search_error:{type(e).__name__}:{e}"
            continue
        cands = _dedup(cands)
        total_r3 += len(cands)
        results[c.siren] = await _verify_and_merge(
            c, cands, results[c.siren], http, threshold,
        )
    transitions_r3 = _count(results)[Status.FOUND] - prev_found
    log.append(_round_stats(3, ["G6_siren"], results, total_r3,
                              transitions=transitions_r3))

    # ---------- Round 4 : G7 OSM (flag) ----------
    if enable_osm:
        remainder = [c for c in companies
                     if results[c.siren].status == Status.ABSTAINED]
        _p(log_progress, f"[round 4] G7 (OSM) sur {len(remainder)} entreprises")
        log.append({
            "round": 4, "generators": ["G7_osm"],
            "note": "G7 non implémenté au lot 4",
            "counts": {s.value: _count(results).get(s, 0) for s in Status},
        })

    return results, log


# --- Helpers ---------------------------------------------------------------


async def _verify_and_merge(
    company: Company,
    new_cands: list[Candidate],
    prev: PipelineResult,
    http: HttpClient,
    threshold: float,
) -> PipelineResult:
    """Vérifie les nouveaux candidats, fusionne avec le journal."""
    new_results: list[VerificationResult] = []
    seen_previous = {(r.candidate.domain, r.candidate.generator)
                     for r in prev.runners_up}
    for cand in new_cands:
        # Évite de re-vérifier un candidat déjà connu (cache HTTP le
        # ferait de toute façon, mais on court-circuite avant même
        # de lancer la corout).
        if (cand.domain, cand.generator) in seen_previous:
            continue
        new_results.append(await verify_candidate(company, cand, http))
    all_results = list(prev.runners_up) + new_results
    return _pick_winner(company, all_results, threshold)


def _pick_winner(
    company: Company,
    results: list[VerificationResult],
    threshold: float,
) -> PipelineResult:
    passing = [
        r for r in results
        if r.confidence >= threshold and r.fetch_ok
           and "blacklisted" not in r.flags
    ]
    # Départage : score desc, coût générateur croissant (G1_ < G2_ < ...),
    # longueur de domaine croissante (préfère la racine courte à ses
    # variantes plus longues), puis alpha. La longueur agit comme
    # tie-break sémantique : sur KRAMER EQUITATION on préfère kramer.fr
    # à kramer-equitation.fr, sur GALADRIM on préfère galadrim.fr à
    # galadrim.com. Sans ça, deux runs sur des caches différents (dont
    # l'un a pu fetcher plus de candidats) donnent des winners différents
    # entre eux, sur des candidats sémantiquement équivalents.
    ranked = tuple(sorted(results, key=lambda r: (
        -r.confidence, r.candidate.generator,
        len(r.candidate.domain), r.candidate.domain,
    )))
    if passing:
        passing.sort(key=lambda r: (
            -r.confidence, r.candidate.generator,
            len(r.candidate.domain), r.candidate.domain,
        ))
        w = passing[0]
        return PipelineResult(
            company=company, status=Status.FOUND,
            domain=w.candidate.domain, confidence=w.confidence,
            evidences=w.evidences, flags=w.flags,
            generator=w.candidate.generator, runners_up=ranked,
        )
    return PipelineResult(
        company=company, status=Status.ABSTAINED, runners_up=ranked,
    )


def _dedup(cands: list[Candidate]) -> list[Candidate]:
    seen: set[tuple[str, str]] = set()
    out: list[Candidate] = []
    for c in cands:
        key = (c.domain, c.generator)
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
    return out


def _count(results: dict[str, PipelineResult]) -> dict[Status, int]:
    return Counter(r.status for r in results.values())


def _round_stats(
    round_num: int,
    generators: list[str],
    results: dict[str, PipelineResult],
    n_cands: int,
    transitions: int | None,
) -> dict[str, Any]:
    counts = _count(results)
    return {
        "round": round_num,
        "generators": generators,
        "n_candidates_generated": n_cands,
        "transitions_to_found": transitions,
        "counts": {s.value: counts.get(s, 0) for s in Status},
    }


def _p(enabled: bool, msg: str) -> None:
    if enabled:
        print(msg, file=sys.stderr)
