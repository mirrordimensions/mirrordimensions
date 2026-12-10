# SPDX-License-Identifier: Apache-2.0
"""The model services catalog: where each one's API lives and how it takes a key.

A model route needs a host, the API's path on it, the shape of that API and the way the
key is sent. For the common services those are facts someone would otherwise look up, so
they are kept here (`model_services.yaml`) and `mirror model add <service>` writes the
route from them.

Every entry was read from the service's own documentation, and records when and where
(`checked`, `sources`). An entry that could not be checked is left out: a wrong host or
header gives a set-up that fails in a way that looks like the user's mistake.

Only services a route can reach are listed: an API in Anthropic's, OpenAI's or Gemini's
shape, with a key or token in a header. The cloud platforms are here through the endpoints
of theirs that take one (Azure OpenAI's v1 API, Amazon Bedrock's API keys, Vertex AI's
OpenAI-compatible endpoint with an access token); their signed and older APIs are not.
"""

from __future__ import annotations

from fnmatch import fnmatchcase
from functools import cache
from importlib.resources import files
from typing import Any, Literal

from pydantic import BaseModel, Field
from ruamel.yaml import YAML

from mirrordimensions.errors import MirrorError

Api = Literal["anthropic", "openai", "gemini", "aws-bedrock", "google-vertex"]
DEFAULT_SCHEME = {
    "anthropic": "x-api-key",
    "openai": "bearer",
    "gemini": "x-goog-api-key",
    "aws-bedrock": "bearer",
    "google-vertex": "bearer",
}


class Also(BaseModel, extra="forbid"):
    """Another API the same service offers on the same host."""

    api: Api
    base_path: str = Field("/v1", pattern=r"^(/[A-Za-z0-9._~-]+)*$")
    scheme: Literal["bearer", "x-api-key", "x-goog-api-key"] | None = None


TrainingStatus = Literal["no", "opt-in", "account", "yes", "unknown"]


class Training(BaseModel, extra="forbid"):
    """Whether a service trains its models on what it is sent (decision 0050).

    `no`: never, by its terms. `opt-in`: only if the account opts in. `account`: depends
    on the account's plan or settings. `yes`: by default. `unknown`: its terms have not
    been read here yet.
    """

    status: TrainingStatus = "unknown"
    # Models of the service that are trained on when its others are not, by name pattern
    # (fnmatch, case ignored). The gateway refuses them.
    trained_models: list[str] = Field(default_factory=list[str])
    # Added to every inference request's JSON body: the service's own setting for keeping
    # a request out of training. Merged over what the agent sent.
    request: dict[str, Any] = Field(default_factory=dict[str, Any])
    # What a developer turns off or checks in their account.
    account: str = ""
    checked: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    sources: list[str] = Field(default_factory=list[str])

    def trains(self, model: str) -> bool:
        """Whether this model is one the service trains on when others are not."""
        name = model.strip().lower()
        return any(fnmatchcase(name, p.lower()) for p in self.trained_models)


class Service(BaseModel, extra="forbid"):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    name: str
    api: Api
    # Empty for a gateway a company hosts itself: its host is asked for.
    host: str = Field(
        pattern=r"^([a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+)?$"
    )
    base_path: str = Field("/v1", pattern=r"^(/[A-Za-z0-9._~-]+)*$")
    scheme: Literal["bearer", "x-api-key", "x-goog-api-key", "api-key"]
    # For a host that is the customer's own: the form it takes, shown when it is asked for.
    host_form: str = ""
    # The API's path holds the customer's own names (a project, a region): it is asked for.
    path_form: str = ""
    key_env: str = Field(pattern=r"^[A-Z][A-Z0-9_]*$")
    key_prefix: str | None = None
    # Other APIs on the same host: one route then serves a client of either kind.
    also: list[Also] = Field(default_factory=list[Also])
    checked: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    sources: list[str] = Field(min_length=1)
    notes: str = ""
    training: Training = Field(default_factory=Training)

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
                f"{self.name} has no one address: its host is your own.",
                f"The host has the form {self.host_form}."
                if self.host_form
                else "The route needs the gateway's own host name.",
                f"Run: mirror model add {self.id} --host <your host name>",
            )
        credential: dict[str, str] = {"from_env": key_env or self.key_env}
        if (scheme or self.scheme) != DEFAULT_SCHEME[self.api] or (scheme and self.also):
            # Written too when a scheme is asked for on a host with several APIs: it then
            # holds for each of them, where each would otherwise use its own.
            credential["scheme"] = scheme or self.scheme
        route: dict[str, object] = {
            "name": name or self.id,
            "provider": self.api,
            "host": where,
            "credential": credential,
        }
        if self.path_form and base_path is None:
            raise MirrorError(
                f"{self.name} serves its API under a path with your own names in it.",
                f"The path has the form {self.path_form}.",
                f"Run: mirror model add {self.id} --base-path <that path, filled in>",
            )
        path = self.base_path if base_path is None else base_path
        if path != "/v1":
            route["base_path"] = path
        others: list[dict[str, str]] = []
        for other in self.also:
            entry: dict[str, str] = {"provider": other.api}
            if other.base_path != "/v1":
                entry["base_path"] = other.base_path
            # A scheme given for the whole route holds for every API on it.
            if scheme is None and other.scheme and other.scheme != DEFAULT_SCHEME[other.api]:
                entry["scheme"] = other.scheme
            others.append(entry)
        if others:
            route["also"] = others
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


SELF_HOSTED = Training(status="no", account="The model runs on a server of your own.")


def training_for(provider: str, host: str) -> Training:
    """The training terms for a route: the catalog's for its host, `no` for a model on a
    server of the developer's own, and `unknown` for a host the catalog does not list."""
    if provider == "self-hosted":
        return SELF_HOSTED
    service = by_host(host)
    return service.training if service is not None else Training()
