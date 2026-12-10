# SPDX-License-Identifier: Apache-2.0
"""Whether the model a run calls may be trained on what the world sends it (decision 0050).

A model maker that trains on mirror worlds could build models that recognise them. Each
model service's terms are in the catalog (`training`). Before a run, a route to a service
that trains by default is refused unless the developer says otherwise, and one whose terms
depend on the account, or have not been read, is named with what to check. The result
records which it was.
"""

from __future__ import annotations

from pydantic import BaseModel

from mirrordimensions.catalog import models as model_services
from mirrordimensions.catalog.models import TrainingStatus
from mirrordimensions.config.manifest import ModelRoute
from mirrordimensions.errors import MirrorError

FLAG = "--allow-training-provider"


class RouteTraining(BaseModel):
    route: str
    host: str
    status: TrainingStatus
    account: str = ""
    checked: str | None = None
    allowed: bool = False  # a route that trains by default, run because the developer said so


def of_route(route: ModelRoute) -> RouteTraining:
    terms = model_services.training_for(route.provider, route.host)
    return RouteTraining(
        route=route.name,
        host=route.host,
        status=terms.status,
        account=terms.account,
        checked=terms.checked,
    )


def guard(route: ModelRoute, allow: bool) -> RouteTraining:
    """The route's training terms; refused when its service trains by default and the
    developer has not allowed it."""
    found = of_route(route)
    if found.status == "yes":
        if not allow:
            raise MirrorError(
                f"The model route {route.name} goes to a service that trains its models on "
                "what it is sent.",
                f"A run would send this world to {route.host}, and a model trained on mirror "
                "worlds can learn to recognise them. " + (found.account or ""),
                f"Use another route, or run with {FLAG} if you accept that.",
            )
        found.allowed = True
    return found


def caution(found: RouteTraining) -> str | None:
    """A line to show before a run, or None when the service does not train on calls."""
    if found.status == "unknown":
        return (
            f"{found.route} ({found.host}): whether this service trains on what it is sent "
            "has not been checked. Read its terms before sending it a world."
        )
    if found.status == "account":
        return f"{found.route} ({found.host}) trains or not by your account. {found.account}"
    if found.status == "yes":
        return f"{found.route} ({found.host}) trains on what it is sent; run as you allowed."
    return None
