"""Localhost dashboard. It binds to 127.0.0.1 only."""

from __future__ import annotations

import json
import re
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from usage_dashboard.devices import COMPUTERS, usage_on
from usage_dashboard.http_util import HttpStatusError
from usage_dashboard.openai_compat import (
    chat_completion,
    error_body,
    flatten_messages,
    models_payload,
    requested_output_cap,
    sse_body,
)
from usage_dashboard.router import ask, snapshot

try:
    from device_context import request_device
except ImportError:
    def request_device(_request) -> dict:
        return {"name": "local"}

WEB = Path(__file__).with_name("web")


def static_file(url_path: str) -> tuple[str, bytes] | None:
    if ".." in url_path or "\\" in url_path:
        return None
    pages = {"/": "index.html", "/index.html": "index.html",
             "/chat": "chat.html", "/chat.html": "chat.html"}
    if url_path in pages:
        relative = pages[url_path]
    elif url_path in {"/app.css", "/app.js"} or re.fullmatch(r"/vendor/[A-Za-z0-9._-]+\.(?:css|js)", url_path):
        relative = url_path[1:]
    else:
        return None
    root = WEB.resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        return None
    content_type = {".html": "text/html; charset=utf-8",
                    ".css": "text/css; charset=utf-8",
                    ".js": "text/javascript; charset=utf-8"}[Path(relative).suffix]
    return content_type, path.read_bytes()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path in {"/api/device", "/api/usage"}:
            device = request_device(self)
            default = device["name"] if device["name"] in COMPUTERS else next(iter(COMPUTERS), None)
            context = {"client_device": device, "default_computer": default,
                       "computers": [{"id": k, "label": v} for k, v in COMPUTERS.items()]}
            if parsed.path == "/api/device":
                self._send(200, "application/json; charset=utf-8", json.dumps(context).encode())
                return
            query = parse_qs(parsed.query)
            selected = query.get("computer", [default])[0]
            if selected not in COMPUTERS:
                self._send(400, "application/json; charset=utf-8", json.dumps({**context, "error": "Choose a configured computer."}).encode())
                return
            try:
                data = usage_on(selected, fresh="fresh" in query)
                body = {**data, **context, "computer": selected}
                status = 200
            except RuntimeError as exc:
                body = {**context, "computer": selected, "error": str(exc)}
                status = 503
            self._send(status, "application/json; charset=utf-8", json.dumps(body).encode())
            return
        if parsed.path == "/api/router":
            self._json(lambda: snapshot())
            return
        if parsed.path == "/v1/models":
            self._json(lambda: models_payload([item["id"] for item in snapshot()["models"]]))
            return
        static = static_file(parsed.path)
        if static is not None:
            self._send(200, *static)
            return
        self._send(404, "text/plain; charset=utf-8", b"Not found")

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/v1/chat/completions":
            self._openai_chat()
            return
        if path != "/api/chat":
            self._send(404, "text/plain; charset=utf-8", b"Not found")
            return
        try:
            payload = self._read_json()
            messages = _messages(payload.get("messages"))
        except ValueError as exc:
            self._send(400, "application/json; charset=utf-8", json.dumps({"error": str(exc)}).encode())
            return

        def run():
            return ask(messages, model=str(payload.get("model") or "auto"), fill=bool(payload.get("fill")))

        self._json(run)

    def _openai_chat(self) -> None:
        try:
            payload = self._read_json(4_000_000)
            messages = flatten_messages(payload.get("messages"))
        except ValueError as exc:
            self._openai_error(400, str(exc))
            return
        model = str(payload.get("model") or "auto")

        def run():
            return ask(messages, model=model, fill=True, output_cap=requested_output_cap(payload))

        try:
            result = run()
        except HttpStatusError as exc:
            self._openai_error(exc.status or 502, str(exc))
            return
        except ValueError as exc:
            self._openai_error(400, str(exc))
            return
        answered = (result.get("decision") or {}).get("model_id") or model
        text = result.get("text") or ""
        usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
        if payload.get("stream"):
            self._send(200, "text/event-stream; charset=utf-8", sse_body(text, answered, usage))
            return
        self._send(200, "application/json; charset=utf-8", json.dumps(chat_completion(text, answered, usage)).encode())

    def _openai_error(self, status: int, message: str) -> None:
        self._send(status, "application/json; charset=utf-8", json.dumps(error_body(message)).encode())

    def _json(self, produce) -> None:
        try:
            body = produce()
            status = 200
        except HttpStatusError as exc:
            body = {"error": str(exc)}
            status = exc.status or 502
        except ValueError as exc:
            body = {"error": str(exc)}
            status = 400
        self._send(status, "application/json; charset=utf-8", json.dumps(body).encode())

    def _read_json(self, limit: int = 1_000_000) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length > limit:
            raise ValueError("Message is too large.")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode() or "{}")
        except json.JSONDecodeError as exc:
            raise ValueError("Message was not JSON.") from exc
        if not isinstance(payload, dict):
            raise ValueError("Expected an object.")
        return payload

    def _send(self, status: int, content_type: str, body: bytes) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            return

    def log_message(self, fmt: str, *args) -> None:
        return


def _messages(value: object) -> list[dict]:
    if not isinstance(value, list) or not value:
        raise ValueError("Write a message first.")
    if len(value) > 40:
        raise ValueError("This chat keeps at most 40 turns.")
    messages = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("Each turn needs a role and text.")
        role = item.get("role")
        content = item.get("content")
        if role not in {"user", "assistant"} or not isinstance(content, str) or not content.strip():
            raise ValueError("Each turn needs user or assistant text.")
        if len(content) > 100_000:
            raise ValueError("One turn is longer than 100,000 characters.")
        messages.append({"role": role, "content": content})
    return messages


def _warmup() -> None:
    from usage_dashboard.collect import collect
    from usage_dashboard.router import load_catalog

    for fn in (collect, load_catalog):
        try:
            fn()
        except Exception:
            pass


def serve(port: int = 8765, open_browser: bool = False) -> None:
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError as exc:
        raise SystemExit(f"Could not listen on 127.0.0.1:{port}: {exc.strerror}. Pass --port to choose another.") from None
    url = f"http://127.0.0.1:{port}/"
    print(f"Usage dashboard at {url}", flush=True)
    threading.Thread(target=_warmup, daemon=True).start()
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
