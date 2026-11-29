# SPDX-License-Identifier: Apache-2.0
"""One question to the world's own model, from this computer.

The discriminator is the only part of the control plane that calls a model. It uses a model
route from `mirror.yaml` and the key that route names in the user's environment, exactly
what the gateway would use, and sends only what the command showed before it was confirmed.
The key is never printed, logged or kept.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from mirrordimensions.config.manifest import ModelRoute
from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos.tls import outbound_context

# The strongest judge is the fairest test; the user can name another.
DEFAULT_MODEL = {"anthropic": "claude-opus-5-5"}
SUPPORTED = ("anthropic", "openai", "self-hosted")

# Room for a reply. A current model reasons before it answers, and that reasoning counts
# against the limit: with only room for a letter, the letter never comes.
ANSWER_TOKENS = 2048

Send = Callable[[str, dict[str, str], bytes], bytes]


def _post(url: str, headers: dict[str, str], body: bytes) -> bytes:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=120, context=outbound_context()) as response:  # noqa: S310
            return response.read()
    except urllib.error.HTTPError as exc:
        said = exc.read().decode("utf-8", errors="replace")[:300]
        raise MirrorError(
            f"The model refused the request ({exc.code}).",
            said or "It gave no reason.",
            "Check the model's name (--model) and that the route's key is valid.",
        ) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise MirrorError(
            "The model could not be reached.",
            f"{url.split('/v1/')[0]}: {exc}",
            "Check this computer's connection, or the address of a self-hosted model.",
        ) from None


def endpoint(route: ModelRoute) -> str:
    if route.provider == "anthropic":
        return f"https://{route.host}/v1/messages"
    if route.provider == "self-hosted":
        return f"http://{route.upstream}/v1/chat/completions"
    return f"https://{route.host}/v1/chat/completions"


def check(route: ModelRoute, model: str | None) -> str:
    """The model to ask, or a refusal that says what to change."""
    if route.provider not in SUPPORTED:
        raise MirrorError(
            f"The discriminator cannot use a {route.provider} route yet.",
            f"Route {route.name!r} is {route.provider}; it can use {', '.join(SUPPORTED)}.",
            "Name another route with --route, or add one to mirror.yaml.",
        )
    chosen = model or DEFAULT_MODEL.get(route.provider)
    if not chosen:
        raise MirrorError(
            "Which model should judge?",
            f"Route {route.name!r} ({route.provider}) has no usual model.",
            "Name it: --model <the model's id>.",
        )
    return chosen


def ask(
    route: ModelRoute,
    key: str | None,
    model: str,
    prompt: str,
    limit: int = ANSWER_TOKENS,
    send: Send = _post,
) -> tuple[str, int | None]:
    """The model's reply to one prompt, and the input tokens it counted, if it said."""
    headers = {"content-type": "application/json"}
    body: dict[str, Any] = {"model": model, "messages": [{"role": "user", "content": prompt}]}
    if route.provider == "anthropic":
        headers["anthropic-version"] = "2023-06-01"
        if key:
            headers["x-api-key"] = key
        body["max_tokens"] = limit
    elif key:
        headers["authorization"] = f"Bearer {key}"
    raw = send(endpoint(route), headers, json.dumps(body).encode())
    try:
        reply: Any = json.loads(raw)
        if route.provider == "anthropic":
            parts = [b.get("text", "") for b in reply["content"] if b.get("type") == "text"]
            return "".join(parts), reply.get("usage", {}).get("input_tokens")
        text = reply["choices"][0]["message"]["content"] or ""
        return str(text), reply.get("usage", {}).get("prompt_tokens")
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise MirrorError(
            "The model's reply was not in the form its provider documents.",
            raw.decode("utf-8", errors="replace")[:200],
            "Check that the route's provider in mirror.yaml matches the service behind it.",
        ) from None
