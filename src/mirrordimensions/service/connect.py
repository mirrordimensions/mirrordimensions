# SPDX-License-Identifier: Apache-2.0
"""The local connection for an app on this computer (decision 0036): a desktop app starts
`mirror world connect <mcp-server> --agent <name>` as a local MCP server and speaks to it
over standard input and output; each message is carried to the world's ingress through the
Docker API, signed in as the person the agent acts as.

It is the remote path of decision 0024 without the public address: the same ingress, the
same capture, the same record. No port is opened on this computer, and no reverse proxy
or certificate is needed, since nothing arrives over a network."""

from __future__ import annotations

import json
import os
import urllib.parse
from collections.abc import Callable
from typing import IO, Any, cast

from mirrordimensions.errors import MirrorError
from mirrordimensions.network.ingress_relay import COPIER, unframe
from mirrordimensions.network.sandbox import INGRESS_NAME
from mirrordimensions.project import Project
from mirrordimensions.service import agents as agents_svc

TIMEOUT_S = 120.0  # a tool call that runs several steps in the world
Send = Callable[[dict[str, Any], dict[str, str]], tuple[int, dict[str, str], bytes]]


def request(host: str, path: str, token: str, body: bytes, extra: dict[str, str]) -> bytes:
    """One HTTP request for the ingress, closed after its answer."""
    lines = [
        f"POST {path} HTTP/1.1",
        f"Host: {host}",
        f"Authorization: Bearer {token}",
        "Content-Type: application/json",
        "Accept: application/json, text/event-stream",
        f"Content-Length: {len(body)}",
        "Connection: close",
        *(f"{k}: {v}" for k, v in extra.items()),
    ]
    return ("\r\n".join(lines) + "\r\n\r\n").encode() + body


def parse(raw: bytes) -> tuple[int, dict[str, str], bytes]:
    """Status, headers (lower-case names) and body of an answer read to its end."""
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    try:
        status = int(lines[0].split(" ")[1])
    except (IndexError, ValueError):
        return 502, {}, b""
    headers = {
        k.strip().lower(): v.strip() for k, _, v in (line.partition(":") for line in lines[1:])
    }
    if headers.get("transfer-encoding", "").lower() == "chunked":
        whole = bytearray()
        while body:
            size, _, rest = body.partition(b"\r\n")
            count = int(size.split(b";")[0] or b"0", 16)
            if count == 0:
                break
            whole += rest[:count]
            body = rest[count + 2 :]
        body = bytes(whole)
    return status, headers, body


def complete(raw: bytes) -> bool:
    """Whether an answer has all arrived, so its connection need not be waited on: the
    ingress may keep one open after answering."""
    head, found, body = raw.partition(b"\r\n\r\n")
    if not found:
        return False
    lower = head.lower()
    if b"transfer-encoding: chunked" in lower:
        return body.endswith(b"0\r\n\r\n")
    for line in lower.split(b"\r\n"):
        if line.startswith(b"content-length:"):
            return len(body) >= int(line.split(b":")[1].strip() or b"0")
    return head.split(b" ")[1:2] in ([b"202"], [b"204"])


def replies(headers: dict[str, str], body: bytes) -> list[dict[str, Any]]:
    """The JSON-RPC messages in an answer: one JSON document, or an event stream of them."""
    if not body.strip():
        return []
    if headers.get("content-type", "").startswith("text/event-stream"):
        out: list[dict[str, Any]] = []
        for line in body.decode("utf-8", "replace").splitlines():
            if line.startswith("data:") and line[5:].strip():
                out.append(json.loads(line[5:]))
        return out
    return [json.loads(body)]


def serve(send: Send, source: IO[str], sink: IO[str]) -> None:
    """Carry MCP messages, one JSON document per line, until the app closes its end."""
    session: dict[str, str] = {}
    for line in source:
        if not line.strip():
            continue
        try:
            loaded: Any = json.loads(line)
        except ValueError:
            continue
        if not isinstance(loaded, dict):
            continue
        message = cast(dict[str, Any], loaded)
        id_: Any = message.get("id")
        try:
            status, headers, body = send(message, session)
            if "mcp-session-id" in headers:
                session["Mcp-Session-Id"] = headers["mcp-session-id"]
            answered = replies(headers, body)
        except (OSError, ValueError) as exc:
            status = 502
            found: list[dict[str, Any]] = []
            problem = str(exc) or type(exc).__name__
        else:
            found = answered
            problem = f"The server answered {status}."
        if "method" in message and id_ is None:
            continue  # a notification: nothing is owed
        found = [r for r in found if r.get("jsonrpc") == "2.0"]
        if not any("result" in r or "error" in r for r in found):
            found = [{"jsonrpc": "2.0", "id": id_, "error": {"code": -32000, "message": problem}}]
        for reply in found:
            sink.write(json.dumps(reply, separators=(",", ":")) + "\n")
            sink.flush()


def own_streams() -> tuple[IO[str], IO[str]]:
    """Take this process's standard input and output for the protocol alone. Programs the
    mirror starts to reach its engine inherit both: one would swallow the app's messages,
    another could write into its answers. They are left the null device and standard error."""
    source = os.fdopen(os.dup(0), "r", encoding="utf-8", newline="\n")
    sink = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    os.dup2(2, 1)
    return source, sink


def connect(project: Project, app_id: str, agent_name: str, source: IO[str], sink: IO[str]) -> None:
    """Run the local MCP server for a desktop app until it closes."""
    from mirrordimensions.network import sandbox
    from mirrordimensions.service.sandbox import _docker, world_plan  # pyright: ignore[reportPrivateUsage]

    manifest = agents_svc._manifest(project)  # pyright: ignore[reportPrivateUsage]
    app = next((a for a in manifest.apps if a.id == app_id), None)
    if app is None or app.remote is None or app.serves is None:
        raise MirrorError(
            f"{app_id} is not open to an agent outside the world.",
            "A desktop app comes in through an MCP server opened for it.",
            f"Run: mirror world expose {app_id} --agent {agent_name} --local",
        )
    agent, _ = agents_svc.load_agent(project, agent_name)
    plan = world_plan(project)
    docker, *_ = _docker()
    if not docker.is_running(INGRESS_NAME) or (
        docker.labels(INGRESS_NAME).get(sandbox.LABEL) != plan.world
    ):
        raise MirrorError(
            "This world is not up with its ingress.",
            "The engine holds no sandbox, or another world's.",
            "Run: mirror up",
        )
    _, identities = agents_svc.issue(project, agent)
    identity = identities.get(app_id)
    if identity is None or not identity.token:
        raise MirrorError(
            f"No sign-in was issued for {agent_name} on {app_id}.",
            "",
            f"Run: mirror set grant {agent_name} {app_id} granted",
        )
    address = urllib.parse.urlsplit(
        identity.env.get(f"{app_id.upper().replace('-', '_')}_MCP_URL", "")
    )
    host = address.hostname or app.remote.hostname
    path = address.path or "/mcp"
    token = identity.token

    def send(message: dict[str, Any], extra: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
        stream = docker.exec_socket(INGRESS_NAME, ["python3", "-c", COPIER])
        try:
            stream.sendall(request(host, path, token, json.dumps(message).encode(), extra))
            buffer, whole = bytearray(), bytearray()
            stream.settimeout(TIMEOUT_S)
            while not complete(bytes(whole)) and (chunk := stream.recv(65536)):
                buffer.extend(chunk)
                for payload in unframe(buffer):
                    whole += payload
            return parse(bytes(whole))
        finally:
            stream.close()

    serve(send, source, sink)
