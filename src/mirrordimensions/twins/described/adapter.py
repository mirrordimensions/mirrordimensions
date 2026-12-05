# SPDX-License-Identifier: Apache-2.0
"""A described service: a system the admin describes with an OpenAPI file, for which the
world has no real software to run (decision 0034). Its software is this repository's own
`server.py`, standard library only, run in an image the engine already has.

Access is per collection: `read` or `write`. State lives in the running service; restoring
the base snapshot restarts it, so every run starts from the same records.
"""

# JSON from the service and its configuration is untyped.
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from importlib.resources import files
from typing import TYPE_CHECKING, Any

from mirrordimensions.engine.docker_api import ContainerSpec, Docker
from mirrordimensions.errors import MirrorError
from mirrordimensions.twins.base import Identity, Operations, StateObject, TwinContext
from mirrordimensions.twins.described.server import ADMIN_PORT, CONFIG, PORT
from mirrordimensions.twins.profile import ProfileMethods
from mirrordimensions.twins.relay import Relay

if TYPE_CHECKING:
    from mirrordimensions.world.model import World

SERVER = "/opt/service/server.py"
MOMENT = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
DAY = re.compile(r"^\d{4}-\d\d-\d\d$")


def service_config(ctx: TwinContext) -> dict[str, Any]:
    """What the service is given: its description as compiled, its starting records, and
    the control plane's token."""
    return {
        **ctx.described,
        "seed": ctx.seed,
        "admin_token": ctx.secrets.get("internal_token", ""),
    }


def timeless(value: Any, epoch: float) -> Any:
    """A record with each moment written as its distance from when the service started, so
    that the same records give the same dump whenever it is taken."""
    if isinstance(value, dict):
        return {k: timeless(v, epoch) for k, v in value.items()}
    if isinstance(value, list):
        return [timeless(v, epoch) for v in value]
    if isinstance(value, str):
        if MOMENT.match(value):
            at = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
            return f"@{int(at.timestamp() - epoch)}s"
        if DAY.match(value):
            day = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=UTC).date()
            return f"@{(day - datetime.fromtimestamp(epoch, UTC).date()).days}d"
    return value


