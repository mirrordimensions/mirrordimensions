# SPDX-License-Identifier: Apache-2.0
"""The contract every engine driver meets (plug-in group `mirrordimensions.engines`)."""

from __future__ import annotations

import ipaddress
import re
from datetime import date
from typing import Literal, Protocol

from pydantic import BaseModel, Field


class Resources(BaseModel):
    cpus: int
    memory_gb: int
    disk_gb: int


class DockerEndpoint(BaseModel):
    url: str
    tls_dir: str | None = None


class EngineStatus(BaseModel):
    driver: str
    state: Literal["absent", "stopped", "running", "broken"]
    arch: Literal["arm64", "x64", "other"] | None = None
    boundary: Literal["dedicated-vm", "shared-vm", "host"] | None = None
    versions: dict[str, str] = {}
    resources: Resources | None = None
    clock_offset_s: float | None = None


# Updates are installed when asked, never by themselves (provision.sh). After this many
# days without one, `mirror doctor` and `mirror engine status` say so.
UPDATE_DAYS = 14


class UpdateOutcome(BaseModel):
    upgraded: list[str] = Field(description="Packages updated, as `name version`")
    reboot_required: bool = Field(description="A new kernel or library waits for a restart")
    kernel: str = ""


def update_age_days(versions: dict[str, str], today: date) -> int | None:
    """Days since the engine's packages were last updated, from `versions["updated"]`."""
    try:
        return (today - date.fromisoformat(versions.get("updated", ""))).days
    except ValueError:
        return None


def update_note(versions: dict[str, str], today: date) -> str | None:
    """A sentence when the engine is due an update or a restart, else None."""
    age = update_age_days(versions, today)
    if versions.get("reboot") == "yes":
        return (
            "The engine installed updates that take effect when it restarts: "
            "mirror engine stop, then mirror engine start (with no run going)."
        )
    if age is not None and age > UPDATE_DAYS:
        return (
            f"The engine's packages were last updated {age} days ago. "
            "Bring the sandbox down and run: mirror engine update"
        )
    return None


EgressEntry = tuple[str, str, int]  # (source subnet, destination address, TCP port)


def egress_allow_commands(entries: list[EgressEntry]) -> list[list[str]]:
    """nft commands that make the edge's allow set exactly `entries`. Flushed first, so the
    set is never wider than asked; between the two commands it is empty (fails closed)."""
    commands = [["nft", "flush", "set", "inet", "edge", "egress_allow"]]
    if entries:
        elements = ", ".join(f"{src} . {dst} . {port}" for src, dst, port in sorted(set(entries)))
        commands.append(
            ["nft", "add", "element", "inet", "edge", "egress_allow", f"{{ {elements} }}"]
        )
    return commands


FRONT_TABLE = 4047  # the engine's routing table for model hosts (decision 0047)
_BRIDGE = re.compile(r"^br-[0-9a-f]{12}$")


class ModelFront(BaseModel):
    """Where the agents' traffic for a model host's public address is delivered: the
    gateway on the agents' network (decision 0047)."""

    bridge: str  # the agents' network's bridge in the engine, br-<network id>
    gateway_pid: int  # the gateway's process, whose network namespace answers
    gateway_ip: str  # the gateway's address on the agents' network
    addresses: list[str]  # the model hosts' public IPv4 addresses


def model_front_script(front: ModelFront | None) -> str:
    """A root shell script that makes the engine's model fronts exactly `front`: none when
    it is None. Everything is cleared first, so a front is never wider than asked; if a step
    fails, the agent's connection fails and is recorded, it is never sent out."""
    lines = [
        "set -e",
        f"while ip -4 rule del table {FRONT_TABLE} 2>/dev/null; do :; done",
        f"ip -4 route flush table {FRONT_TABLE} 2>/dev/null || true",
        # The agent must never be told of another next hop.
        "sysctl -qw net.ipv4.conf.all.send_redirects=0 net.ipv4.conf.default.send_redirects=0",
    ]
    if front is None or not front.addresses:
        return "\n".join(lines) + "\n"
    if not _BRIDGE.match(front.bridge) or front.gateway_pid <= 1:
        raise ValueError(f"not a sandbox bridge and gateway: {front.bridge}, {front.gateway_pid}")
    gateway = str(ipaddress.IPv4Address(front.gateway_ip))
    addresses = sorted({str(ipaddress.IPv4Address(a)) for a in front.addresses})
    if not all(ipaddress.IPv4Address(a).is_global for a in addresses):
        raise ValueError(f"a model front must be a public address: {addresses}")
    elements = ", ".join(addresses)
    lines += [
        f"sysctl -qw net.ipv4.conf.{front.bridge}.send_redirects=0",
        # In the gateway's namespace: port 443 for those addresses goes to its own listener,
        # and nothing for them is ever forwarded on.
        f"nsenter -t {front.gateway_pid} -n nft -f - <<'NFT'",
        "table ip front",
        "delete table ip front",
        "table ip front {",
        f"  set fronts {{ type ipv4_addr; elements = {{ {elements} }} }}",
        "  chain pre {",
        "    type nat hook prerouting priority dstnat; policy accept;",
        "    ip daddr @fronts tcp dport 443 redirect",
        "  }",
        "  chain onward {",
        "    type filter hook forward priority 0; policy accept;",
        "    ip daddr @fronts drop",
        "  }",
        "}",
        "NFT",
    ]
    for address in addresses:
        lines += [
            f"ip -4 route replace {address}/32 via {gateway} dev {front.bridge} "
            f"table {FRONT_TABLE}",
            f"ip -4 rule add pref {FRONT_TABLE} iif {front.bridge} to {address}/32 "
            f"ipproto tcp dport 443 table {FRONT_TABLE}",
        ]
    return "\n".join(lines) + "\n"


class Engine(Protocol):
    name: str

    def setup(self, resources: Resources) -> EngineStatus: ...
    def start(self) -> EngineStatus: ...
    def stop(self) -> None: ...
    def status(self) -> EngineStatus: ...
    def destroy(self) -> None: ...
    def docker_endpoint(self) -> DockerEndpoint: ...
    def clock_offset(self) -> float: ...
    def set_egress_allow(self, entries: list[EgressEntry]) -> None: ...
    def set_model_fronts(self, front: ModelFront | None) -> None: ...
    def update(self) -> UpdateOutcome: ...
