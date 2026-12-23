"""Pick an Antigravity model and an output cap that stay inside the remaining quota.

Antigravity reports a remaining fraction per model, not a token budget. Models that
share a fraction and a reset time share one pool. Two percent of each pool is held
back. While more than half of the spendable pool remains, a "token max" reply may
use the model's own output ceiling. Below that, the ceiling shrinks in proportion
to what is left.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from threading import Lock, Thread

from usage_dashboard.http_util import HttpStatusError, request_json
from usage_dashboard.providers import antigravity as ag

RESERVE = 0.02
HEADROOM_FOR_FULL_OUTPUT = 0.5
SHORT_OUTPUT = 1024
CATALOG_URLS = (
    "https://daily-cloudcode-pa.googleapis.com/v1internal:fetchAvailableModels",
    "https://daily-cloudcode-pa.sandbox.googleapis.com/v1internal:fetchAvailableModels",
    "https://cloudcode-pa.googleapis.com/v1internal:fetchAvailableModels",
)
GENERATE_URLS = (
    "https://daily-cloudcode-pa.googleapis.com/v1internal:generateContent",
    "https://daily-cloudcode-pa.sandbox.googleapis.com/v1internal:generateContent",
    "https://cloudcode-pa.googleapis.com/v1internal:generateContent",
)
_CACHE_SECONDS = 30
_catalog_lock = Lock()
_catalog_cache: tuple[float, str, "Catalog"] | None = None
_catalog_refreshing = False
_project_cache: dict[str, str] = {}


@dataclass(frozen=True)
class Offer:
    id: str
    display_name: str
    remaining: float | None
    resets_at: str | None
    max_context: int
    max_output: int
    thinking: bool
    priority: int = 0

    @property
    def pool(self) -> str:
        remaining = None if self.remaining is None else round(self.remaining, 3)
        return f"{self.resets_at or 'none'}|{remaining}"


@dataclass(frozen=True)
class Decision:
    ok: bool
    model_id: str | None
    display_name: str
    max_output: int
    remaining: float | None
    reason: str

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "model_id": self.model_id,
            "display_name": self.display_name,
            "max_output": self.max_output,
            "remaining_percent": None if self.remaining is None else round(self.remaining * 100, 2),
            "reason": self.reason,
        }


@dataclass(frozen=True)
class Catalog:
    offers: tuple[Offer, ...]
    project: str


def _slug(text: str) -> str:
    return "".join(ch if ch.isalnum() else "-" for ch in text.lower()).strip("-")


def offers_from_catalog(payload: dict) -> list[Offer]:
    models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(models, dict):
        return []
    recommended = _agent_model_ids(payload)
    allowed = set(recommended) if recommended else None
    offers_by_name: dict[str, Offer] = {}
    offers: list[Offer] = []
    for model_id, info in sorted(models.items()):
        if not isinstance(model_id, str) or not isinstance(info, dict) or info.get("isInternal"):
            continue
        display = info.get("displayName") if isinstance(info.get("displayName"), str) and info.get("displayName").strip() else None
        is_extra_recommended = bool(info.get("recommended")) and display is not None
        if allowed is not None and model_id not in allowed and not is_extra_recommended:
            continue
        quota = info.get("quotaInfo") if isinstance(info.get("quotaInfo"), dict) else {}
        remaining = _fraction(quota.get("remainingFraction"))
        reset = quota.get("resetTime") if isinstance(quota.get("resetTime"), str) else None
        context = _positive_int(info.get("maxTokens")) or 32_000
        output = _positive_int(info.get("maxOutputTokens")) or min(8_192, context)
        name = display or model_id
        priority = recommended.index(model_id) if model_id in recommended else len(recommended)
        offer = Offer(
            id=model_id,
            display_name=name,
            remaining=remaining,
            resets_at=reset,
            max_context=context,
            max_output=output,
            thinking=bool(info.get("supportsThinking")),
            priority=priority,
        )
        if allowed is not None and model_id not in allowed:
            previous = offers_by_name.get(name)
            if previous is not None:
                if _slug(model_id) == _slug(name) and _slug(previous.id) != _slug(name):
                    offers[offers.index(previous)] = offer
                    offers_by_name[name] = offer
                continue
            offers_by_name[name] = offer
        offers.append(offer)
    offers.sort(key=lambda offer: (offer.priority, -(offer.remaining or -1)))
    return offers


def _agent_model_ids(payload: dict) -> list[str]:
    found: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            ids = node.get("modelIds")
            if isinstance(ids, list):
                for item in ids:
                    if isinstance(item, str) and item not in found:
                        found.append(item)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(payload.get("agentModelSorts"))
    return found


def output_allowance(offer: Offer, *, fill: bool, reserve: float = RESERVE) -> int:
    if offer.remaining is None or offer.max_output <= 0 or offer.remaining <= reserve:
        return 0
    headroom = (offer.remaining - reserve) / (1 - reserve)
    ceiling = offer.max_output if fill else min(SHORT_OUTPUT, offer.max_output)
    if headroom >= HEADROOM_FOR_FULL_OUTPUT:
        return ceiling
    return max(1, int(ceiling * (headroom / HEADROOM_FOR_FULL_OUTPUT)))


def route(offers: list[Offer], *, model: str = "auto", fill: bool = False) -> Decision:
    if model and model != "auto":
        chosen = next((offer for offer in offers if offer.id == model), None)
        if chosen is None:
            return Decision(False, None, model, 0, None, "That model is not in the Antigravity catalog.")
        return _decision(chosen, fill=fill, pinned=True)
    usable = [offer for offer in offers if output_allowance(offer, fill=fill) > 0]
    if not usable:
        return Decision(False, None, "", 0, None, "Every model is inside the 2% reserve.")
    chosen = max(usable, key=lambda offer: _rank(offer, fill=fill))
    return _decision(chosen, fill=fill, pinned=False)


def trim_messages(messages: list[dict], *, max_context: int, output_tokens: int) -> list[dict]:
    """Keep the newest turns that fit in the context window beside the reserved output."""
    budget = max(256, max_context - output_tokens - 256)
    kept: list[dict] = []
    used = 0
    for message in reversed(messages):
        content = str(message.get("content") or "")
        cost = estimate_tokens(content) + 4
        if kept and used + cost > budget:
            break
        if not kept and cost > budget:
            content = content[-budget * 4 :]
            message = {**message, "content": content}
            cost = estimate_tokens(content) + 4
        kept.append({**message, "content": content} if message.get("content") != content else message)
        used += cost
    kept.reverse()
    return kept


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def _fetch_catalog(account_key: str) -> Catalog:
    from usage_dashboard.google_login import access_token

    token = access_token()
    headers = _headers(token)
    with _catalog_lock:
        project = _project_cache.get(account_key)
    if not project:
        project = _project_id(headers)
        with _catalog_lock:
            _project_cache[account_key] = project
    errors: list[str] = []
    for url in CATALOG_URLS:
        try:
            _status, payload = request_json(url, method="POST", headers=headers, body={"project": project}, timeout=30)
        except HttpStatusError as exc:
            errors.append(str(exc))
            if exc.status in {401, 403, 404}:
                with _catalog_lock:
                    _project_cache.pop(account_key, None)
            continue
        offers = offers_from_catalog(payload if isinstance(payload, dict) else {})
        if offers:
            return Catalog(tuple(offers), project)
    raise HttpStatusError(502, errors[-1] if errors else "Antigravity returned no models.")


def _refresh_catalog_bg(account_key: str) -> None:
    global _catalog_cache, _catalog_refreshing
    try:
        catalog = _fetch_catalog(account_key)
        with _catalog_lock:
            _catalog_cache = (time.time(), account_key, catalog)
    except Exception:
        pass
    finally:
        with _catalog_lock:
            _catalog_refreshing = False


def load_catalog(force: bool = False) -> Catalog:
    global _catalog_cache, _catalog_refreshing
    now = time.time()
    from usage_dashboard.google_login import selected_credentials

    account_key = selected_credentials()[0]
    with _catalog_lock:
        if not force and _catalog_cache and _catalog_cache[1] == account_key:
            age = now - _catalog_cache[0]
            if age >= _CACHE_SECONDS and not _catalog_refreshing:
                _catalog_refreshing = True
                Thread(target=_refresh_catalog_bg, args=(account_key,), daemon=True).start()
            return _catalog_cache[2]
    catalog = _fetch_catalog(account_key)
    with _catalog_lock:
        _catalog_cache = (time.time(), account_key, catalog)
    return catalog


def invalidate_catalog() -> None:
    global _catalog_cache
    with _catalog_lock:
        _catalog_cache = None


def ask(
    messages: list[dict],
    *,
    model: str = "auto",
    fill: bool = False,
    output_cap: int | None = None,
) -> dict:
    catalog = load_catalog()
    decision = route(list(catalog.offers), model=model, fill=fill)
    if not decision.ok or not decision.model_id:
        raise HttpStatusError(409, decision.reason)
    cap = decision.max_output
    if isinstance(output_cap, int) and not isinstance(output_cap, bool) and 0 < output_cap < cap:
        cap = output_cap
    offer = next(item for item in catalog.offers if item.id == decision.model_id)
    trimmed = trim_messages(messages, max_context=offer.max_context, output_tokens=cap)
    if not trimmed:
        raise HttpStatusError(400, "Write a message first.")
    from usage_dashboard.google_login import access_token

    token = access_token()
    text, usage = _generate(token, catalog.project, offer.id, trimmed, cap)
    invalidate_catalog()
    reported = decision.to_dict()
    reported["max_output"] = cap
    return {
        "decision": reported,
        "text": text,
        "usage": usage,
        "dropped_messages": max(0, len(messages) - len(trimmed)),
    }


def snapshot() -> dict:
    catalog = load_catalog()
    pools: dict[str, dict] = {}
    models = []
    for offer in catalog.offers:
        short = output_allowance(offer, fill=False)
        full = output_allowance(offer, fill=True)
        pool = pools.setdefault(
            offer.pool,
            {
                "id": offer.pool,
                "remaining_percent": None if offer.remaining is None else round(offer.remaining * 100, 2),
                "resets_at": offer.resets_at,
                "models": [],
            },
        )
        pool["models"].append(offer.display_name)
        models.append(
            {
                "id": offer.id,
                "display_name": offer.display_name,
                "remaining_percent": None if offer.remaining is None else round(offer.remaining * 100, 2),
                "max_output": offer.max_output,
                "max_context": offer.max_context,
                "thinking": offer.thinking,
                "allowance_short": short,
                "allowance_fill": full,
                "pool": offer.pool,
            }
        )
    return {
        "reserve_percent": RESERVE * 100,
        "models": models,
        "pools": list(pools.values()),
        "auto_short": route(list(catalog.offers), fill=False).to_dict(),
        "auto_fill": route(list(catalog.offers), fill=True).to_dict(),
    }


def _decision(offer: Offer, *, fill: bool, pinned: bool) -> Decision:
    cap = output_allowance(offer, fill=fill)
    if cap <= 0:
        return Decision(False, offer.id, offer.display_name, 0, offer.remaining, "Remaining budget is at the 2% reserve.")
    mode = "token max" if fill and cap == offer.max_output else f"{cap:,} output tokens"
    if pinned:
        reason = f"Pinned. This reply can use {mode}."
    else:
        reason = f"Fullest pool still open. This reply can use {mode}."
    if fill and cap < offer.max_output:
        reason = f"Budget is below half, so the reply stops at {cap:,} tokens instead of the {offer.max_output:,} model ceiling."
    return Decision(True, offer.id, offer.display_name, cap, offer.remaining, reason)


def _rank(offer: Offer, *, fill: bool) -> tuple:
    # Fullest pool first. On a tie, the larger allowed reply wins, then Antigravity's own order.
    return (offer.remaining or 0, output_allowance(offer, fill=fill), -offer.priority)


def _fraction(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number < 0:
        return None
    if number <= 1:
        return number
    return number / 100


def _positive_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return max(0, int(value))


def _headers(token: str) -> dict[str, str]:
    headers = ag._cloud_headers(token)
    headers["User-Agent"] = "antigravity/1.107.0 linux/amd64"
    return headers


def _project_id(headers: dict[str, str]) -> str:
    _status, loaded = request_json(
        ag.LOAD_URL,
        method="POST",
        headers=headers,
        body={"metadata": ag.METADATA},
        timeout=30,
    )
    if not isinstance(loaded, dict):
        raise HttpStatusError(502, "Antigravity plan response was empty.")
    project = loaded.get("cloudaicompanionProject")
    if isinstance(project, dict):
        project = project.get("id") or project.get("name")
    if not isinstance(project, str) or not project:
        raise HttpStatusError(502, "Antigravity did not return a project.")
    return project


def _generate(token: str, project: str, model: str, messages: list[dict], max_output: int) -> tuple[str, dict]:
    contents = []
    for message in messages:
        role = "model" if message.get("role") in {"assistant", "model"} else "user"
        contents.append({"role": role, "parts": [{"text": str(message.get("content") or "")}]})
    body = {
        "project": project,
        "model": model,
        "userAgent": "antigravity",
        "requestId": "budget-chat-" + uuid.uuid4().hex[:12],
        "request": {
            "contents": contents,
            "generationConfig": {"maxOutputTokens": max_output, "temperature": 0.4},
        },
    }
    headers = _headers(token)
    errors: list[str] = []
    for url in GENERATE_URLS:
        try:
            _status, payload = request_json(url, method="POST", headers=headers, body=body, timeout=180)
        except HttpStatusError as exc:
            errors.append(str(exc))
            continue
        if not isinstance(payload, dict):
            continue
        text = _reply_text(payload)
        if text:
            return text, _usage(payload)
        errors.append("The model returned an empty reply.")
    raise HttpStatusError(502, errors[-1] if errors else "The model returned an empty reply.")


def _reply_text(payload: dict) -> str:
    response = payload.get("response") if isinstance(payload.get("response"), dict) else payload
    chunks: list[str] = []
    for candidate in response.get("candidates") or []:
        if not isinstance(candidate, dict):
            continue
        content = candidate.get("content") if isinstance(candidate.get("content"), dict) else {}
        for part in content.get("parts") or []:
            if isinstance(part, dict) and part.get("thought") is not True and isinstance(part.get("text"), str):
                chunks.append(part["text"])
    return "".join(chunks).strip()


def _usage(payload: dict) -> dict:
    response = payload.get("response") if isinstance(payload.get("response"), dict) else payload
    usage = response.get("usageMetadata") if isinstance(response.get("usageMetadata"), dict) else {}
    kept = {}
    for key in ("promptTokenCount", "candidatesTokenCount", "totalTokenCount", "thoughtsTokenCount"):
        value = usage.get(key)
        if isinstance(value, int):
            kept[key] = value
    return kept
