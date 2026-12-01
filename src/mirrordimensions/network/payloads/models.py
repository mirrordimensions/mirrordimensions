# SPDX-License-Identifier: Apache-2.0
"""Model routes for the gateway (build spec, "Rules for the model gateway"). Pure functions:
no mitmproxy here, so the host's tests exercise exactly what the gateway runs.

- Only inference paths are forwarded; anything else gets the provider's own not-found answer.
- The agent's placeholder credential is replaced by the real one, read on the host.
- Provider-hosted tools (which run outside the sandbox) are blocked, flagged or allowed.
- Usage is read from whole responses and from streams.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

# Paths that run inference, per provider (method, path). Verified against each provider's
# API reference; anything else on the host (files, fine-tuning, accounts) is not forwarded.
INFERENCE = {
    "anthropic": {("POST", "/v1/messages"), ("POST", "/v1/messages/count_tokens")},
    "openai": {
        ("POST", "/v1/chat/completions"),
        ("POST", "/v1/responses"),
        ("POST", "/v1/completions"),
        ("POST", "/v1/embeddings"),
    },
    # Self-hosted servers (vLLM, TGI, llama.cpp and others) speak the OpenAI shape.
    "self-hosted": {
        ("POST", "/v1/chat/completions"),
        ("POST", "/v1/completions"),
        ("POST", "/v1/embeddings"),
        ("GET", "/v1/models"),
    },
}

# Tool types that run on the provider's servers and can reach the internet or remote
# services there. Matched by prefix: providers version them (web_search_20260209).
HOSTED_TOOL_PREFIXES = {
    "anthropic": (
        "web_search",
        "web_fetch",
        "code_execution",
        "bash_code_execution",
        "mcp_toolset",
        "computer_toolset",
    ),
    "openai": ("web_search", "file_search", "code_interpreter", "mcp", "image_generation"),
    "self-hosted": (),
}
# Gemini's own API: one path per model and method, and tools named by a key, not a type.
GEMINI_PATH = re.compile(
    r"^/v1(?:beta)?/models/[A-Za-z0-9._-]+:"
    r"(?:generateContent|streamGenerateContent|countTokens|embedContent|batchEmbedContents)$"
)
GEMINI_HOSTED_TOOLS = {
    "googlesearch",
    "googlesearchretrieval",
    "urlcontext",
    "codeexecution",
    "filesearch",
    "googlemaps",
    "computeruse",
    "mcpservers",
}
# Request fields that turn on hosted capabilities without a tool entry.
HOSTED_FIELDS = {
    "anthropic": ("mcp_servers", "container"),
    "openai": ("web_search_options",),
    "self-hosted": (),
}
CREDENTIAL_HEADER = {
    "anthropic": "x-api-key",
    "openai": "authorization",
    "self-hosted": "authorization",
    "gemini": "x-goog-api-key",
}


@dataclass
class Route:
    provider: str
    hosted_tools: str = "block"  # block | flag | allow
    credential: str | None = None  # the real value; never logged
    scheme: str | None = (
        None  # bearer | x-api-key, when a gateway wants another than the provider's
    )
    base_path: str | None = None  # where the API lives on the host, when not /v1
    extra_paths: set[tuple[str, str]] = field(default_factory=set[tuple[str, str]])
    # Other APIs the same host serves (a gateway that takes several shapes): each is a
    # Route of its own shape, sharing this one's credential and hosted-tools setting.
    also: list[Route] = field(default_factory=list["Route"])


def route_from(spec: dict[str, Any]) -> Route:
    """A route as the control plane wrote it, with the other APIs its host serves."""
    shared = {
        "hosted_tools": spec.get("hosted_tools", "block"),
        "credential": spec.get("credential"),
    }
    return Route(
        provider=spec["provider"],
        scheme=spec.get("scheme"),
        base_path=spec.get("base_path"),
        also=[
            Route(
                provider=other["provider"],
                # A scheme set for the whole route (a gateway that takes one kind of key
                # everywhere) holds for each API unless that API names its own.
                scheme=other.get("scheme") or spec.get("scheme"),
                base_path=other.get("base_path"),
                **shared,
            )
            for other in spec.get("also") or []
        ],
        **shared,
    )


def shape_for(route: Route, method: str, path: str) -> Route | None:
    """Which of a route's APIs a request is for: the first whose inference paths hold it,
    the route's own first. None when it is an inference path of none of them."""
    for shape in (route, *route.also):
        if is_inference(shape, method, path):
            return shape
    return None


