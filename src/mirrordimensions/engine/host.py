# SPDX-License-Identifier: Apache-2.0
"""The host engine driver: Docker Engine and gVisor directly on a Linux host (opt-in).

The operator installs and runs Docker and gVisor; setup checks them and names any fix.
The boundary is `host`: an escape from gVisor lands on the machine itself.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from mirrordimensions.engine.base import (
    DockerEndpoint,
    EgressEntry,
    EngineStatus,
    LanSeal,
    ModelFront,
    Resources,
    UpdateOutcome,
    egress_allow_commands,
    lan_seal_script,
    model_front_script,
)
from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos.info import host_arch

SOCKET = Path("/var/run/docker.sock")


def _incomplete() -> MirrorError:
    # Nothing here installs the edge firewall (provision.sh runs only in the engine VM), so
    # a world on this driver could not be sealed. Refuse until it does.
    return MirrorError(
        "The host driver is not complete: it does not set up the edge firewall.",
        "Without that firewall a world cannot be sealed, so the mirror will not run one on "
        "this machine's own Docker.",
        "Use the engine VM: mirror engine setup",
    )


class HostEngine:
    name = "host"

    def setup(self, resources: Resources, on_step: object = None) -> EngineStatus:
        del resources, on_step
        raise _incomplete()

    def start(self, on_step: object = None) -> EngineStatus:
        del on_step
        raise _incomplete()

    def stop(self) -> None:
        """The host's Docker is the operator's to stop."""

    def destroy(self) -> None:
        """Nothing was created on the host by setup."""

    def docker_endpoint(self) -> DockerEndpoint:
        return DockerEndpoint(url=f"unix://{SOCKET}")

    def update(self) -> UpdateOutcome:
        raise MirrorError(
            "The host engine has no guest of its own to update.",
            "It is Docker Engine on this Linux host, whose packages are yours to manage.",
            "Update the host with its package manager, with no run going.",
        )

    def set_egress_allow(self, entries: list[EgressEntry]) -> None:
        # Host mode runs the firewall on this machine; changing it needs passwordless sudo.
        for command in egress_allow_commands(entries):
            done = subprocess.run(
                ["sudo", "-n", *command], capture_output=True, text=True, check=False
            )
            if done.returncode != 0:
                raise MirrorError(
                    "This machine's firewall refused the model routes.",
                    (done.stderr or done.stdout).strip()[-300:],
                    "Allow passwordless sudo for nft, or use the engine VM (mirror engine setup).",
                )

    def set_model_fronts(self, front: ModelFront | None) -> None:
        # Host mode changes this machine's routes and the gateway's namespace: root again.
        done = subprocess.run(
            ["sudo", "-n", "sh", "-c", model_front_script(front)],
            capture_output=True,
            text=True,
            check=False,
        )
        if done.returncode != 0:
            raise MirrorError(
                "This machine refused the model hosts' routes.",
                (done.stderr or done.stdout).strip()[-300:],
                "Allow passwordless sudo for ip, nft and nsenter, or use the engine VM "
                "(mirror engine setup).",
            )

    def set_lan_seal(self, seal: LanSeal | None) -> None:
        # Host mode changes this machine's firewall: root again.
        done = subprocess.run(
            ["sudo", "-n", "sh", "-c", lan_seal_script(seal)],
            capture_output=True,
            text=True,
            check=False,
        )
        if done.returncode != 0:
            raise MirrorError(
                "This machine refused the rule that keeps workstations apart.",
                (done.stderr or done.stdout).strip()[-300:],
                "Allow passwordless sudo for ip, nft and nsenter, or use the engine VM "
                "(mirror engine setup).",
            )

    def clock_offset(self) -> float:
        return 0.0

    def status(self) -> EngineStatus:
        try:
            done = subprocess.run(
                [
                    "docker",
                    "-H",
                    f"unix://{SOCKET}",
                    "info",
                    "--format",
                    "{{json .Runtimes}}|{{.ServerVersion}}|{{.KernelVersion}}",
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
        except (OSError, subprocess.SubprocessError):  # no docker program, or it hangs
            return EngineStatus(driver=self.name, state="absent", boundary="host")
        if done.returncode != 0:
            return EngineStatus(driver=self.name, state="absent", boundary="host")
        runtimes, version, kernel = [*done.stdout.strip().split("|"), "", "", ""][:3]
        versions = {"docker": version, "kernel": kernel}
        if '"runsc"' in runtimes:
            versions["runsc"] = "registered"
        arch = host_arch()
        return EngineStatus(
            driver=self.name,
            state="running",
            arch=arch if arch != "other" else None,
            boundary="host",
            versions=versions,
            clock_offset_s=0.0,
        )
