"""Small JSON HTTP helper. Responses are parsed; tokens are never logged."""

from __future__ import annotations

import http.client
import json
import socket
import ssl
import urllib.error
import urllib.request


def _connect_ipv4_first(address: tuple[str, int], timeout: float | None = None, source_address=None) -> socket.socket:
    host, port = address
    infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    infos.sort(key=lambda info: 0 if info[0] == socket.AF_INET else 1)
    last_err: OSError | None = None
    for family, socktype, proto, _canon, sockaddr in infos:
        sock = None
        try:
            sock = socket.socket(family, socktype, proto)
            if timeout is not None:
                sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
            return sock
        except OSError as exc:
            last_err = exc
            if sock is not None:
                sock.close()
    raise last_err if last_err is not None else OSError(f"Could not connect to {host}:{port}")


class _IPv4FirstHTTPConnection(http.client.HTTPConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _connect_ipv4_first


class _IPv4FirstHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _connect_ipv4_first


class _IPv4FirstHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_IPv4FirstHTTPConnection, req)


class _IPv4FirstHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_IPv4FirstHTTPSConnection, req, context=self._context)


def _open(request: urllib.request.Request, *, timeout: float, context: ssl.SSLContext | None):
    opener = urllib.request.build_opener(
        _IPv4FirstHTTPHandler(),
        _IPv4FirstHTTPSHandler(context=context),
    )
    return opener.open(request, timeout=timeout)


class HttpStatusError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _error_message(status: int, body: bytes) -> str:
    text = body.decode("utf-8", "replace").strip()
    try:
        payload = json.loads(text) if text else {}
    except json.JSONDecodeError:
        payload = {}
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message = error.get("message") or error.get("status")
            if message:
                return f"HTTP {status}: {message}"
        if isinstance(error, str):
            description = payload.get("error_description")
            if description:
                return f"HTTP {status}: {error}: {description}"
            return f"HTTP {status}: {error}"
        message = payload.get("message")
        if isinstance(message, str) and message:
            return f"HTTP {status}: {message}"
    if text and len(text) < 180 and "token" not in text.lower():
        return f"HTTP {status}: {text}"
    return f"HTTP {status}"


def request_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: dict | bytes | None = None,
    form: dict[str, str] | None = None,
    timeout: float = 20,
    insecure: bool = False,
) -> tuple[int, dict | list]:
    data: bytes | None = None
    request_headers = dict(headers or {})
    if form is not None:
        from urllib.parse import urlencode

        data = urlencode(form).encode()
        request_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    elif isinstance(body, dict):
        data = json.dumps(body).encode()
        request_headers.setdefault("Content-Type", "application/json")
    elif isinstance(body, bytes):
        data = body
    request = urllib.request.Request(url, data=data, headers=request_headers, method=method)
    context = ssl._create_unverified_context() if insecure else None
    try:
        with _open(request, timeout=timeout, context=context) as response:
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        raise HttpStatusError(exc.code, _error_message(exc.code, raw)) from None
    except urllib.error.URLError as exc:
        raise HttpStatusError(0, f"Could not reach {url.split('/')[2]}: {exc.reason}") from None
    if not raw:
        return status, {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HttpStatusError(status, "Response was not JSON") from exc
    return status, parsed
