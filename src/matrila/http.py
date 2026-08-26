"""Client HTTP async. Cache-first, rate-limit par domaine, robots.txt.

Passer par ce client est obligatoire pour tout appel réseau du pipeline :
c'est ici qu'on garantit la reproductibilité hors ligne et la politesse
envers les serveurs.
"""
from __future__ import annotations

import asyncio
import json
import random
import socket
import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from .cache import HttpCache
from .config import (
    BACKOFF_FACTOR,
    BACKOFF_INITIAL_S,
    BACKOFF_MAX_S,
    DEFAULT_PER_DOMAIN_RPS,
    HTTP_CONCURRENCY,
    HTTP_TIMEOUT_S,
    USER_AGENT,
)
from .normalize import registrable_domain

# Codes à retenter, jamais mis en cache.
RETRIABLE_STATUS = frozenset({202, 429, 502, 503, 504})
# Sentinelle : robots.txt a interdit l'URL. Mis en cache.
ROBOTS_BLOCKED_STATUS = 999


@dataclass(frozen=True)
class Response:
    status: int
    headers: dict[str, str]
    body: bytes
    url: str
    from_cache: bool = False

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 400

    @property
    def text(self) -> str:
        # Encoding réel géré par le vérificateur (chardet-like) au besoin.
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.body)


class _DomainLimiter:
    """Espacement minimal entre deux appels sur un même domaine."""

    def __init__(self, rps: float) -> None:
        self._min_interval = 1.0 / rps if rps > 0 else 0.0
        self._last: float = 0.0
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            wait = self._last + self._min_interval - now
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()


