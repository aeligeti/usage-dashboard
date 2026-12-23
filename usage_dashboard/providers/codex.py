"""Codex subscription usage from the local CLI login."""

from __future__ import annotations

import base64
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from usage_dashboard.http_util import HttpStatusError, request_json
from usage_dashboard.model import ProviderStatus, Window, utcnow

USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
TOKEN_URL = "https://auth.openai.com/oauth/token"
OAUTH_CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"


def auth_path() -> Path:
    root = os.environ.get("CODEX_HOME") or str(Path.home() / ".codex")
    return Path(root) / "auth.json"


def _jwt_payload(token: str) -> dict:
    parts = token.split(".")
    if len(parts) < 2:
        return {}
    payload = parts[1]
    payload += "=" * ((4 - len(payload) % 4) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(payload))
    except (json.JSONDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _account_id(tokens: dict) -> str | None:
    explicit = tokens.get("account_id")
    if isinstance(explicit, str) and explicit:
        return explicit
    for key in ("id_token", "access_token"):
        raw = tokens.get(key)
        if not isinstance(raw, str):
            continue
        claims = _jwt_payload(raw)
        auth = claims.get("https://api.openai.com/auth")
        if isinstance(auth, dict) and isinstance(auth.get("chatgpt_account_id"), str):
            return auth["chatgpt_account_id"]
        if isinstance(claims.get("chatgpt_account_id"), str):
            return claims["chatgpt_account_id"]
    return None


def _access_token(tokens: dict, now: float | None = None) -> str:
    access = tokens.get("access_token")
    refresh = tokens.get("refresh_token")
    if not isinstance(access, str) or not access:
        raise HttpStatusError(401, "Codex auth.json has no access token.")
    current = time.time() if now is None else now
    exp = _jwt_payload(access).get("exp")
    if isinstance(exp, (int, float)) and current < float(exp) - 60:
        return access
    if not isinstance(refresh, str) or not refresh:
        return access
    _status, refreshed = request_json(
        TOKEN_URL,
        method="POST",
        form={
            "client_id": OAUTH_CLIENT_ID,
            "grant_type": "refresh_token",
            "refresh_token": refresh,
        },
    )
    if isinstance(refreshed, dict) and isinstance(refreshed.get("access_token"), str):
        return refreshed["access_token"]
    return access


def _window_label(limit_seconds: object, fallback: str) -> str:
    if not isinstance(limit_seconds, (int, float)):
        return fallback
    if limit_seconds <= 6 * 3600:
        return "5-hour"
    if limit_seconds >= 6 * 86400:
        return "Weekly"
    hours = int(limit_seconds // 3600)
    return f"{hours}h" if hours else fallback


def parse_usage(payload: dict, now: datetime | None = None) -> ProviderStatus:
    status = ProviderStatus(
        id="codex",
        name="Codex",
        ok=True,
        account=payload.get("email") if isinstance(payload.get("email"), str) else None,
        plan=_plan_name(payload.get("plan_type")),
        source=str(auth_path()),
    )
    rate = payload.get("rate_limit") if isinstance(payload.get("rate_limit"), dict) else {}
    windows: list[Window] = []
    primary = rate.get("primary_window")
    secondary = rate.get("secondary_window")
    if isinstance(primary, dict):
        windows.append(_rate_window(primary, "Session", now))
    if isinstance(secondary, dict):
        windows.append(_rate_window(secondary, "Weekly", now))
    for extra in payload.get("additional_rate_limits") or []:
        if not isinstance(extra, dict):
            continue
        extra_rate = extra.get("rate_limit")
        if not isinstance(extra_rate, dict):
            continue
        slug = extra.get("normal_model_slug") or extra.get("limit_name") or "Extra"
        label = _pretty_limit(str(slug))
        extra_primary = extra_rate.get("primary_window")
        if isinstance(extra_primary, dict):
            windows.append(_rate_window(extra_primary, label, now))
    status.windows = windows
    notes: list[str] = []
    if rate.get("limit_reached") is True:
        notes.append("The main usage limit is reached.")
    credits = payload.get("credits")
    if isinstance(credits, dict):
        balance = credits.get("balance")
        if balance not in (None, "", "0", 0):
            notes.append(f"Credit balance {balance}.")
        elif credits.get("has_credits") is False:
            notes.append("No extra credits on the account.")
    resets = payload.get("rate_limit_reset_credits")
    if isinstance(resets, dict) and isinstance(resets.get("available_count"), int):
        count = resets["available_count"]
        notes.append(f"{count} usage-limit reset{'s' if count != 1 else ''} available.")
    status.notes = notes
    if not windows:
        status.ok = False
        status.error = "Codex usage response had no rate-limit windows."
    return status


def _pretty_limit(slug: str) -> str:
    if "luna" in slug or slug == "gpt-reserve":
        return "Luna reserve"
    return slug.replace("-", " ")


def _plan_name(plan: object) -> str | None:
    if not isinstance(plan, str) or not plan:
        return None
    return plan[:1].upper() + plan[1:]


def _rate_window(window: dict, fallback: str, now: datetime | None) -> Window:
    label = _window_label(window.get("limit_window_seconds"), fallback)
    if fallback == "Luna reserve":
        label = f"Luna reserve · {label}"
    used = window.get("used_percent")
    used_percent = float(used) if isinstance(used, (int, float)) else None
    reset_at = window.get("reset_at")
    resets_at = None
    reset_in = window.get("reset_after_seconds")
    reset_in_seconds = int(reset_in) if isinstance(reset_in, (int, float)) else None
    if isinstance(reset_at, (int, float)):
        resets_at = datetime.fromtimestamp(float(reset_at), timezone.utc)
    return Window.build(
        label,
        used_percent=used_percent,
        resets_at=resets_at,
        reset_in_seconds=reset_in_seconds,
        now=now,
    )


def fetch(now: datetime | None = None) -> ProviderStatus:
    status = ProviderStatus(id="codex", name="Codex", ok=False, source=str(auth_path()))
    path = auth_path()
    if not path.is_file():
        status.error = "No Codex login found. Run `codex login`."
        return status
    try:
        auth = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        status.error = "Could not read ~/.codex/auth.json."
        return status
    tokens = auth.get("tokens") if isinstance(auth, dict) else None
    if not isinstance(tokens, dict):
        status.error = "Codex auth.json has no tokens. Run `codex login`."
        return status
    try:
        access = _access_token(tokens)
    except HttpStatusError as exc:
        status.error = "Codex login expired. Run `codex login`." if exc.status in {401, 403} else str(exc)
        return status
    account = _account_id(tokens)
    headers = {
        "Authorization": f"Bearer {access}",
        "Accept": "application/json",
        "User-Agent": "codex-cli",
    }
    if account:
        headers["ChatGPT-Account-Id"] = account
    try:
        _status, payload = request_json(USAGE_URL, headers=headers)
    except HttpStatusError as exc:
        if exc.status in {401, 403}:
            status.error = "Codex login expired. Run `codex login`."
        else:
            status.error = str(exc)
        return status
    if not isinstance(payload, dict):
        status.error = "Codex usage response was empty."
        return status
    parsed = parse_usage(payload, now)
    parsed.source = str(path)
    return parsed
