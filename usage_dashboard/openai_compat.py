"""OpenAI-compatible shapes for the canvas. No network calls live here."""

from __future__ import annotations

MAX_MESSAGES = 80
MAX_CHARS = 400_000


def models_payload(model_ids: list[str]) -> dict:
    ids = ["auto"]
    for model_id in model_ids:
        if isinstance(model_id, str) and model_id and model_id not in ids:
            ids.append(model_id)
    return {
        "object": "list",
        "data": [{"id": model_id, "object": "model", "owned_by": "antigravity"} for model_id in ids],
    }


def requested_output_cap(payload: dict) -> int | None:
    """The smaller positive client ceiling, when the client sent one."""
    caps: list[int] = []
    for key in ("max_tokens", "max_completion_tokens"):
        number = _positive_int(payload.get(key))
        if number:
            caps.append(number)
    return min(caps) if caps else None


def flatten_messages(value: object) -> list[dict]:
    """Keep user and assistant text. System text joins the next user turn."""
    if not isinstance(value, list) or not value:
        raise ValueError("Write a message first.")
    pending: list[str] = []
    turns: list[dict] = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("Each turn needs a role and text.")
        role = item.get("role")
        text = _text(item.get("content"))
        if role == "system":
            if text:
                pending.append(text)
            continue
        if role == "tool":
            role = "user"
            text = f"Tool result:\n{text}" if text else ""
        if role not in {"user", "assistant"}:
            continue
        if pending and role == "assistant":
            _push(turns, "user", "\n\n".join(pending))
            pending = []
        if pending and role == "user":
            text = "\n\n".join([*pending, text] if text else pending)
            pending = []
        if text:
            _push(turns, role, text)
    if pending:
        _push(turns, "user", "\n\n".join(pending))
    if not turns:
        raise ValueError("Write a message first.")
    if len(turns) > MAX_MESSAGES:
        raise ValueError(f"This branch has more than {MAX_MESSAGES} turns. Disconnect some wires.")
    return turns


def chat_completion(text: str, model: str, usage: dict) -> dict:
    return {
        "id": "chatcmpl-local",
        "object": "chat.completion",
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": _openai_usage(usage),
    }


def sse_body(text: str, model: str, usage: dict) -> bytes:
    """One content chunk, then the stop chunk. The reply is already complete."""
    chunk_id = "chatcmpl-local"
    first = {
        "id": chunk_id,
        "object": "chat.completion.chunk",
        "model": model,
        "choices": [{"index": 0, "delta": {"role": "assistant", "content": text}, "finish_reason": None}],
    }
    done = {
        "id": chunk_id,
        "object": "chat.completion.chunk",
        "model": model,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        "usage": _openai_usage(usage),
    }
    body = "".join(
        (
            _sse(first),
            _sse(done),
            "data: [DONE]\n\n",
        )
    )
    return body.encode()


def error_body(message: str) -> dict:
    return {"error": {"message": message, "type": "invalid_request_error"}}


def _push(turns: list[dict], role: str, text: str) -> None:
    if len(text) > MAX_CHARS:
        raise ValueError("One turn is longer than 400,000 characters.")
    if turns and turns[-1]["role"] == role:
        merged = turns[-1]["content"] + "\n\n" + text
        if len(merged) > MAX_CHARS:
            raise ValueError("One turn is longer than 400,000 characters.")
        turns[-1]["content"] = merged
        return
    turns.append({"role": role, "content": text})


def _text(content: object) -> str:
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for part in content:
        if isinstance(part, str) and part.strip():
            parts.append(part.strip())
        elif isinstance(part, dict) and isinstance(part.get("text"), str) and part["text"].strip():
            parts.append(part["text"].strip())
    return "\n".join(parts).strip()


def _positive_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = int(value)
    if number <= 0:
        return None
    return number


def _openai_usage(usage: dict) -> dict:
    prompt = usage.get("promptTokenCount") if isinstance(usage.get("promptTokenCount"), int) else 0
    completion = usage.get("candidatesTokenCount") if isinstance(usage.get("candidatesTokenCount"), int) else 0
    total = usage.get("totalTokenCount") if isinstance(usage.get("totalTokenCount"), int) else prompt + completion
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total}


def _sse(payload: dict) -> str:
    import json

    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"