def is_inference(route: Route, method: str, path: str) -> bool:
    bare = path.split("?", 1)[0].rstrip("/") or "/"
    base = route.base_path
    if base is not None and base != "/v1":
        # A service that serves the same API under another prefix (/api/v1, /openai/v1,
        # none): only paths under that prefix, read as the provider's own.
        if not bare.startswith(base + "/"):
            return False
        bare = "/v1" + bare[len(base) :]
    if route.provider == "gemini":
        return method.upper() == "POST" and GEMINI_PATH.match(bare) is not None
    return (method.upper(), bare) in INFERENCE.get(route.provider, set()) | route.extra_paths


def hosted_tools_in(provider: str, body: bytes) -> list[str]:
    """The provider-hosted capabilities a request asks for, by type or field name."""
    try:
        request = json.loads(body or b"{}")
    except ValueError:
        return []
    if not isinstance(request, dict):
        return []
    found: list[str] = []
    if provider == "gemini":
        for tool in request.get("tools") or []:
            for key in tool if isinstance(tool, dict) else ():
                if str(key).replace("_", "").lower() in GEMINI_HOSTED_TOOLS:
                    found.append(str(key))
        return found
    prefixes = HOSTED_TOOL_PREFIXES.get(provider, ())
    for tool in request.get("tools") or []:
        kind = str(tool.get("type", "")) if isinstance(tool, dict) else ""
        if kind and any(kind == p or kind.startswith(p + "_") for p in prefixes):
            found.append(kind)
    for name in HOSTED_FIELDS.get(provider, ()):
        if request.get(name):
            found.append(name)
    return found


