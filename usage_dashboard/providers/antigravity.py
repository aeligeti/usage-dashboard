"""Antigravity quota from a running language server, or the app's saved Google login."""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import selectors
import shutil
import signal
import sqlite3
import subprocess
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

from usage_dashboard.http_util import HttpStatusError, request_json
from usage_dashboard.model import ProviderStatus, Window, fraction_to_percent, utcnow

CLOUD_BASE = "https://daily-cloudcode-pa.googleapis.com"
LOAD_URL = CLOUD_BASE + "/v1internal:loadCodeAssist"
SUMMARY_URL = CLOUD_BASE + "/v1internal:retrieveUserQuotaSummary"
MODELS_URL = CLOUD_BASE + "/v1internal:fetchAvailableModels"
USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"
TOKEN_URL = "https://oauth2.googleapis.com/token"
OAUTH_KEY = "antigravityUnifiedStateSync.oauthToken"
METADATA = {
    "ideType": "ANTIGRAVITY",
    "platform": "PLATFORM_UNSPECIFIED",
    "pluginType": "GEMINI",
}

_access_cache: tuple[str, float] | None = None
_client_pairs: list[tuple[str, str]] | None = None


def state_db_path() -> Path:
    return Path.home() / ".config" / "Antigravity" / "User" / "globalStorage" / "state.vscdb"


def language_server_binaries() -> list[Path]:
    found: list[Path] = []
    which = shutil.which("antigravity")
    if which:
        resolved = Path(which).resolve()
        root = resolved.parent.parent if resolved.parent.name == "bin" else resolved.parent
        bin_dir = root / "resources" / "app" / "extensions" / "antigravity" / "bin"
        if bin_dir.is_dir():
            found.extend(path for path in sorted(bin_dir.glob("language_server*")) if path.is_file() and os.access(path, os.X_OK))
    agy = os.environ.get("AGY_BIN") or shutil.which("agy")
    if agy:
        path = Path(agy)
        if path.is_file():
            found.append(path)
    return found


def _catalog_entries(payload: dict):
    """Public model names, including unnamed family models and catalog aliases."""
    models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(models, dict):
        return
    has_recommended = any(isinstance(info, dict) and not info.get("isInternal") and info.get("recommended") for info in models.values())
    for model_id, info in sorted(models.items()):
        if not isinstance(info, dict) or info.get("isInternal"):
            continue
        if has_recommended and not info.get("recommended"):
            continue
        label = info.get("displayName")
        if not isinstance(label, str) or not label.strip():
            cleaned_id = re.sub(r"-tiered$", "", model_id)
            if any(family in cleaned_id.lower() for family in ("gemini", "claude", "gpt")):
                label = cleaned_id.replace("-", " ").title()
        if isinstance(label, str) and label.strip():
            yield label.strip(), info


def parse_summary(payload: dict, now: datetime | None = None, catalog: dict | None = None) -> list[Window]:
    windows: list[Window] = []
    covered_families: set[str] = set()
    groups = payload.get("groups") if isinstance(payload, dict) else None
    for group in groups or []:
        if not isinstance(group, dict):
            continue
        group_name = str(group.get("displayName") or "Models")
        lower_group = f"{group_name} {group.get('description') or ''}".lower()
        for family in ("gemini", "claude", "gpt"):
            if family in lower_group:
                covered_families.add(family)
        for bucket in group.get("buckets") or []:
            if not isinstance(bucket, dict):
                continue
            windows.append(
                Window.build(
                    _bucket_label(group_name, bucket),
                    remaining_percent=fraction_to_percent(bucket.get("remainingFraction")),
                    resets_at=bucket.get("resetTime") if isinstance(bucket.get("resetTime"), str) else None,
                    detail=_group_detail(group, catalog),
                    now=now,
                )
            )
    catalog_windows = parse_catalog_windows(catalog, now=now, skip_families=covered_families) if isinstance(catalog, dict) else []
    return catalog_windows + windows


