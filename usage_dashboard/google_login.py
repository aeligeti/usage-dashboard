"""Choose which saved Google login the Antigravity and Gemini quota calls use.

The address lives in a mode-600 file on this machine. It is never printed.
A matching saved login is required; the address alone is not a credential.
The agy CLI stores its session in the OS keyring, separate from the app database.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from usage_dashboard.http_util import HttpStatusError, request_json

# Installed-app client ID published by Google in gemini-cli.
# https://github.com/google-gemini/gemini-cli/blob/main/packages/core/src/code_assist/oauth2.ts
GEMINI_CLIENT_ID = "681255809395-oo8ft2oprdrnp9e3aqf6av3hmdib135j.apps.googleusercontent.com"
# Supply the client secret through the environment to enable token refresh.
GEMINI_CLIENT_SECRET = os.environ.get("GEMINI_CLIENT_SECRET", "")
TOKEN_URL = "https://oauth2.googleapis.com/token"

MISSING_LOGIN = (
    "That Google account is not signed in on this machine. "
    "Sign in with it in the Antigravity app, the agy CLI, or Gemini, then run the dashboard again. "
    "Do not paste the address or a token into chat."
)
UNSAFE_FILE = (
    "The private account file is readable by other users. "
    "Run: chmod 600 ~/.config/usage-dashboard/google-account"
)
GEMINI_REAUTH = (
    "The saved Gemini login needs a fresh sign-in in Gemini or Antigravity. "
    "Do not paste a token into chat."
)
AGY_REAUTH = (
    "The Antigravity CLI login needs a fresh sign-in. Run agy and sign in again. "
    "Do not paste a token into chat."
)
AGY_KEYRING_SERVICE = "gemini"
AGY_KEYRING_USERNAME = "antigravity"

_gemini_cache: tuple[str, str, float] | None = None
_agy_cache: tuple[str, str, float] | None = None
_agy_client_pairs: list[tuple[str, str]] | None = None


def config_dir() -> Path:
    override = os.environ.get("USAGE_DASHBOARD_CONFIG")
    return Path(override) if override else Path.home() / ".config" / "usage-dashboard"


def account_path() -> Path:
    return config_dir() / "google-account"


def prepare_account_file() -> Path:
    directory = config_dir()
    directory.mkdir(parents=True, exist_ok=True)
    directory.chmod(0o700)
    path = account_path()
    if not path.exists():
        path.write_text("# One Google address on its own line.\n# Lines starting with # are ignored.\n")
    path.chmod(0o600)
    return path


def parse_account_text(text: str) -> str | None:
    for line in text.splitlines():
        cleaned = line.split("#", 1)[0].strip()
        if cleaned:
            return cleaned
    return None


def read_private_email() -> str | None:
    path = account_path()
    if not path.is_file():
        return None
    if path.stat().st_mode & 0o077:
        raise PermissionError(path)
    return parse_account_text(path.read_text())


def choose_login(
    wanted: str | None,
    ide_email: str | None,
    gemini_email: str | None,
    agy_email: str | None = None,
) -> str:
    """Pick a credential store for the requested address.

    The agy CLI keyring wins when it matches. That session is the fresh sign-in.
    The app database and the Gemini CLI file can still hold an older login for
    another address, or a dead refresh token for this same address.
    """
    if not wanted:
        return "default"
    folded = wanted.casefold()
    if agy_email and folded == agy_email.casefold():
        return "agy"
    if ide_email and folded == ide_email.casefold():
        return "ide"
    if gemini_email and folded == gemini_email.casefold():
        return "gemini"
    return "missing"


def _jwt_email(token: str) -> str | None:
    parts = token.split(".")
    if len(parts) < 2:
        return None
    payload = parts[1] + "=" * ((4 - len(parts[1]) % 4) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except (json.JSONDecodeError, ValueError):
        return None
    email = claims.get("email") if isinstance(claims, dict) else None
    return email if isinstance(email, str) else None


def read_gemini_login() -> tuple[str | None, str | None]:
    path = Path.home() / ".gemini" / "oauth_creds.json"
    if not path.is_file():
        return None, None
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None, None
    if not isinstance(data, dict):
        return None, None
    refresh = data.get("refresh_token") if isinstance(data.get("refresh_token"), str) else None
    email = None
    id_token = data.get("id_token")
    if isinstance(id_token, str):
        email = _jwt_email(id_token)
    return email, refresh


def parse_agy_secret(raw: str) -> dict | None:
    """Pull the address and tokens out of the agy keyring JSON. Nothing is logged."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    token = data.get("token") if isinstance(data.get("token"), dict) else {}
    email = data.get("id_token_email") if isinstance(data.get("id_token_email"), str) else None
    if not email and isinstance(data.get("id_token"), str):
        email = _jwt_email(data["id_token"])
    access = token.get("access_token") if isinstance(token.get("access_token"), str) else None
    refresh = token.get("refresh_token") if isinstance(token.get("refresh_token"), str) else None
    expiry = token.get("expiry") if isinstance(token.get("expiry"), str) else None
    if not email and not access and not refresh:
        return None
    return {
        "email": email,
        "access_token": access,
        "refresh_token": refresh,
        "expiry": expiry,
        "raw": data,
    }