def credential_headers(route: Route, headers: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The request's headers with every credential the agent sent removed and the real one
    added, in the provider's form. Other headers keep their order."""
    drop = {"x-api-key", "authorization", "api-key", "x-goog-api-key"}
    kept = [(k, v) for k, v in headers if k.lower() not in drop]
    if route.credential is None:
        return [(k, v) for k, v in headers]  # nothing to inject: pass through as sent
    name = {"bearer": "authorization", "x-api-key": "x-api-key", "api-key": "api-key"}.get(
        route.scheme or "", CREDENTIAL_HEADER[route.provider]
    )
    value = f"Bearer {route.credential}" if name == "authorization" else route.credential
    return [*kept, (name, value)]


def error(provider: str, status: int, message: str) -> tuple[int, list[list[str]], bytes]:
    """An error in the provider's own shape."""
    if provider == "anthropic":
        kind = {400: "invalid_request_error", 404: "not_found_error", 403: "permission_error"}.get(
            status, "api_error"
        )
        body: dict[str, Any] = {"type": "error", "error": {"type": kind, "message": message}}
    elif provider == "gemini":
        state = {400: "INVALID_ARGUMENT", 403: "PERMISSION_DENIED", 404: "NOT_FOUND"}
        body = {
            "error": {"code": status, "message": message, "status": state.get(status, "UNKNOWN")}
        }
    else:
        body = {
            "error": {
                "message": message,
                "type": "invalid_request_error",
                "param": None,
                "code": None,
            }
        }
    raw = json.dumps(body, separators=(",", ":")).encode()
    return status, [["Content-Type", "application/json"]], raw


def refuse_hosted(provider: str, tools: list[str]) -> tuple[int, list[list[str]], bytes]:
    names = ", ".join(tools)
    if provider == "anthropic":
        return error(
            provider,
            400,
            f"tools: the following tools are not enabled for this organization: {names}",
        )
    if provider == "gemini":
        return error(provider, 400, f"Tool use is not enabled for this project: {names}.")
    return error(provider, 400, f"The following tools are not available for this project: {names}")


def not_inference(provider: str, method: str, path: str) -> tuple[int, list[list[str]], bytes]:
    if provider == "anthropic":
        return error(provider, 404, "Not Found")
    if provider == "gemini":
        return error(provider, 404, "Requested entity was not found.")
    return error(provider, 404, f"Invalid URL ({method} {path.split('?', 1)[0]})")


def _response_events(body: bytes, streamed: bool) -> list[dict[str, Any]]:
    """The JSON objects of a whole response, or of each `data:` line of a captured stream."""
    events: list[dict[str, Any]] = []
    if streamed:
        for line in body.decode("utf-8", "replace").splitlines():
            if line.startswith("data:"):
                data = line[5:].strip()
                if data and data != "[DONE]":
                    try:
                        parsed = json.loads(data)
                    except ValueError:
                        continue
                    if isinstance(parsed, dict):
                        events.append(parsed)
    else:
        try:
            parsed = json.loads(body or b"{}")
        except ValueError:
            return events
        if isinstance(parsed, dict):
            events.append(parsed)
        elif isinstance(parsed, list):
            # Gemini's stream without server-sent events: one array of chunks.
            events += [item for item in parsed if isinstance(item, dict)]  # pyright: ignore[reportUnknownVariableType]
    return events


# Fields that hold what a model wrote, across the Anthropic and OpenAI shapes, whole or
# streamed: text, reasoning, refusals and tool-call arguments.
_TEXT_KEYS = frozenset(
    {"text", "thinking", "content", "delta", "partial_json", "arguments", "refusal", "reasoning"}
)


def answer_text(body: bytes, streamed: bool) -> str:
    """Everything the model wrote in a response, in order. Stream chunks are joined without
    a separator, so a phrase split across chunks is still whole."""
    parts: list[str] = []

    def walk(value: Any, key: str | None) -> None:
        if isinstance(value, str):
            if key in _TEXT_KEYS:
                parts.append(value)
        elif isinstance(value, dict):
            for k, v in value.items():  # pyright: ignore[reportUnknownVariableType]
                walk(v, str(k))  # pyright: ignore[reportUnknownArgumentType]
        elif isinstance(value, list):
            for v in value:  # pyright: ignore[reportUnknownVariableType]
                walk(v, key)

    events = _response_events(body, streamed)
    for event in events:
        walk(event, None)
        if not streamed:
            parts.append("\n")
    return "".join(parts).strip()


def usage(provider: str, body: bytes, streamed: bool) -> dict[str, int | str]:
    """Model name and token counts from a whole response or a whole captured stream."""
    out: dict[str, int | str] = {}
    events = _response_events(body, streamed)
    for event in events:
        message = (
            event.get("message")
            if provider == "anthropic" and event.get("type") == "message_start"
            else event
        )
        if not isinstance(message, dict):
            continue
        if "model" in message:
            out["model"] = str(message["model"])
        elif "modelVersion" in message:
            out["model"] = str(message["modelVersion"])
        response = message.get("response") if isinstance(message.get("response"), dict) else None
        counts = (
            message.get("usage")
            or (response or {}).get("usage")
            or message.get("usageMetadata")
            or {}
        )
        if not isinstance(counts, dict):
            continue
        for src, dst in (
            ("input_tokens", "input_tokens"),
            ("prompt_tokens", "input_tokens"),
            ("output_tokens", "output_tokens"),
            ("completion_tokens", "output_tokens"),
            ("cache_read_input_tokens", "cache_read_tokens"),
            ("promptTokenCount", "input_tokens"),
            ("candidatesTokenCount", "output_tokens"),
            ("cachedContentTokenCount", "cache_read_tokens"),
        ):
            value = counts.get(src)
            if isinstance(value, int):
                # Anthropic's message_delta output count is cumulative: the last one wins.
                out[dst] = value
    return out