def _group_detail(group: dict, catalog: dict | None) -> str | None:
    description = group.get("description") if isinstance(group.get("description"), str) else None
    text = f"{group.get('displayName') or group.get('name') or ''} {description or ''}".lower()
    families = [family for family in ("gemini", "claude", "gpt") if family in text]
    names = sorted({label for label, _info in _catalog_entries(catalog or {})
                    if any(family in label.lower() for family in families)})
    if names:
        available = "Available models: " + ", ".join(names)
        return f"{description}\n{available}" if description else available
    return description


def parse_catalog_windows(
    payload: dict,
    now: datetime | None = None,
    *,
    skip_families: set[str] | None = None,
) -> list[Window]:
    skip = skip_families or set()
    grouped: dict[tuple, list[str]] = {}
    order: list[tuple] = []
    for label, info in _catalog_entries(payload):
        lower = label.lower()
        if any(family in lower for family in skip):
            continue
        quota = info.get("quotaInfo") if isinstance(info.get("quotaInfo"), dict) else {}
        remaining = fraction_to_percent(quota.get("remainingFraction"))
        reset = quota.get("resetTime") if isinstance(quota.get("resetTime"), str) else None
        key = (None if remaining is None else round(remaining, 2), reset)
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        if label not in grouped[key]:
            grouped[key].append(label)
    windows: list[Window] = []
    for key in order:
        names = sorted(grouped[key])
        remaining, reset = key
        if len(names) == 1:
            label = names[0]
            detail = None
        else:
            label = _family_label(names)
            detail = ", ".join(names)
        windows.append(Window.build(label, remaining_percent=remaining, resets_at=reset, detail=detail, now=now))
    return windows


def parse_user_status(payload: dict, now: datetime | None = None) -> tuple[str | None, str | None, list[Window]]:
    user = payload.get("userStatus") if isinstance(payload.get("userStatus"), dict) else payload
    if not isinstance(user, dict):
        return None, None, []
    email = user.get("email") if isinstance(user.get("email"), str) else None
    plan_info = ((user.get("planStatus") or {}).get("planInfo") or {}) if isinstance(user.get("planStatus"), dict) else {}
    plan = plan_info.get("planName") if isinstance(plan_info.get("planName"), str) else None
    configs = ((user.get("cascadeModelConfigData") or {}).get("clientModelConfigs") or []) if isinstance(user.get("cascadeModelConfigData"), dict) else []
    grouped: dict[tuple, list[str]] = {}
    order: list[tuple] = []
    for config in configs:
        if not isinstance(config, dict) or config.get("isInternal"):
            continue
        label = config.get("label") or config.get("model")
        if not isinstance(label, str) or not label:
            continue
        quota = config.get("quotaInfo") if isinstance(config.get("quotaInfo"), dict) else {}
        remaining = fraction_to_percent(quota.get("remainingFraction"))
        reset = quota.get("resetTime") if isinstance(quota.get("resetTime"), str) else None
        key = (None if remaining is None else round(remaining, 2), reset)
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(label)
    windows: list[Window] = []
    for key in order:
        names = grouped[key]
        remaining, reset = key
        if len(names) == 1:
            label = names[0]
            detail = None
        else:
            label = _family_label(names)
            detail = ", ".join(names)
        windows.append(Window.build(label, remaining_percent=remaining, resets_at=reset, detail=detail, now=now))
    return email, plan, windows


def _family_label(names: list[str]) -> str:
    families: list[str] = []
    for name in names:
        lower = name.lower()
        family = "Other"
        if "gemini" in lower:
            family = "Gemini"
        elif "claude" in lower:
            family = "Claude"
        elif "gpt" in lower:
            family = "GPT"
        if family not in families:
            families.append(family)
    if len(families) == 1 and families[0] != "Other":
        return f"{families[0]} models"
    return " + ".join(families)


def _bucket_label(group_name: str, bucket: dict) -> str:
    window = str(bucket.get("window") or "")
    display = str(bucket.get("displayName") or "")
    haystack = f"{window} {display}".lower()
    if "week" in haystack:
        period = "Weekly"
    elif "five" in haystack or window in {"5h", "five_hour"}:
        period = "5-hour"
    elif display:
        period = display.removesuffix(" Remaining").removesuffix(" remaining")
    else:
        period = "Quota"
    return f"{group_name} · {period}"


