"""Read usage on an explicitly supported computer, keeping logins there."""
import json
import os
import socket
import subprocess
import time
from threading import Lock
from usage_dashboard.collect import collect


def _peer_config():
    name = os.environ.get("USAGE_DASHBOARD_PEER_NAME", "").strip()
    dest = os.environ.get("USAGE_DASHBOARD_PEER_DEST", "").strip()
    if not name or not dest or name == "local":
        return None
    key = os.environ.get("USAGE_DASHBOARD_PEER_KEY", "").strip()
    command = os.environ.get("USAGE_DASHBOARD_PEER_CMD", "python3 -m usage_dashboard --json")
    return name, dest, key, command


COMPUTERS = {"local": "Local"}
_peer = _peer_config()
if _peer:
    COMPUTERS[_peer[0]] = _peer[0]
_cache = {}
_lock = Lock()
_OK_SECONDS = 20
_FAIL_SECONDS = 15
_SSH_TIMEOUT = 15


def usage_on(name, fresh=False):
    if name == "local" or name == socket.gethostname():
        return collect(force=fresh).to_dict()
    peer = _peer_config()
    if not peer or name != peer[0]:
        raise ValueError("Choose a configured computer.")
    _, destination, key, remote_command = peer
    with _lock:
        cached = _cache.get(name)
        failed = _cache.get((name, "failed"))
        now = time.monotonic()
        if not fresh and cached and now - cached[0] < _OK_SECONDS:
            return cached[1]
        if not fresh and failed and now - failed[0] < _FAIL_SECONDS:
            raise RuntimeError(failed[1])
        command = ["ssh"]
        if key:
            command.extend(["-i", key])
        command.extend(["-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
                        "-o", "ConnectTimeout=5", destination, remote_command])
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=_SSH_TIMEOUT, check=True)
            data = json.loads(result.stdout)
            if not isinstance(data, dict) or not isinstance(data.get("providers"), list):
                raise ValueError("Invalid usage response")
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            message = name + " usage is unavailable. Check that the computer is awake and reachable."
            _cache[(name, "failed")] = (time.monotonic(), message)
            raise RuntimeError(message) from exc
        _cache.pop((name, "failed"), None)
        _cache[name] = (time.monotonic(), data)
        return data
