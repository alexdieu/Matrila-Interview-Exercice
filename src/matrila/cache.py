"""Cache disque, SQLite, non négociable.

Tout appel réseau passe ici. Clé = (méthode, URL normalisée, body).
TTL infini : la vérité de terrain d'un run donné est le contenu du cache.
Rejouable hors ligne (voir CLI `export-cache`).
"""
from __future__ import annotations

import hashlib
import sqlite3
import threading
import time
from pathlib import Path
from typing import Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .config import CACHE_DIR

_SCHEMA = """
CREATE TABLE IF NOT EXISTS http_cache (
    key TEXT PRIMARY KEY,
    method TEXT NOT NULL,
    url TEXT NOT NULL,
    status INTEGER NOT NULL,
    headers TEXT NOT NULL,
    body BLOB NOT NULL,
    inserted_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS dns_cache (
    host TEXT PRIMARY KEY,
    resolves INTEGER NOT NULL,
    checked_at REAL NOT NULL
);
"""


def normalize_url(url: str) -> str:
    """Tri stable des query params, casse basse du host, sans fragment.

    Deux URLs sémantiquement identiques doivent donner la même clé.
    """
    parts = urlsplit(url)
    scheme = parts.scheme.lower() or "http"
    netloc = parts.netloc.lower()
    query = urlencode(sorted(parse_qsl(parts.query, keep_blank_values=True)))
    return urlunsplit((scheme, netloc, parts.path, query, ""))


def cache_key(method: str, url: str, body: bytes = b"") -> str:
    h = hashlib.sha1()
    h.update(method.upper().encode())
    h.update(b"\x1f")
    h.update(normalize_url(url).encode())
    h.update(b"\x1f")
    h.update(body)
    return h.hexdigest()


class HttpCache:
    """Cache thread-safe. Simple, ~50 lignes utiles."""

    def __init__(self, path: Path | None = None) -> None:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        self.path = path or (CACHE_DIR / "http.sqlite")
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(
            self.path, check_same_thread=False, isolation_level=None
        )
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.executescript(_SCHEMA)
        # Tracking optionnel des cache hits pour produire un cache
        # réduit. Activé via `start_tracking()`, désactivé par défaut.
        self._tracked_http: set[str] | None = None
        self._tracked_dns: set[str] | None = None

    def start_tracking(self) -> None:
        self._tracked_http = set()
        self._tracked_dns = set()

    def stop_tracking(self) -> None:
        self._tracked_http = None
        self._tracked_dns = None

    def tracked_http_keys(self) -> set[str]:
        return set(self._tracked_http or ())

    def tracked_dns_hosts(self) -> set[str]:
        return set(self._tracked_dns or ())

    def get(self, method: str, url: str, body: bytes = b"") -> dict | None:
        key = cache_key(method, url, body)
        with self._lock:
            row = self._conn.execute(
                "SELECT status, headers, body FROM http_cache WHERE key = ?",
                (key,),
            ).fetchone()
        if row is None:
            return None
        if self._tracked_http is not None:
            self._tracked_http.add(key)
        status, headers, blob = row
        return {"status": status, "headers": _decode_headers(headers), "body": blob}

    def set(self, method: str, url: str, status: int,
            headers: Iterable[tuple[str, str]], body: bytes,
            request_body: bytes = b"") -> None:
        key = cache_key(method, url, request_body)
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO http_cache "
                "(key, method, url, status, headers, body, inserted_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (key, method.upper(), normalize_url(url),
                 int(status), _encode_headers(headers), body, time.time()),
            )

    def get_dns(self, host: str) -> bool | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT resolves FROM dns_cache WHERE host = ?", (host,)
            ).fetchone()
        if row is None:
            return None
        if self._tracked_dns is not None:
            self._tracked_dns.add(host)
        return bool(row[0])

    def set_dns(self, host: str, resolves: bool) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO dns_cache "
                "(host, resolves, checked_at) VALUES (?, ?, ?)",
                (host, 1 if resolves else 0, time.time()),
            )

    def copy_subset(
        self, dest_path: Path,
        http_keys: set[str], dns_hosts: set[str],
    ) -> tuple[int, int]:
        """Copie un sous-ensemble d'entrées vers un nouveau fichier
        SQLite. Retourne (n_http, n_dns) copiés."""
        if dest_path.exists():
            dest_path.unlink()
        dest = HttpCache(dest_path)
        n_http = n_dns = 0
        with self._lock:
            for key in sorted(http_keys):
                row = self._conn.execute(
                    "SELECT method, url, status, headers, body, inserted_at "
                    "FROM http_cache WHERE key = ?", (key,),
                ).fetchone()
                if row is None:
                    continue
                method, url, status, headers, body, inserted_at = row
                with dest._lock:
                    dest._conn.execute(
                        "INSERT OR REPLACE INTO http_cache "
                        "(key, method, url, status, headers, body, "
                        "inserted_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (key, method, url, status, headers, body, inserted_at),
                    )
                n_http += 1
            for host in sorted(dns_hosts):
                row = self._conn.execute(
                    "SELECT resolves, checked_at FROM dns_cache "
                    "WHERE host = ?", (host,),
                ).fetchone()
                if row is None:
                    continue
                with dest._lock:
                    dest._conn.execute(
                        "INSERT OR REPLACE INTO dns_cache "
                        "(host, resolves, checked_at) VALUES (?, ?, ?)",
                        (host, int(row[0]), row[1]),
                    )
                n_dns += 1
        dest.close()
        return n_http, n_dns

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def _encode_headers(items: Iterable[tuple[str, str]]) -> str:
    # Tri stable pour déterminisme.
    kv = sorted((k.lower(), v) for k, v in items)
    return "\n".join(f"{k}\t{v}" for k, v in kv)


def _decode_headers(blob: str) -> list[tuple[str, str]]:
    if not blob:
        return []
    out: list[tuple[str, str]] = []
    for line in blob.split("\n"):
        if "\t" in line:
            k, _, v = line.partition("\t")
            out.append((k, v))
    return out