def _read_varint(buf: bytes, index: int) -> tuple[int, int]:
    shift = 0
    number = 0
    while index < len(buf):
        byte = buf[index]
        index += 1
        number |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return number, index
        shift += 7
        if shift > 70:
            break
    raise ValueError("truncated varint")


def _parse_fields(buf: bytes) -> list[tuple[int, int, bytes | int]]:
    index = 0
    fields = []
    while index < len(buf):
        try:
            key, index = _read_varint(buf, index)
        except ValueError:
            break
        field_number, wire = key >> 3, key & 7
        if wire == 0:
            value, index = _read_varint(buf, index)
            fields.append((field_number, wire, value))
        elif wire == 2:
            length, index = _read_varint(buf, index)
            fields.append((field_number, wire, buf[index : index + length]))
            index += length
        elif wire == 5:
            index += 4
        elif wire == 1:
            index += 8
        else:
            break
    return fields


def _b64decode(raw: bytes | str) -> bytes:
    if isinstance(raw, str):
        raw = raw.encode()
    raw = raw.strip() + b"=" * ((4 - len(raw) % 4) % 4)
    return base64.b64decode(raw)


def decode_oauth_blob(raw: bytes | str) -> tuple[str | None, str | None, int | None]:
    """Return access token, refresh token, and expiry seconds from the IDE credential blob."""
    outer = _b64decode(raw)
    for field_number, wire, value in _parse_fields(outer):
        if field_number != 1 or wire != 2 or not isinstance(value, (bytes, bytearray)):
            continue
        sentinel = ""
        payload = b""
        for inner_number, inner_wire, inner in _parse_fields(bytes(value)):
            if inner_wire != 2 or not isinstance(inner, (bytes, bytearray)):
                continue
            if inner_number == 1:
                sentinel = bytes(inner).decode("utf-8", "replace")
            elif inner_number == 2:
                payload = bytes(inner)
        if sentinel != "oauthTokenInfoSentinelKey" or not payload:
            continue
        encoded = next((item for number, item_wire, item in _parse_fields(payload) if number == 1 and item_wire == 2), b"")
        if not isinstance(encoded, (bytes, bytearray)):
            continue
        access = refresh = None
        expiry = None
        for number, item_wire, item in _parse_fields(_b64decode(bytes(encoded))):
            if item_wire != 2 or not isinstance(item, (bytes, bytearray)):
                continue
            blob = bytes(item)
            if number == 4:
                for stamp_number, stamp_wire, stamp in _parse_fields(blob):
                    if stamp_number == 1 and stamp_wire == 0 and isinstance(stamp, int):
                        expiry = stamp
                continue
            try:
                text = blob.decode()
            except UnicodeDecodeError:
                continue
            if text.startswith("ya29."):
                access = text
            elif text.startswith("1//"):
                refresh = text
        return access, refresh, expiry
    return None, None, None


def load_stored_oauth() -> tuple[str | None, str | None, int | None]:
    path = state_db_path()
    if not path.is_file():
        return None, None, None
    uri = f"file:{path}?mode=ro"
    try:
        connection = sqlite3.connect(uri, uri=True)
    except sqlite3.Error:
        return None, None, None
    try:
        row = connection.execute("SELECT value FROM ItemTable WHERE key = ?", (OAUTH_KEY,)).fetchone()
    except sqlite3.Error:
        return None, None, None
    finally:
        connection.close()
    if not row or row[0] in (None, ""):
        return None, None, None
    try:
        return decode_oauth_blob(row[0])
    except (ValueError, binascii.Error):
        return None, None, None


def _oauth_clients(binary: Path) -> list[tuple[str, str]]:
    try:
        data = binary.read_bytes()
    except OSError:
        return []
    client_ids = list(dict.fromkeys(match.decode() for match in re.findall(rb"[0-9]{6,}-[a-z0-9]+\.apps\.googleusercontent\.com", data)))
    secrets = list(dict.fromkeys(match.decode() for match in re.findall(rb"GOCSPX-[A-Za-z0-9_-]{28}", data)))
    return [(client_id, secret) for client_id in client_ids for secret in secrets]


