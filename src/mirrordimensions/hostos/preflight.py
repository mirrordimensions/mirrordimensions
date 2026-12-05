# SPDX-License-Identifier: Apache-2.0
"""What this computer must offer before an engine can be made on it.

A company's computer is often locked down in ways that only show half-way through setup:
no virtual machines, too little disk, no Rosetta, a network client that carries every
connection through the company. Each check here asks the operating system one question,
changes nothing, and says what to do. None needs a network.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from mirrordimensions.hostos.info import host_arch, host_os

Outcome = Literal["ok", "note", "warn", "fail"]


class Item(BaseModel):
    name: str
    outcome: Outcome
    detail: str = ""
    fix: str = ""


ROSETTA_RUNTIME = "/Library/Apple/usr/libexec/oah/libRosettaRuntime"
# Below this, the engine's Linux, Docker and a first world's images do not fit.
DISK_NEEDED_GB = 8
DISK_COMFORTABLE_GB = 30
# Programs that carry this computer's connections through a company's network, by a part
# of the name their process runs under. They are named to the person, never contacted.
NETWORK_CLIENTS: dict[str, str] = {
    "zscaler": "Zscaler",
    "zstunnel": "Zscaler",
    "netskope": "Netskope",
    "stagentsvc": "Netskope",
    "globalprotect": "GlobalProtect",
    "pangps": "GlobalProtect",
    "vpnagentd": "Cisco Secure Client",
    "cisco secure client": "Cisco Secure Client",
    "anyconnect": "Cisco Secure Client",
    "forticlient": "FortiClient",
    "fortitray": "FortiClient",
    "pulsesecure": "Ivanti Secure Access",
    "ivanti secure access": "Ivanti Secure Access",
    "cloudflare warp": "Cloudflare WARP",
    "warp-svc": "Cloudflare WARP",
    "forcepoint": "Forcepoint",
}


def _run(command: list[str], timeout: float = 10) -> tuple[int, str] | None:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.returncode, done.stdout


def virtualization(driver: str) -> Item:
    """Whether this computer lets a program start a virtual machine."""
    name = "Virtual machines are allowed"
    system = host_os()
    if driver == "host":
        return Item(name=name, outcome="ok", detail="not needed: the host driver uses none")
    if system == "macos":
        asked = _run(["/usr/sbin/sysctl", "-n", "kern.hv_support"])
        return hypervisor_item(asked[1] if asked and asked[0] == 0 else None)
    if system == "linux":
        return kvm_item(Path("/dev/kvm"))
    if system == "windows":
        if shutil.which("wsl.exe") is None:
            return Item(
                name=name,
                outcome="fail",
                detail="wsl.exe was not found",
                fix="Install WSL (wsl --install, as an administrator) or ask your IT team "
                "to: the engine runs as a WSL distribution of its own.",
            )
        return Item(name=name, outcome="ok", detail="WSL is installed")
    return Item(name=name, outcome="warn", detail=f"cannot tell on {system}")


def hypervisor_item(answer: str | None) -> Item:
    """macOS: `kern.hv_support` is 1 where the Hypervisor framework can be used."""
    name = "Virtual machines are allowed"
    if answer is None:
        return Item(name=name, outcome="warn", detail="the system did not say")
    if answer.strip() == "1":
        return Item(name=name, outcome="ok", detail="the Hypervisor framework is available")
    return Item(
        name=name,
        outcome="fail",
        detail="macOS reports no hypervisor support (kern.hv_support is 0)",
        fix="This Mac is itself a virtual machine, or virtualization is switched off for "
        "it. The engine needs a Mac that can run virtual machines; ask your IT team.",
    )


def _is_virtual_machine(cpuinfo: Path) -> bool:
    """Linux marks a processor it runs on under a hypervisor with the `hypervisor` flag."""
    try:
        lines = cpuinfo.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return False
    return any(
        line.startswith("flags") and "hypervisor" in line.partition(":")[2].split()
        for line in lines
    )


def kvm_item(device: Path, cpuinfo: Path = Path("/proc/cpuinfo")) -> Item:
    """Linux: the lima driver starts its VM with KVM, through /dev/kvm."""
    name = "Virtual machines are allowed"
    if not device.exists():
        if _is_virtual_machine(cpuinfo):
            return Item(
                name=name,
                outcome="fail",
                detail=f"{device} does not exist, and this machine is itself a virtual machine",
                fix="A rented server is usually one. Choose a size that offers nested "
                "virtualization and switch it on, or a bare-metal one "
                "(docs/running-on-a-server.md). Or use Docker on this machine: "
                "mirror engine setup --driver host",
            )
        return Item(
            name=name,
            outcome="fail",
            detail=f"{device} does not exist",
            fix="Switch on virtualization in the firmware settings and load the kvm "
            "module, or use Docker on this machine: mirror engine setup --driver host",
        )
    if not os.access(device, os.R_OK | os.W_OK):
        return Item(
            name=name,
            outcome="fail",
            detail=f"you may not open {device}",
            fix="Add yourself to the kvm group (sudo usermod -aG kvm $USER), sign in "
            "again, then run setup.",
        )
    return Item(name=name, outcome="ok", detail="KVM is available")


def rosetta() -> Item | None:
    """Apple Silicon: Rosetta runs the systems that publish only an x64 image."""
    if host_os() != "macos" or host_arch() != "arm64":
        return None
    return rosetta_item(Path(ROSETTA_RUNTIME).exists())


def rosetta_item(installed: bool) -> Item:
    name = "Rosetta is installed"
    if installed:
        return Item(name=name, outcome="ok")
    return Item(
        name=name,
        outcome="warn",
        detail="not installed; systems that publish only an x64 image need it",
        fix="Run: softwareupdate --install-rosetta --agree-to-license (if your company "
        "blocks it, ask your IT team).",
    )


def disk(folder: Path, engine_disk_gb: int) -> Item:
    """Free space where the engine's files go. Its disk grows as it fills, up to its size."""
    name = "Enough free disk"
    at = folder
    while not at.exists() and at != at.parent:
        at = at.parent
    try:
        free = shutil.disk_usage(at).free // 2**30
    except OSError as exc:
        return Item(name=name, outcome="warn", detail=f"cannot read {at}: {exc}")
    return disk_item(free, engine_disk_gb, at)