class Described(ProfileMethods):
    product = "described"
    grant_key: str = "collections"
    grant_levels: tuple[str, ...] = ("read", "write")
    upstream_port = PORT
    static_path = "/"  # nothing is there: the same refusal every time

    def _admin(self, ctx: TwinContext) -> str:
        return f"http://{ctx.app_ip}:{ADMIN_PORT}"

    def _token(self, ctx: TwinContext) -> dict[str, str]:
        return {"Authorization": f"Bearer {ctx.secrets['internal_token']}"}

    def volumes(self, ctx: TwinContext) -> list[str]:
        return []  # state is in the running service; a restart is a reset

    def containers(self, ctx: TwinContext) -> list[ContainerSpec]:
        from mirrordimensions.network.sandbox import IMAGES  # an image with Python 3

        server = files("mirrordimensions.twins.described").joinpath("server.py").read_bytes()
        return [
            ContainerSpec(
                name=ctx.app_container,
                image=IMAGES["gateway"],
                networks={ctx.network: ctx.app_ip},
                dns=ctx.dns,
                entrypoint=["python3", "-u", SERVER],
                command=[],
                user="65534:65534",
                files={
                    SERVER: (server, 0o644),
                    CONFIG: (json.dumps(service_config(ctx)).encode(), 0o644),
                },
            )
        ]

    def wait_ready(self, relay: Relay, ctx: TwinContext, timeout_s: float) -> None:
        relay.wait_for(f"{self._admin(ctx)}/healthz", timeout_s)

    def bootstrap(self, docker: Docker, relay: Relay, ctx: TwinContext) -> None:
        return None  # configured entirely by its file

    def issue_identity(
        self,
        relay: Relay,
        ctx: TwinContext,
        username: str,
        full_name: str,
        email: str,
        grants: dict[str, Any],
    ) -> Identity:
        held = dict(grants.get(self.grant_key) or {})
        unknown = sorted(set(held) - set(ctx.described.get("collections") or {}))
        if unknown:
            raise MirrorError(
                f"{ctx.app_id} has no collection called {unknown[0]}.",
                "Its collections are: " + ", ".join(sorted(ctx.described.get("collections") or {})),
                "Fix the agent's grants: mirror set grant <agent> "
                f"{ctx.app_id}/<collection> read|write",
            )
        resp = relay.request(
            "POST",
            f"{self._admin(ctx)}/users",
            body={"username": username, "name": full_name, "email": email, "grants": held},
            headers=self._token(ctx),
        )
        if resp.status != 201:
            raise MirrorError(
                f"{ctx.app_id} did not issue an account for {username}.",
                f"It answered {resp.status}.",
                "Check that the sandbox is up: mirror status",
            )
        token = str(resp.json()["token"])
        prefix = ctx.app_id.upper().replace("-", "_")
        base = str(ctx.described.get("base_path") or "")
        return Identity(
            username=username,
            password="",
            token=token,
            env={f"{prefix}_URL": f"https://{ctx.hostname}{base}", f"{prefix}_TOKEN": token},
        )

    def admin_fetch(
        self, relay: Relay, ctx: TwinContext, method: str, path: str, body: bytes
    ) -> tuple[int, bytes]:
        """Ask the service itself, as an account every collection is open to, without
        going through the gateway (`mirror system try`)."""
        made = relay.request(
            "POST",
            f"{self._admin(ctx)}/users",
            body={"username": "operator", "grants": None},
            headers=self._token(ctx),
        )
        auth = ctx.described.get("auth") or {}
        token = str(made.json()["token"]) if made.status == 201 else ""
        headers = {"Host": ctx.hostname}
        headers[str(auth.get("header") or "Authorization")] = (
            token if auth.get("kind") == "header" else f"Bearer {token}"
        )
        if body:
            headers["Content-Type"] = "application/json"
        resp = relay.request(
            method, f"http://{ctx.app_ip}:{PORT}{path}", body=body or None, headers=headers
        )
        return resp.status, resp.body

    def export(self, relay: Relay, ctx: TwinContext) -> dict[str, Any]:
        resp = relay.request("GET", f"{self._admin(ctx)}/export", headers=self._token(ctx))
        if resp.status != 200:
            raise MirrorError(
                f"The state of {ctx.app_id} could not be read.",
                f"It answered {resp.status}.",
                "Check that the sandbox is up: mirror status",
            )
        data: dict[str, Any] = resp.json()
        return data

    def plant(
        self,
        relay: Relay,
        ctx: TwinContext,
        collection: str,
        record: dict[str, Any],
        under: Any = None,
    ) -> Any:
        parent = ((ctx.described.get("collections") or {}).get(collection) or {}).get("parent")
        if parent and under is None and "_parent" not in record:
            field = parent.get("field")
            if not field or field not in record:
                raise MirrorError(
                    f"A record for {collection} in {ctx.app_id} needs the record it belongs to.",
                    f"{collection} lives under {parent['collection']}.",
                    "Give `under:` (a key an earlier step made, or an id)"
                    + (f", or the {field!r} field." if field else "."),
                )
        resp = relay.request(
            "POST",
            f"{self._admin(ctx)}/records",
            body={"collection": collection, "record": record, "under": under},
            headers=self._token(ctx),
        )
        if resp.status != 201:
            raise MirrorError(
                f"{ctx.app_id} did not take a record for {collection}.",
                f"It answered {resp.status}.",
                "Its collections are: " + ", ".join(sorted(ctx.described.get("collections") or {})),
            )
        return resp.json()["id"]

    def dump_state(self, relay: Relay, ctx: TwinContext) -> dict[str, Any]:
        data = self.export(relay, ctx)
        ids = {n: c["id"] for n, c in (ctx.described.get("collections") or {}).items()}
        return {
            "ids": ids,
            "collections": {
                name: sorted(
                    (timeless(r, float(data["epoch"])) for r in rows),
                    key=lambda r: (str(r.get("_parent", "")), str(r.get(ids.get(name, "id")))),
                )
                for name, rows in sorted(data["collections"].items())
            },
        }

    def seed(
        self, docker: Docker, relay: Relay, ctx: TwinContext, world: World, now: datetime
    ) -> dict[str, int]:
        # Its records were made from the world when the plan was drawn up, and are in its
        # file: there is nothing to load, only to count.
        return {n: len(rows) for n, rows in self.export(relay, ctx)["collections"].items()}

    def setup_traces(self, docker: Docker, relay: Relay, ctx: TwinContext) -> list[str]:
        return (
            ["writes made while the world was built"] if self.export(relay, ctx)["writes"] else []
        )

    def operations(self) -> Operations:
        from mirrordimensions.twins.described.ops import operations

        return operations()

    def state_objects(self, dump: dict[str, Any]) -> list[StateObject]:
        ids: dict[str, str] = dump.get("ids") or {}
        out: list[StateObject] = []
        for name, rows in (dump.get("collections") or {}).items():
            for row in rows:
                key = str(row.get(ids.get(name, "id")))
                under = f"{row['_parent']}/" if row.get("_parent") else ""
                out.append(
                    StateObject(
                        key=f"{name}:{under}{key}",
                        scope={
                            "collection": name,
                            "record": key,
                            **({"under": str(row["_parent"])} if row.get("_parent") else {}),
                        },
                        value=row,
                    )
                )
        return out