def client_pairs() -> list[tuple[str, str]]:
    global _client_pairs
    if _client_pairs is not None:
        return _client_pairs
    pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for binary in language_server_binaries():
        for pair in _oauth_clients(binary):
            if pair not in seen:
                seen.add(pair)
                pairs.append(pair)
    _client_pairs = pairs
    return pairs


def _refresh(refresh_token: str) -> str:
    global _access_cache
    import time

    now = time.time()
    if _access_cache and _access_cache[1] - 60 > now:
        return _access_cache[0]
    errors: list[str] = []
    for client_id, secret in client_pairs():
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
                _access_cache = (payload["access_token"], now + ttl)
                return payload["access_token"]
    if any("invalid_grant" in item for item in errors):
        raise HttpStatusError(401, "Antigravity login expired.")
    raise HttpStatusError(401, "Could not refresh the Antigravity login.")


def _cloud_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "User-Agent": "antigravity",
    }


def _email_from_tree(payload: object) -> str | None:
    if isinstance(payload, dict):
        for key, value in payload.items():
            if key.lower().endswith("uri") and isinstance(value, str) and "Email=" in value:
                query = urllib.parse.parse_qs(urllib.parse.urlparse(value).query)
                email = query.get("Email") or query.get("email")
                if email:
                    return email[0]
            found = _email_from_tree(value)
            if found:
                return found
    elif isinstance(payload, list):
        for item in payload:
            found = _email_from_tree(item)
            if found:
                return found
    return None


def _plan_from_load(payload: dict) -> str | None:
    paid = payload.get("paidTier")
    current = payload.get("currentTier")
    for tier in (paid, current):
        if isinstance(tier, dict) and isinstance(tier.get("name"), str) and tier["name"]:
            return tier["name"]
    return None


def _account_email(token: str, load_payload: dict) -> str | None:
    try:
        _status, info = request_json(
            USERINFO_URL,
            headers={"Authorization": f"Bearer {token}"},
            timeout=8,
        )
    except HttpStatusError:
        info = None
    if isinstance(info, dict) and isinstance(info.get("email"), str):
        return info["email"]
    return _email_from_tree(load_payload)


def fetch_cloud(
    now: datetime | None = None,
    refresh: str | None = None,
    source: str = "Antigravity app login",
    token_fn=None,
) -> ProviderStatus:
    status = ProviderStatus(id="antigravity", name="Antigravity", ok=False, source=source)
    if refresh is None:
        _access, refresh, _expiry = load_stored_oauth()
    if not refresh:
        status.error = "No Antigravity login saved. Open Antigravity and sign in."
        return status
    if token_fn is None and not language_server_binaries():
        status.error = "Antigravity is signed in, but its language server binary is missing, so the login cannot be refreshed."
        return status
    try:
        token = (token_fn or _refresh)(refresh)
        _status, loaded = request_json(LOAD_URL, method="POST", headers=_cloud_headers(token), body={"metadata": METADATA})
    except HttpStatusError as exc:
        if token_fn is not None or exc.status not in {401, 403}:
            status.error = str(exc)
        else:
            status.error = "Antigravity login expired. Open Antigravity and sign in again."
        return status
    if not isinstance(loaded, dict):
        status.error = "Antigravity plan response was empty."
        return status
    project = loaded.get("cloudaicompanionProject")
    body = {}
    if isinstance(project, str) and project:
        body["project"] = project
    elif isinstance(project, dict):
        project_id = project.get("id") or project.get("name")
        if isinstance(project_id, str):
            body["project"] = project_id
    summary = None
    catalog = None
    last_error: HttpStatusError | None = None
    try:
        _status, summary = request_json(SUMMARY_URL, method="POST", headers=_cloud_headers(token), body=body)
    except HttpStatusError as exc:
        last_error = exc
    try:
        _status, catalog = request_json(MODELS_URL, method="POST", headers=_cloud_headers(token), body=body)
    except HttpStatusError as exc:
        if last_error is None:
            last_error = exc
    if summary is None and catalog is None and last_error is not None:
        status.error = str(last_error)
        status.account = _account_email(token, loaded)
        status.plan = _plan_from_load(loaded)
        return status
    windows = parse_summary(
        summary if isinstance(summary, dict) else {},
        now,
        catalog=catalog if isinstance(catalog, dict) else None,
    )
    status.account = _account_email(token, loaded)
    status.plan = _plan_from_load(loaded)
    status.windows = windows
    status.ok = bool(windows)
    if not windows:
        status.error = "Antigravity returned no quota windows."
    return status


