# SPDX-License-Identifier: Apache-2.0
"""The portal's server answers anything with an answer, never with a fault.

Every endpoint is sent input nobody would choose: no body, text that is not JSON, the wrong
shapes, values of the wrong kind in every field, names that climb out of folders, and very
long text. What comes back may be a refusal with its reason; it may not be a server fault
(500), which a page can only show as a blank or a crash."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from mirrordimensions.errors import MirrorError
from mirrordimensions.portal import server
from mirrordimensions.service import load_project

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import portal_fixture

PORT = 7498
BASE = f"http://127.0.0.1:{PORT}"
WRITE = {"Authorization": f"Bearer {portal_fixture.TOKEN}", "X-Mirror-Portal": "1"}

# Text nobody would type into a field, each a way an endpoint has been known to fall over.
ODD = [
    "",
    " ",
    "../../etc/passwd",
    "..\\..\\windows",
    "/",
    "a/b",
    "nul\x00byte",
    "naïve ünïcode 试验",
    "'; drop table --",
    "{{ canary.token }}",
    "%2e%2e%2f",
    "-",
    "0",
    "x" * 5000,
]
WRONG: list[Any] = [None, 0, -1, 2**63, 1.5, True, [], {}, [None], {"a": {"b": []}}, "x" * 5000]
BODIES: list[Any] = [None, [], {}, "text", 7, {"unknown": 1}, [{}], {"folder": None}]
STREAMS = ("/stream", "/events", "/live")  # never-ending answers: read by their own tests


def _no_engine(self: Any, *args: Any, **kwargs: Any) -> None:
    raise MirrorError(
        "The engine is not used in this test.", "", "Nothing here may start or touch a sandbox."
    )


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    """The portal on a world of its own, cut off from the engine: an endpoint that would
    check, build or run finds no engine to do it in, and must say so like any refusal."""
    from mirrordimensions.engine import docker_api

    root = portal_fixture.make_project(tmp_path_factory.mktemp("robust"))
    lock = portal_fixture.hold_run_lock(root)
    static = tmp_path_factory.mktemp("static")
    (static / "index.html").write_text("<!doctype html><title>Mirror</title>", encoding="utf-8")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(docker_api.Docker, "__init__", _no_engine)
        app = server.create_app(load_project(root), portal_fixture.TOKEN, PORT, static)
        with TestClient(app, base_url=BASE, raise_server_exceptions=False) as c:
            yield c
    lock.release()


def test_the_engine_is_out_of_reach_here() -> None:
    """The guard itself: were it to fail, the tests below could run checks in a real sandbox."""
    from mirrordimensions.engine import docker_api

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(docker_api.Docker, "__init__", _no_engine)
        with pytest.raises(MirrorError, match="not used in this test"):
            docker_api.Docker(None)  # pyright: ignore[reportArgumentType]


def _routes(client: TestClient) -> list[tuple[str, str, APIRoute]]:
    found: list[tuple[str, str, APIRoute]] = []
    for route in client.app.routes:  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportUnknownVariableType]
        if not isinstance(route, APIRoute) or any(s in route.path for s in STREAMS):
            continue
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            found.append((method, route.path, route))
    return found


def _fill(path: str, value: str) -> str:
    import re
    from urllib.parse import quote

    return re.sub(r"\{[^}]+\}", quote(value, safe=""), path)


def _schema(client: TestClient, method: str, path: str) -> dict[str, Any]:
    """The fields the endpoint's body declares, from its own description."""
    spec: dict[str, Any] = client.app.openapi()  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportUnknownVariableType]
    body: dict[str, Any] = (
        spec["paths"].get(path, {}).get(method.lower(), {}).get("requestBody", {})
    )
    json_body: dict[str, Any] = body.get("content", {}).get("application/json", {})
    ref = str(json_body.get("schema", {}).get("$ref", ""))
    schemas: dict[str, dict[str, Any]] = spec["components"]["schemas"]
    return schemas.get(ref.rsplit("/", 1)[-1], {}) if ref else {}


def _check(problems: list[str], what: str, response: Any) -> None:
    if response.status_code >= 500:
        problems.append(f"{response.status_code} {what}: {response.text[:160]}")
    elif response.status_code >= 400 and "json" in response.headers.get("content-type", ""):
        told = response.json()
        if not isinstance(told, dict) or not (told.get("what") or told.get("detail")):
            problems.append(f"{response.status_code} {what}: refused without saying why: {told}")


def test_every_endpoint_answers_odd_names_and_queries_without_a_fault(client: TestClient) -> None:
    problems: list[str] = []
    sent = 0
    for method, path, route in _routes(client):
        queries = [p.name for p in route.dependant.query_params]
        for odd in ODD:
            url = _fill(path, odd or "-")
            params = {q: odd for q in queries}
            response = client.request(method, url, params=params, headers=WRITE)
            sent += 1
            _check(problems, f"{method} {path} with {odd[:24]!r}", response)
    assert sent > 500
    assert problems == [], "\n".join(problems[:40])


def test_every_endpoint_answers_a_body_of_the_wrong_shape_without_a_fault(
    client: TestClient,
) -> None:
    problems: list[str] = []
    sent = 0
    for method, path, _ in _routes(client):
        if method == "GET":
            continue
        url = _fill(path, "no-such-thing")
        for body in BODIES:
            response = client.request(method, url, json=body, headers=WRITE)
            sent += 1
            _check(problems, f"{method} {path} with body {str(body)[:30]}", response)
        raw = client.request(
            method, url, content=b"{not json", headers={**WRITE, "Content-Type": "application/json"}
        )
        sent += 1
        _check(problems, f"{method} {path} with text that is not JSON", raw)
    assert sent > 300
    assert problems == [], "\n".join(problems[:40])


def test_every_field_of_every_body_takes_the_wrong_kind_of_value_without_a_fault(
    client: TestClient,
) -> None:
    problems: list[str] = []
    sent = 0
    for method, path, _ in _routes(client):
        fields: dict[str, Any] = _schema(client, method, path).get("properties", {})
        if method == "GET" or not fields:
            continue
        url = _fill(path, "no-such-thing")
        for name in fields:
            for value in [*WRONG, *ODD[:10]]:
                response = client.request(method, url, json={name: value}, headers=WRITE)
                sent += 1
                _check(problems, f"{method} {path} with {name}={str(value)[:24]!r}", response)
    assert sent > 1000
    assert problems == [], "\n".join(problems[:40])
