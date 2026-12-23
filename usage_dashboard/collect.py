"""Fetch Grok, Codex, and Antigravity usage together."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from threading import Lock, Thread

from usage_dashboard.model import ProviderStatus, Snapshot, isoformat, utcnow
from usage_dashboard.providers.antigravity import fetch as fetch_antigravity
from usage_dashboard.providers.codex import fetch as fetch_codex
from usage_dashboard.providers.grok import fetch as fetch_grok

_FETCHERS = (
    ("grok", fetch_grok),
    ("codex", fetch_codex),
    ("antigravity", fetch_antigravity),
)
_CACHE_SECONDS = 20
_lock = Lock()
_cache: tuple[float, Snapshot] | None = None
_refreshing = False


def _failed(provider_id: str, name: str, message: str) -> ProviderStatus:
    return ProviderStatus(id=provider_id, name=name, ok=False, error=message)


def fetch_snapshot() -> Snapshot:
    names = {"grok": "Grok", "codex": "Codex", "antigravity": "Antigravity"}
    results: dict[str, ProviderStatus] = {}
    with ThreadPoolExecutor(max_workers=len(_FETCHERS)) as pool:
        futures = {pool.submit(func): provider_id for provider_id, func in _FETCHERS}
        for future, provider_id in futures.items():
            try:
                results[provider_id] = future.result()
            except Exception as exc:  # a provider bug should not blank the other cards
                results[provider_id] = _failed(provider_id, names[provider_id], str(exc) or exc.__class__.__name__)
    return Snapshot(
        fetched_at=isoformat(utcnow()) or "",
        providers=[results[provider_id] for provider_id, _func in _FETCHERS],
    )


def _refresh_in_background() -> None:
    global _cache, _refreshing
    try:
        snapshot = fetch_snapshot()
        with _lock:
            _cache = (time.monotonic(), snapshot)
    finally:
        with _lock:
            _refreshing = False


def collect(force: bool = False) -> Snapshot:
    global _cache, _refreshing
    now = time.monotonic()
    with _lock:
        if not force and _cache is not None:
            age = now - _cache[0]
            if age >= _CACHE_SECONDS and not _refreshing:
                _refreshing = True
                Thread(target=_refresh_in_background, daemon=True).start()
            return _cache[1]
    snapshot = fetch_snapshot()
    with _lock:
        _cache = (time.monotonic(), snapshot)
    return snapshot
