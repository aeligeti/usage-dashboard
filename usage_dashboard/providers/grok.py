"""Grok Build subscription usage from the local CLI login."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

from usage_dashboard.http_util import HttpStatusError, request_json
from usage_dashboard.model import ProviderStatus, Window, parse_time, utcnow

BILLING_URL = "https://cli-chat-proxy.grok.com/v1/billing?format=credits"
SETTINGS_URL = "https://cli-chat-proxy.grok.com/v1/settings"


def auth_path() -> Path:
    root = os.environ.get("GROK_HOME") or str(Path.home() / ".grok")
    return Path(root) / "auth.json"


def select_entry(auth: dict, now: datetime | None = None) -> dict | None:
    current = now or utcnow()
    fallback = None
    for key, entry in auth.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("key"), str):
            continue
        expires = parse_time(entry.get("expires_at"))
        if expires is not None and expires <= current:
            continue
        if "auth.x.ai" in str(key):
            return entry
        fallback = fallback or entry
    return fallback


def parse_billing(payload: dict, *, now: datetime | None = None) -> tuple[list[Window], list[str]]:
    config = payload.get("config") if isinstance(payload.get("config"), dict) else payload
    if not isinstance(config, dict):
        return [], ["Billing response had no config."]
    used = config.get("creditUsagePercent")
    used_percent = float(used) if isinstance(used, (int, float)) else None
    period = config.get("currentPeriod") if isinstance(config.get("currentPeriod"), dict) else {}
    reset = period.get("end") or config.get("billingPeriodEnd")
    period_type = str(period.get("type") or "")
    if "WEEK" in period_type:
        label = "Weekly"
    elif "MONTH" in period_type:
        label = "Monthly"
    else:
        label = "Included"
    windows = [
        Window.build(
            label,
            used_percent=used_percent,
            resets_at=reset if isinstance(reset, str) else None,
            now=now,
            detail="Subscription pool shared by Grok Build and Grok chat.",
        )
    ]
    notes: list[str] = []
    products = []
    for item in config.get("productUsage") or []:
        if not isinstance(item, dict):
            continue
        name = item.get("product")
        percent = item.get("usagePercent")
        if name and isinstance(percent, (int, float)):
            products.append(f"{_product_name(str(name))} {format(float(percent), 'g')}%")
    if products:
        notes.append("Share of this pool: " + ", ".join(products) + ".")
    prepaid = config.get("prepaidBalance")
    if isinstance(prepaid, dict) and isinstance(prepaid.get("val"), (int, float)) and prepaid["val"]:
        notes.append(f"Prepaid balance ${_cents(prepaid['val']):.2f}.")
    on_demand_cap = config.get("onDemandCap")
    on_demand_used = config.get("onDemandUsed")
    if isinstance(on_demand_cap, dict) and isinstance(on_demand_cap.get("val"), (int, float)) and on_demand_cap["val"] > 0:
        cap = _cents(on_demand_cap["val"])
        used_dollars = _cents(on_demand_used.get("val", 0)) if isinstance(on_demand_used, dict) else 0
        notes.append(f"On-demand ${used_dollars:.2f} of ${cap:.2f}.")
    return windows, notes


def _product_name(raw: str) -> str:
    names = {
        "GrokBuild": "Grok Build",
        "GrokChat": "Grok chat",
    }
    return names.get(raw, raw)


def _cents(value: float) -> float:
    return float(value) / 100.0


def _headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "x-xai-token-auth": "xai-grok-cli",
        "Accept": "application/json",
        "User-Agent": "usage-dashboard",
    }


def fetch(now: datetime | None = None) -> ProviderStatus:
    status = ProviderStatus(id="grok", name="Grok", ok=False, source=str(auth_path()))
    path = auth_path()
    if not path.is_file():
        status.error = "No Grok login found. Run `grok login`."
        return status
    try:
        auth = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        status.error = "Could not read ~/.grok/auth.json."
        return status
    entry = select_entry(auth, now)
    if entry is None:
        status.error = "Grok login expired. Run `grok login`."
        return status
    status.account = entry.get("email") if isinstance(entry.get("email"), str) else None
    token = entry["key"]
    try:
        _status, billing = request_json(BILLING_URL, headers=_headers(token))
        plan = _plan(token)
    except HttpStatusError as exc:
        if exc.status in {401, 403}:
            status.error = "Grok login expired. Run `grok login`."
        else:
            status.error = str(exc)
        return status
    if not isinstance(billing, dict):
        status.error = "Grok billing response was empty."
        return status
    windows, notes = parse_billing(billing, now=now)
    status.ok = True
    status.plan = plan
    status.windows = windows
    status.notes = notes
    status.error = None
    return status


def _plan(token: str) -> str | None:
    try:
        _status, settings = request_json(SETTINGS_URL, headers=_headers(token), timeout=8)
    except HttpStatusError:
        return None
    if isinstance(settings, dict) and isinstance(settings.get("subscription_tier_display"), str):
        return settings["subscription_tier_display"]
    return None
