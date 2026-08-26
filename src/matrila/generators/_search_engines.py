"""Wrappers moteurs de recherche. Partagés entre G4 et G6.

- DDG via `ddgs` (sync, exécuté dans un executor).
- Mojeek en repli, HTML scraping (Mojeek n'expose pas de sortie JSON
  publique). Utilisé uniquement quand DDG lève DDGSException/
  TimeoutException (ban IP, quota).

Les deux passent par `http.cached_search` : sérialisation JSON du
résultat dans la SQLite du cache, rejouable hors ligne.
"""
from __future__ import annotations

from urllib.parse import quote_plus

from selectolax.parser import HTMLParser

from ..config import DDG_RPS, MOJEEK_RPS
from ..http import HttpClient
from ..normalize import registrable_domain


def _ddg_sync(query: str, max_results: int = 10) -> list[dict[str, str]]:
    """Callable synchrone lancée dans l'executor par cached_search."""
    from ddgs import DDGS
    with DDGS() as ddgs:
        out: list[dict[str, str]] = []
        for r in ddgs.text(query, max_results=max_results, region="fr-fr"):
            out.append({
                "href": r.get("href") or r.get("url") or "",
                "title": r.get("title") or "",
                "body": r.get("body") or "",
                "engine": "ddg",
            })
        return out


async def _mojeek_async(query: str, http: HttpClient,
                         max_results: int = 10) -> list[dict[str, str]]:
    """Scrape la page de résultats Mojeek. Aucun compte requis.

    On extrait les hrefs externes (hors mojeek.com) présents dans la
    page. Tolérant au changement de classes CSS : fallback sur un scan
    générique des `<a>`.
    """
    url = f"https://www.mojeek.com/search?q={quote_plus(query)}"
    try:
        resp = await http.get(url, check_robots=False)
    except Exception:
        return []
    if not resp.ok or not resp.body:
        return []
    try:
        parser = HTMLParser(resp.text)
    except Exception:
        return []
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    # Mojeek historiquement : <a class="ob">
    for sel in ("a.ob", "a.title", "a[href^='http']"):
        try:
            nodes = parser.css(sel)
        except Exception:
            nodes = []
        for a in nodes:
            href = (a.attributes.get("href") or "").strip()
            if not href.startswith(("http://", "https://")):
                continue
            dom = registrable_domain(href)
            if dom == "mojeek.com" or href in seen:
                continue
            seen.add(href)
            out.append({
                "href": href,
                "title": (a.text(strip=True) or "")[:200],
                "body": "",
                "engine": "mojeek",
            })
            if len(out) >= max_results:
                return out
        if out:
            return out
    return out


async def search_with_fallback(
    query: str, http: HttpClient,
) -> list[dict[str, str]]:
    """DDG en premier, Mojeek en repli sur DDG error.

    Propage l'exception si les DEUX moteurs échouent — pipeline
    la traduira en FAILED. Le cache sérialise le résultat par engine.
    """
    from ddgs.exceptions import DDGSException, TimeoutException
    try:
        return await http.cached_search(
            "ddg", query, lambda: _ddg_sync(query), rps=DDG_RPS,
        )
    except (DDGSException, TimeoutException):
        # Fallback silencieux, seul le résultat compte.
        async def _do_mojeek() -> list[dict[str, str]]:
            return await _mojeek_async(query, http)
        return await http.cached_search(
            "mojeek", query, _do_mojeek, rps=MOJEEK_RPS,
        )