def disk_item(free_gb: int, engine_disk_gb: int, at: Path) -> Item:
    name = "Enough free disk"
    said = f"{free_gb} GB free at {at}"
    if free_gb < DISK_NEEDED_GB:
        return Item(
            name=name,
            outcome="fail",
            detail=f"{said}; the engine and a first world need about {DISK_NEEDED_GB} GB",
            fix="Free some space, then run setup again.",
        )
    if free_gb < min(DISK_COMFORTABLE_GB, engine_disk_gb):
        return Item(
            name=name,
            outcome="warn",
            detail=f"{said}; the engine's disk can grow to {engine_disk_gb} GB as worlds "
            "and runs are kept",
            fix="Enough to start. Free more before keeping many worlds or snapshots.",
        )
    return Item(name=name, outcome="ok", detail=said)


def total_memory_gb() -> int | None:
    """This computer's memory, where it can be read without extra tools."""
    system = host_os()
    if system == "macos":
        asked = _run(["/usr/sbin/sysctl", "-n", "hw.memsize"])
        if asked and asked[0] == 0 and asked[1].strip().isdigit():
            return int(asked[1]) // 2**30
        return None
    if system == "linux":
        try:
            return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // 2**30
        except (ValueError, OSError):
            return None
    return None


def memory_item(total_gb: int | None, engine_gb: int) -> Item | None:
    if total_gb is None:
        return None
    name = "Enough memory"
    said = f"{total_gb} GB in this computer, {engine_gb} GB for the engine"
    if total_gb < engine_gb + 2:
        return Item(
            name=name,
            outcome="fail",
            detail=said,
            fix=f"Give the engine less: mirror engine setup --memory {max(2, total_gb - 4)}"
            " (4 GB runs a small world slowly).",
        )
    if total_gb < engine_gb + 6:
        return Item(
            name=name,
            outcome="warn",
            detail=said,
            fix="It will run; close other heavy programs during a run.",
        )
    return Item(name=name, outcome="ok", detail=said)


def process_names() -> list[str]:
    """The names of running programs, for spotting a company's network client."""
    if host_os() == "windows":
        asked = _run(["tasklist.exe", "/fo", "csv", "/nh"], timeout=20)
        if not asked or asked[0] != 0:
            return []
        return [line.split('","')[0].strip('"') for line in asked[1].splitlines() if line]
    asked = _run(["/bin/ps", "-axo", "comm="])
    if not asked or asked[0] != 0:
        return []
    return [line.strip() for line in asked[1].splitlines() if line.strip()]


def network_clients(names: list[str]) -> list[str]:
    found: list[str] = []
    for name in names:
        lowered = name.lower()
        for part, label in NETWORK_CLIENTS.items():
            if part in lowered and label not in found:
                found.append(label)
    return sorted(found)


def network_client_item(found: list[str]) -> Item:
    if not found:
        return Item(name="No company network client", outcome="ok", detail="none seen running")
    return Item(
        name="A company network client is running",
        outcome="note",
        detail=f"{', '.join(found)}: it may carry this computer's connections "
        "through your company's network, which can block or re-sign setup's downloads",
        fix="Run: mirror engine network. If it reports blocked hosts or replaced "
        "certificates, see docs/restricted-networks.md.",
    )