def expiry_epoch(value: str) -> float | None:
    """Parse an RFC3339 timestamp. Fractional seconds longer than microseconds are trimmed."""
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    text = re.sub(r"(\.\d{6})\d+", r"\1", text)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.timestamp()


def _read_agy_session() -> dict | None:
    try:
        import keyring
    except ImportError:
        return None
    try:
        raw = keyring.get_password(AGY_KEYRING_SERVICE, AGY_KEYRING_USERNAME)
    except Exception:
        return None
    if not isinstance(raw, str) or not raw.strip():
        return None
    return parse_agy_secret(raw)


def read_agy_login() -> tuple[str | None, str | None]:
    session = _read_agy_session()
    if not session:
        return None, None
    return session.get("email"), session.get("refresh_token")


def read_ide_email() -> str | None:
    path = Path.home() / ".config" / "Antigravity" / "User" / "globalStorage" / "state.vscdb"
    if not path.is_file():
        return None
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    try:
        row = connection.execute(
            "SELECT value FROM ItemTable WHERE key = ?",
            ("antigravityAuthStatus",),
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        connection.close()
    if not row or not row[0]:
        return None
    raw = row[0]
    text = raw.decode() if isinstance(raw, bytes) else raw
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    email = data.get("email") if isinstance(data, dict) else None
    return email if isinstance(email, str) else None


def selected_credentials() -> tuple[str, str | None]:
    """Return (kind, refresh_token). kind is default, ide, gemini, agy, missing, or unsafe."""
    try:
        wanted = read_private_email()
    except PermissionError:
        return "unsafe", None
    ide_email = read_ide_email()
    gemini_email, gemini_refresh = read_gemini_login()
    agy_email, agy_refresh = read_agy_login()
    kind = choose_login(wanted, ide_email, gemini_email, agy_email)
    if kind == "missing":
        return "missing", None
    if kind == "agy":
        return "agy", agy_refresh
    if kind == "gemini":
        return "gemini", gemini_refresh
    from usage_dashboard.providers.antigravity import load_stored_oauth

    _access, refresh, _expiry = load_stored_oauth()
    return kind, refresh


def refresh_gemini(refresh_token: str) -> str:
    global _gemini_cache
    client_secret = os.environ.get("GEMINI_CLIENT_SECRET", "") or GEMINI_CLIENT_SECRET
    if not client_secret:
        raise HttpStatusError(401, "Set GEMINI_CLIENT_SECRET to refresh the Gemini CLI login.")
    digest = hashlib.sha256(refresh_token.encode()).hexdigest()
    now = time.time()
    if _gemini_cache and _gemini_cache[0] == digest and _gemini_cache[2] - 60 > now:
        return _gemini_cache[1]
    try:
        _status, payload = request_json(
            TOKEN_URL,
            method="POST",
            form={
                "client_id": GEMINI_CLIENT_ID,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )
    except HttpStatusError as exc:
        if exc.status in {400, 401}:
            raise HttpStatusError(401, GEMINI_REAUTH) from None
        raise
    if not isinstance(payload, dict) or not isinstance(payload.get("access_token"), str):
        raise HttpStatusError(401, GEMINI_REAUTH)
    expires_in = payload.get("expires_in")
    ttl = float(expires_in) if isinstance(expires_in, (int, float)) else 3000
    access = payload["access_token"]
    _gemini_cache = (digest, access, now + ttl)
    rotated = payload.get("refresh_token")
    if isinstance(rotated, str) and rotated and rotated != refresh_token:
        _store_rotated_gemini_refresh(rotated, access, ttl)
    return access


def _store_rotated_gemini_refresh(refresh_token: str, access_token: str, ttl: float) -> None:
    path = Path.home() / ".gemini" / "oauth_creds.json"
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return
    if not isinstance(data, dict):
        return
    data["refresh_token"] = refresh_token
    data["access_token"] = access_token
    data["expiry_date"] = int((time.time() + ttl) * 1000)
    path.write_text(json.dumps(data))
    path.chmod(0o600)


def _agy_binaries() -> list[Path]:
    found: list[Path] = []
    override = os.environ.get("AGY_BIN")
    if override:
        found.append(Path(override))
    which = shutil.which("agy")
    if which:
        found.append(Path(which))
    found.append(Path.home() / ".local" / "bin" / "agy")
    unique: list[Path] = []
    seen: set[Path] = set()
    for path in found:
        resolved = path
        try:
            resolved = path.resolve()
        except OSError:
            pass
        if resolved in seen:
            continue
        seen.add(resolved)
        unique.append(path)
    return unique


def _client_pairs_from_agy() -> list[tuple[str, str]]:
    global _agy_client_pairs
    if _agy_client_pairs is not None:
        return _agy_client_pairs
    from usage_dashboard.providers.antigravity import _oauth_clients

    pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for binary in _agy_binaries():
        if not binary.is_file():
            continue
        for pair in _oauth_clients(binary):
            if pair not in seen:
                seen.add(pair)
                pairs.append(pair)
    _agy_client_pairs = pairs
    return pairs


def _refresh_agy_token(refresh_token: str) -> tuple[str, str | None, float]:
    errors: list[str] = []
    for client_id, secret in _client_pairs_from_agy():
        try:
            _status, payload = request_json(
                TOKEN_URL,
                method="POST",
                form={
                    "client_id": client_id,
                    "client_secret": secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
                timeout=20,
            )
        except HttpStatusError as exc:
            errors.append(str(exc))
            continue
        if isinstance(payload, dict) and isinstance(payload.get("access_token"), str):
            expires_in = payload.get("expires_in")
            ttl = float(expires_in) if isinstance(expires_in, (int, float)) else 3000
            rotated = payload.get("refresh_token")
            rotated_text = rotated if isinstance(rotated, str) and rotated else None
            return payload["access_token"], rotated_text, ttl
    if errors:
        raise HttpStatusError(401, AGY_REAUTH)
    raise HttpStatusError(401, "Antigravity CLI is signed in, but its binary is missing, so the login cannot be refreshed.")


def _store_agy_session(raw: dict, refresh_token: str, access_token: str, ttl: float) -> None:
    token = raw.get("token") if isinstance(raw.get("token"), dict) else None
    if token is None:
        return
    token["refresh_token"] = refresh_token
    token["access_token"] = access_token
    token["expires_in"] = int(ttl)
    token["expiry"] = datetime.fromtimestamp(time.time() + ttl).astimezone().isoformat()
    try:
        import keyring

        keyring.set_password(AGY_KEYRING_SERVICE, AGY_KEYRING_USERNAME, json.dumps(raw))
    except Exception:
        return


def agy_access_token() -> str:
    global _agy_cache
    session = _read_agy_session()
    if not session:
        raise HttpStatusError(401, MISSING_LOGIN)
    access = session.get("access_token")
    refresh = session.get("refresh_token")
    expiry = expiry_epoch(session["expiry"]) if isinstance(session.get("expiry"), str) else None
    now = time.time()
    if isinstance(access, str) and access and expiry is not None and expiry - 60 > now:
        return access
    if not isinstance(refresh, str) or not refresh:
        raise HttpStatusError(401, AGY_REAUTH)
    digest = hashlib.sha256(refresh.encode()).hexdigest()
    if _agy_cache and _agy_cache[0] == digest and _agy_cache[2] - 60 > now:
        return _agy_cache[1]
    new_access, rotated, ttl = _refresh_agy_token(refresh)
    stored_refresh = rotated or refresh
    _agy_cache = (hashlib.sha256(stored_refresh.encode()).hexdigest(), new_access, now + ttl)
    raw = session.get("raw")
    if isinstance(raw, dict):
        _store_agy_session(raw, stored_refresh, new_access, ttl)
    return new_access


def access_token() -> str:
    kind, refresh = selected_credentials()
    if kind == "unsafe":
        raise HttpStatusError(403, UNSAFE_FILE)
    if kind == "missing":
        raise HttpStatusError(401, MISSING_LOGIN)
    if kind == "agy":
        return agy_access_token()
    if not refresh:
        raise HttpStatusError(401, GEMINI_REAUTH if kind == "gemini" else MISSING_LOGIN)
    if kind == "gemini":
        return refresh_gemini(refresh)
    from usage_dashboard.providers.antigravity import _refresh

    return _refresh(refresh)