class HttpClient:
    """Client HTTP async partagé par tout le pipeline."""

    def __init__(
        self,
        cache: HttpCache | None = None,
        *,
        respect_robots: bool = True,
        seed: int = 42,
        per_domain_rps: dict[str, float] | None = None,
        default_rps: float = DEFAULT_PER_DOMAIN_RPS,
    ) -> None:
        self._cache = cache or HttpCache()
        self._respect_robots = respect_robots
        self._per_domain_rps = per_domain_rps or {}
        self._default_rps = default_rps
        self._limiters: dict[str, _DomainLimiter] = {}
        self._robots: dict[str, RobotFileParser | None] = {}
        self._robots_lock = asyncio.Lock()
        self._semaphore = asyncio.Semaphore(HTTP_CONCURRENCY)
        self._rng = random.Random(seed)
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(HTTP_TIMEOUT_S),
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
        )

    async def close(self) -> None:
        await self._client.aclose()
        self._cache.close()

    async def __aenter__(self) -> "HttpClient":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    # --- API publique ------------------------------------------------------

    async def get(
        self,
        url: str,
        *,
        check_robots: bool | None = None,
        max_retries: int = 4,
    ) -> Response:
        return await self._request(
            "GET", url, None,
            check_robots=check_robots, max_retries=max_retries,
        )

    async def cached_search(
        self,
        engine: str,
        query: str,
        fn: Callable[[], Any],
        *,
        rps: float = 0.4,
    ) -> list[dict[str, Any]]:
        """Cache le résultat d'une recherche externe (DuckDuckGo, Mojeek).

        `fn` accepte deux formes : synchrone (exécutée dans executor)
        ou coroutine (awaitée directement). Rate-limit par engine sur
        `_DomainLimiter` clé `__search__{engine}`. Sur cache hit, aucun
        sleep. Exceptions propagées au caller pour distinguer 'aucun
        résultat' (list vide mise en cache) de 'recherche cassée' (à
        traiter en FAILED ou en fallback vers un autre engine).
        """
        method = f"SEARCH:{engine.upper()}"
        url = f"search://{engine}/{query}"
        cached = self._cache.get(method, url)
        if cached is not None:
            return json.loads(cached["body"]) if cached["body"] else []
        # Appel réel : rate-limit propre à cet engine.
        limiter_key = f"__search__{engine}"
        if limiter_key not in self._limiters:
            self._limiters[limiter_key] = _DomainLimiter(rps)
        await self._limiters[limiter_key].acquire()
        if asyncio.iscoroutinefunction(fn):
            results = await fn()
        else:
            loop = asyncio.get_running_loop()
            results = await loop.run_in_executor(None, fn)
        body = json.dumps(results).encode()
        self._cache.set(method, url, 200, [], body)
        return results

    async def resolve_dns(self, host: str) -> bool:
        """True si l'hôte résout, False sinon. Cache disque (dns_cache).

        Pas de rate-limit ni de robots — c'est un lookup système. Utilisé
        pour la première passe de filtrage des candidats (moins chère
        qu'un GET).
        """
        host = (host or "").strip().lower()
        if not host:
            return False
        cached = self._cache.get_dns(host)
        if cached is not None:
            return cached
        loop = asyncio.get_running_loop()
        try:
            # Timeout dur pour éviter de bloquer un executor thread sur
            # un DNS lent (certains domaines expirés donnent 30s+).
            await asyncio.wait_for(
                loop.getaddrinfo(host, None, proto=socket.IPPROTO_TCP),
                timeout=3.0,
            )
            ok = True
        except (socket.gaierror, OSError, asyncio.TimeoutError):
            ok = False
        self._cache.set_dns(host, ok)
        return ok

    async def post_json(
        self,
        url: str,
        payload: Any,
        *,
        check_robots: bool | None = None,
        max_retries: int = 4,
    ) -> Response:
        # Body sérialisé de façon stable pour que la clé de cache le soit aussi.
        body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        return await self._request(
            "POST", url, body,
            check_robots=check_robots, max_retries=max_retries,
            content_type="application/json",
        )

    async def post_form(
        self,
        url: str,
        form: dict[str, str],
        *,
        check_robots: bool | None = None,
        max_retries: int = 4,
    ) -> Response:
        from urllib.parse import urlencode
        # Tri stable pour clé de cache reproductible.
        body = urlencode(sorted(form.items())).encode()
        return await self._request(
            "POST", url, body,
            check_robots=check_robots, max_retries=max_retries,
            content_type="application/x-www-form-urlencoded",
        )

    # --- Cœur --------------------------------------------------------------

    async def _request(
        self,
        method: str,
        url: str,
        body: bytes | None,
        *,
        check_robots: bool | None,
        max_retries: int,
        content_type: str | None = None,
    ) -> Response:
        cached = self._cache.get(method, url, body or b"")
        if cached is not None:
            return Response(
                status=cached["status"],
                headers=dict(cached["headers"]),
                body=cached["body"],
                url=url,
                from_cache=True,
            )
        do_robots = self._respect_robots if check_robots is None else check_robots
        if do_robots and not await self._robots_allows(url):
            self._cache.set(method, url, ROBOTS_BLOCKED_STATUS, [], b"", body or b"")
            return Response(status=ROBOTS_BLOCKED_STATUS, headers={}, body=b"", url=url)
        return await self._fetch(method, url, body, max_retries, content_type)

    async def _fetch(
        self,
        method: str,
        url: str,
        body: bytes | None,
        max_retries: int,
        content_type: str | None,
    ) -> Response:
        limiter = self._get_limiter(url)
        backoff = BACKOFF_INITIAL_S
        last_status = 0
        last_exc: Exception | None = None
        for _ in range(max_retries):
            await limiter.acquire()
            async with self._semaphore:
                try:
                    kwargs: dict[str, Any] = {}
                    if body is not None:
                        kwargs["content"] = body
                        if content_type:
                            kwargs["headers"] = {"Content-Type": content_type}
                    r = await self._client.request(method, url, **kwargs)
                except (httpx.TimeoutException, httpx.TransportError) as e:
                    last_exc = e
                    await self._sleep_backoff(backoff)
                    backoff = min(backoff * BACKOFF_FACTOR, BACKOFF_MAX_S)
                    continue
                last_status = r.status_code
                if r.status_code in RETRIABLE_STATUS:
                    await self._sleep_backoff(backoff)
                    backoff = min(backoff * BACKOFF_FACTOR, BACKOFF_MAX_S)
                    continue
                # Succès ou échec permanent : on cache.
                resp = Response(
                    status=r.status_code,
                    headers={k.lower(): v for k, v in r.headers.items()},
                    body=r.content,
                    url=str(r.url),
                )
                self._cache.set(
                    method, url, r.status_code,
                    r.headers.items(), r.content, body or b"",
                )
                return resp
        # Retries épuisés : réponse synthétique, non cachée.
        body_bytes = str(last_exc).encode() if last_exc else b"retry_exhausted"
        return Response(
            status=last_status or 599,
            headers={},
            body=body_bytes,
            url=url,
        )

    async def _sleep_backoff(self, base: float) -> None:
        jitter = self._rng.uniform(0.5, 1.5)
        await asyncio.sleep(min(base * jitter, BACKOFF_MAX_S))

    def _get_limiter(self, url: str) -> _DomainLimiter:
        d = _domain_key(url)
        if d not in self._limiters:
            rps = self._per_domain_rps.get(d, self._default_rps)
            self._limiters[d] = _DomainLimiter(rps)
        return self._limiters[d]

    async def _robots_allows(self, url: str) -> bool:
        parts = urlsplit(url)
        if not parts.scheme.startswith("http"):
            return True
        key = f"{parts.scheme}://{parts.netloc}"
        async with self._robots_lock:
            if key not in self._robots:
                self._robots[key] = await self._load_robots(key)
        rp = self._robots[key]
        if rp is None:
            return True
        return rp.can_fetch(USER_AGENT, url)

    async def _load_robots(self, base: str) -> RobotFileParser | None:
        # Éviter la boucle infinie : jamais de robots-check sur robots.txt.
        resp = await self._request(
            "GET", f"{base}/robots.txt", None,
            check_robots=False, max_retries=1,
        )
        if not resp.ok or not resp.body:
            return None
        rp = RobotFileParser()
        try:
            rp.parse(resp.text.splitlines())
        except Exception:
            return None
        return rp


def _domain_key(url: str) -> str:
    # Netloc (host+port) plutôt que domaine enregistrable : deux
    # sous-domaines distincts (api.foo.com vs www.foo.com) doivent
    # pouvoir être rate-limités indépendamment.
    return urlsplit(url).netloc.lower() or registrable_domain(url) or url
