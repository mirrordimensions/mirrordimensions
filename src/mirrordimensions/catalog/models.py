# SPDX-License-Identifier: Apache-2.0
"""The model services catalog: where each one's API lives and how it takes a key.

A model route needs a host, the API's path on it, the shape of that API and the way the
key is sent. For the common services those are facts someone would otherwise look up, so
they are kept here (`model_services.yaml`) and `mirror model add <service>` writes the
route from them.

Every entry was read from the service's own documentation, and records when and where
(`checked`, `sources`). An entry that could not be checked is left out: a wrong host or
header gives a set-up that fails in a way that looks like the user's mistake.

Only services a route can reach today are listed: an API in Anthropic's or OpenAI's shape,
with the key in a header. Services that sign each request (AWS Bedrock) or use short-lived
tokens (Google Vertex AI) need more than a route and are not here yet.
"""

from __future__ import annotations

from functools import cache
from importlib.resources import files
from typing import Literal

from pydantic import BaseModel, Field
from ruamel.yaml import YAML

from mirrordimensions.errors import MirrorError

Api = Literal["anthropic", "openai"]
DEFAULT_SCHEME = {"anthropic": "x-api-key", "openai": "bearer"}


class Service(BaseModel, extra="forbid"):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    name: str
    api: Api
    # Empty for a gateway a company hosts itself: its host is asked for.
    host: str = Field(
        pattern=r"^([a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+)?$"
    )
    base_path: str = Field("/v1", pattern=r"^(/[A-Za-z0-9._~-]+)*$")
    scheme: Literal["bearer", "x-api-key"]
    key_env: str = Field(pattern=r"^[A-Z][A-Z0-9_]*$")
    key_prefix: str | None = None
    checked: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    sources: list[str] = Field(min_length=1)
    notes: str = ""

    def route(
        self,
        name: str | None = None,
        host: str | None = None,
        key_env: str | None = None,
        scheme: str | None = None,
        base_path: str | None = None,
    ) -> dict[str, object]:
        """The model route for mirror.yaml. Only what differs from the provider's own
        defaults is written, so a route reads as short as it can."""
        where = host or self.host
        if not where:
            raise MirrorError(
                f"{self.name} has no fixed address: it is a gateway someone hosts.",
                "The route needs the gateway's own host name.",
                f"Run: mirror model add {self.id} --host <your gateway's host name>",
            )
        credential: dict[str, str] = {"from_env": key_env or self.key_env}
        if (scheme or self.scheme) != DEFAULT_SCHEME[self.api]:
            credential["scheme"] = scheme or self.scheme
        route: dict[str, object] = {
            "name": name or self.id,
            "provider": self.api,
            "host": where,
            "credential": credential,
        }
        path = self.base_path if base_path is None else base_path
        if path != "/v1":
            route["base_path"] = path
        return route


@cache
def services() -> tuple[Service, ...]:
    text = files("mirrordimensions.catalog").joinpath("model_services.yaml").read_text("utf-8")
    data = YAML(typ="safe").load(text)  # pyright: ignore[reportUnknownMemberType]
    found = tuple(Service.model_validate(item) for item in data["services"])
    return tuple(sorted(found, key=lambda s: s.name.lower()))


def get(service_id: str) -> Service:
    wanted = service_id.strip().lower()
    for service in services():
        if service.id == wanted:
            return service
    near = [s.id for s in services() if wanted[:3] and s.id.startswith(wanted[:3])]
    raise MirrorError(
        f"No model service called {service_id!r} in the catalog.",
        ("Close to it: " + ", ".join(near) + "." if near else f"It lists {len(services())}."),
        "Run: mirror model list. A service that is not listed can still be written by hand "
        "in mirror.yaml (docs/agent-file.md).",
    )


def by_host(host: str) -> Service | None:
    for service in services():
        if service.host and service.host == host.lower():
            return service
    return None