def _listening_ports(pid: int) -> list[int]:
    inodes: set[str] = set()
    fd_dir = Path(f"/proc/{pid}/fd")
    try:
        entries = list(fd_dir.iterdir())
    except OSError:
        return []
    for entry in entries:
        try:
            target = os.readlink(entry)
        except OSError:
            continue
        if target.startswith("socket:[") and target.endswith("]"):
            inodes.add(target[8:-1])
    if not inodes:
        return []
    ports: list[int] = []
    for name in ("tcp", "tcp6"):
        table = Path(f"/proc/net/{name}")
        try:
            lines = table.read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            parts = line.split()
            if len(parts) < 10 or parts[9] not in inodes:
                continue
            local = parts[1]
            if ":" not in local:
                continue
            port = int(local.rsplit(":", 1)[1], 16)
            if port and port not in ports:
                ports.append(port)
    return ports


def discover_language_servers() -> list[tuple[str, list[int]]]:
    proc = Path("/proc")
    if not proc.is_dir():
        return []
    found: list[tuple[str, list[int]]] = []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            command = (entry / "cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        if "language_server" not in command or "csrf_token" not in command:
            continue
        if "antigravity" not in command and "codeium" not in command:
            continue
        match = re.search(r"--csrf_token(?:=|\s+)(\S+)", command)
        if not match:
            continue
        ports = _listening_ports(int(entry.name))
        extension = re.search(r"--extension_server_port(?:=|\s+)(\d+)", command)
        if extension:
            port = int(extension.group(1))
            if port not in ports:
                ports.append(port)
        if ports:
            found.append((match.group(1), ports))
    return found


def fetch_local(now: datetime | None = None) -> ProviderStatus | None:
    servers = discover_language_servers()
    if not servers:
        return None
    body = {"metadata": {"ideName": "antigravity", "extensionName": "antigravity", "ideVersion": "unknown", "locale": "en"}}
    for token, ports in servers:
        headers = {
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "X-Codeium-Csrf-Token": token,
        }
        for port in ports:
            for scheme in ("https", "http"):
                url = f"{scheme}://127.0.0.1:{port}/exa.language_server_pb.LanguageServerService/GetUserStatus"
                try:
                    _status, payload = request_json(url, method="POST", headers=headers, body=body, timeout=3, insecure=scheme == "https")
                except HttpStatusError:
                    continue
                if not isinstance(payload, dict):
                    continue
                email, plan, windows = parse_user_status(payload, now)
                if not windows:
                    continue
                return ProviderStatus(
                    id="antigravity",
                    name="Antigravity",
                    ok=True,
                    account=email,
                    plan=plan,
                    source="Local Antigravity language server",
                    windows=windows,
                )
    return None


AGY_LOGIN = "No Antigravity CLI login found. Run `agy` and sign in."


def agy_binary() -> Path | None:
    chosen = os.environ.get("AGY_BIN") or shutil.which("agy")
    path = Path(chosen) if chosen else Path.home() / ".local" / "bin" / "agy"
    return path if path.is_file() else None


def _needs_agy_login(stdout: str, stderr: str) -> bool:
    text = f"{stdout}\n{stderr}".lower()
    return any(
        marker in text
        for marker in (
            "authentication required",
            "not logged into antigravity",
            "authentication failed",
            "silent auth failed",
            "please visit the url to log in",
        )
    )


def _agy_env() -> dict[str, str]:
    """Run agy as a local CLI. An inherited SSH session makes it ignore the saved login."""
    return {key: value for key, value in os.environ.items() if key not in {"SSH_CLIENT", "SSH_CONNECTION", "SSH_TTY"}}


def _run_agy_usage(binary: Path, timeout: float = 20) -> tuple[str, str, int | None]:
    """Run `agy -p /usage` and stop early when it asks for a sign-in."""
    proc = subprocess.Popen(
        [str(binary), "-p", "/usage", "--output-format", "json"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
        env=_agy_env(),
    )
    stdout = bytearray()
    stderr = bytearray()
    selector = selectors.DefaultSelector()
    streams = {}
    if proc.stdout is not None:
        selector.register(proc.stdout, selectors.EVENT_READ)
        streams[proc.stdout] = stdout
    if proc.stderr is not None:
        selector.register(proc.stderr, selectors.EVENT_READ)
        streams[proc.stderr] = stderr
    deadline = time.monotonic() + timeout
    try:
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            events = selector.select(timeout=min(0.2, remaining))
            if not events and proc.poll() is not None:
                break
            for key, _mask in events:
                chunk = os.read(key.fileobj.fileno(), 65536)
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                streams[key.fileobj].extend(chunk)
            text_out = stdout.decode("utf-8", "replace")
            text_err = stderr.decode("utf-8", "replace")
            if _needs_agy_login(text_out, text_err):
                break
            if proc.poll() is not None and not selector.get_map():
                break
    finally:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        selector.close()
        for pipe, buf in streams.items():
            try:
                rest = pipe.read()
            except OSError:
                rest = b""
            if rest:
                buf.extend(rest)
            pipe.close()
        if proc.poll() is None:
            proc.wait(timeout=2)
    return stdout.decode("utf-8", "replace"), stderr.decode("utf-8", "replace"), proc.returncode


def _agy_login_status() -> ProviderStatus:
    return ProviderStatus(id="antigravity", name="Antigravity", ok=False, error=AGY_LOGIN)


def fetch_agy(now: datetime | None = None) -> ProviderStatus:
    binary = agy_binary()
    if binary is None:
        return _agy_login_status()
    try:
        stdout, stderr, code = _run_agy_usage(binary)
    except OSError:
        return _agy_login_status()
    if _needs_agy_login(stdout, stderr):
        return _agy_login_status()
    if code is None or not stdout.strip():
        return ProviderStatus(
            id="antigravity",
            name="Antigravity",
            ok=False,
            error="Antigravity CLI did not return usage. Run `agy` and sign in.",
        )
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError:
        return _agy_login_status()
    cmd_data = payload.get("command", {}).get("data", {}) if isinstance(payload, dict) else {}
    groups = cmd_data.get("groups", []) if isinstance(cmd_data, dict) else []
    if not isinstance(groups, list) or not groups:
        return _agy_login_status()
    windows: list[Window] = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        group_name = str(group.get("name") or "Models")
        description = group.get("description") if isinstance(group.get("description"), str) else None
        for bucket in group.get("buckets") or []:
            if not isinstance(bucket, dict):
                continue
            bucket_name = str(bucket.get("name") or "Limit")
            fraction = bucket.get("remaining_fraction")
            percent = round(fraction * 100, 2) if isinstance(fraction, (int, float)) else None
            reset_time = bucket.get("reset_time") if isinstance(bucket.get("reset_time"), str) else None
            detail = bucket.get("description") if isinstance(bucket.get("description"), str) else description
            windows.append(
                Window.build(
                    f"{group_name} · {bucket_name}",
                    remaining_percent=percent,
                    resets_at=reset_time,
                    detail=detail,
                    now=now,
                )
            )
    if not windows:
        return _agy_login_status()
    note = cmd_data.get("description") if isinstance(cmd_data, dict) else None
    plan = cmd_data.get("plan") if isinstance(cmd_data, dict) and isinstance(cmd_data.get("plan"), str) else None
    return ProviderStatus(
        id="antigravity",
        name="Antigravity",
        ok=True,
        plan=plan,
        source="Antigravity CLI",
        windows=windows,
        notes=[note] if isinstance(note, str) and note else [],
    )


def fetch(now: datetime | None = None) -> ProviderStatus:
    return fetch_agy(now)
