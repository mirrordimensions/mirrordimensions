# SPDX-License-Identifier: Apache-2.0
"""Carrying a prepared engine from one computer to another (decision 0033).

Setting an engine up downloads an operating system, Docker, gVisor and container images.
A strict network can stop any of them. A person who has one working engine can export it
to a file and import it on another of their computers, which then downloads nothing.

**Export** never touches the engine it copies. It copies the engine's disk, starts the
copy as a second, short-lived VM, and cleans the copy: every world, run, volume and
agent image is removed (a stopped gateway holds the model provider's key), then the
person's account, the logs and the VM's own keys. Only the pinned images a first world
needs stay. The cleaned disk is packed (engine/portable.py).

**Import** makes this computer's engine from that disk. On first boot the VM is given a
new identity and this person's account, as any new engine is.

macOS only for now (Lima with Virtualization.framework keeps the disk as one raw file).
"""

from __future__ import annotations

import shutil
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

from docker.errors import DockerException

from mirrordimensions import __version__
from mirrordimensions.engine import pins, portable
from mirrordimensions.engine.base import EngineStatus, Resources
from mirrordimensions.engine.docker_api import Docker
from mirrordimensions.engine.lima import LimaEngine, StepFn, render_config
from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos.files import make_dir, write_text
from mirrordimensions.hostos.info import host_arch, host_os

COPY = "export"  # the short-lived VM an export is cleaned in; as short a name as the engine's
# Run as root inside the copy, detached, because it removes the account that started it.
CLEAN = r"""
import subprocess, getpass
user = getpass.getuser()
steps = [
    "sleep 2",
    f"pkill -KILL -u {user}",
    f"userdel -r -f {user}",
    "rm -rf /home/* /root/.bash_history /root/.cache /tmp/* /var/tmp/*",
    "rm -f /etc/ssh/ssh_host_*",
    "journalctl --rotate",
    "journalctl --vacuum-time=1s",
    "find /var/log -type f -exec truncate -s 0 {} +",
    "cloud-init clean --logs",
    "truncate -s 0 /etc/machine-id",
    "fstrim -av",
    "poweroff",
]
done = subprocess.run(
    ["sudo", "systemd-run", "--unit=prepare-export", "/bin/sh", "-c", "; ".join(steps)],
    capture_output=True, text=True,
)
print("started" if done.returncode == 0 else done.stderr)
"""


def _say(on_step: StepFn, text: str) -> None:
    if on_step:
        on_step(text)


def _supported(engine: object) -> LimaEngine:
    if not isinstance(engine, LimaEngine) or host_os() != "macos":
        raise MirrorError(
            "Exporting and importing an engine works on macOS only for now.",
            "On macOS the engine's disk is one file that can be copied. The Linux and "
            "Windows drivers keep theirs differently, and that is not built yet.",
            "On this computer, set the engine up as usual: mirror engine setup, then mirror "
            "engine fetch. docs/restricted-networks.md has the ways through a strict network.",
        )
    return engine


def _guest_arch() -> pins.GuestArch:
    return "aarch64" if host_arch() == "arm64" else "x86_64"


def _copy_engine(engine: LimaEngine, work: Path) -> LimaEngine:
    copy = LimaEngine(engine.root)
    copy.lima_home = engine.lima_home
    copy.lima_dir = engine.lima_dir
    copy.instance = COPY
    copy.config_path = work / "export.lima.yaml"
    return copy


def clean_images(docker: Docker, keep: list[str]) -> list[str]:
    """Remove everything a person's worlds left in an engine, and every image but `keep`.
    Returns the kept images that are present."""
    client = docker._client  # pyright: ignore[reportPrivateUsage]
    for container in client.containers.list(all=True):
        container.remove(force=True, v=True)
    for volume in client.volumes.list():
        volume.remove(force=True)
    for network in client.networks.list():
        if network.name not in ("bridge", "host", "none"):
            network.remove()
    held: dict[str, str] = {}
    for image in keep:
        try:
            held[str(client.images.get(image).id)] = image
        except DockerException:
            continue
    for image in client.images.list(all=True):
        if str(image.id) in held:
            continue
        names = [*image.attrs.get("RepoTags", []), *image.attrs.get("RepoDigests", [])]
        for name in names or [str(image.id)]:
            try:
                client.images.remove(name, force=True)
            except DockerException:
                continue
    client.images.prune(filters={"dangling": True})
    # Layers left by builds of agent images, which hold a person's own code. A world's
    # browser image still builds without a network: its steps are in the kept base image.
    client.api.prune_builds(all=True)
    return sorted(held.values())


def export(engine: object, dest: Path, keep: list[str], on_step: StepFn = None) -> str:
    """Write a cleaned copy of the engine to `dest` and return its checksum. The engine
    itself, and the worlds in it, are left as they were."""
    engine = _supported(engine)
    status = engine.status()
    if status.state == "absent":
        raise MirrorError(
            "There is no engine to export.",
            "The engine has not been set up on this computer.",
            "Run: mirror engine setup, then mirror engine fetch, then this again.",
        )
    was_running = status.state == "running"
    if was_running:
        running = int(Docker(engine.docker_endpoint()).info().get("ContainersRunning", 0))
        if running:
            raise MirrorError(
                f"{running} container(s) are running in the engine.",
                "The engine is stopped for a moment while its disk is copied, which would "
                "stop a world or a run part-way.",
                "Wait for any run to end, then run: mirror down",
            )
    source = engine.instance_dir / "disk"
    if not source.is_file():
        raise MirrorError(
            "The engine's disk is not where this version expects it.",
            f"No file at {source}.",
            "Report this with the output of: mirror engine status",
        )
    used = source.stat().st_blocks * 512
    free = shutil.disk_usage(engine.root).free
    if free < used * 2:
        raise MirrorError(
            "There is not enough free disk to make the export.",
            f"The engine's disk holds {used >> 30} GB; making a cleaned copy and packing "
            f"it needs about {(used * 2) >> 30} GB free, and {free >> 30} GB is.",
            "Free some space, or remove worlds you no longer need, then try again.",
        )
    work = engine.root / "export"
    shutil.rmtree(work, ignore_errors=True)
    make_dir(work, owner_only=True)
    copy = _copy_engine(engine, work)
    try:
        image = work / "source.raw"
        try:
            if was_running:
                _say(on_step, "Stopping the engine while its disk is copied")
                engine.stop()
            _say(on_step, "Copying the engine's disk")
            # An APFS clone: instant, and it shares blocks with the original until they change.
            done = subprocess.run(
                ["/bin/cp", "-c", str(source), str(image)],
                capture_output=True,
                text=True,
                check=False,
            )
        finally:
            if was_running:  # whatever happened to the copy, the person's engine runs again
                _say(on_step, "Starting the engine again")
                engine.start()
        if done.returncode != 0:
            raise MirrorError(
                "The engine's disk could not be copied.",
                done.stderr.strip()[:200],
                "Check the free space on this disk, then try again.",
            )
        _say(on_step, "Starting the copy, to clean it")
        if copy._instance() is not None:  # pyright: ignore[reportPrivateUsage]
            copy._limactl("delete", "--force", COPY, timeout=300)  # pyright: ignore[reportPrivateUsage]
        resources = Resources(
            cpus=2,
            memory_gb=2,
            disk_gb=(status.resources.disk_gb if status.resources else 0) or 40,
        )
        vm_type = "vz"
        write_text(
            copy.config_path,
            render_config(resources, _guest_arch(), vm_type, prepared=image),
            owner_only=True,
        )
        started = copy._limactl(  # pyright: ignore[reportPrivateUsage]
            "start",
            f"--name={COPY}",
            "--tty=false",
            "--timeout=10m",
            str(copy.config_path),
            timeout=900,
        )
        if started.returncode != 0:
            raise MirrorError(
                "The copy of the engine did not start.",
                started.stderr.strip()[-300:],
                "Run it again; if it repeats, report it with this text.",
            )
        copy._restrict_socket()  # pyright: ignore[reportPrivateUsage]
        _say(on_step, "Removing worlds, runs and agent images from the copy")
        kept = clean_images(Docker(copy.docker_endpoint()), keep)
        guest = copy.status().versions.get("guest", pins.GUEST_OS)
        _say(on_step, "Removing the account, logs and keys from the copy")
        if "started" not in copy.python(CLEAN, []):
            raise MirrorError(
                "The copy of the engine could not be cleaned.",
                "The clean-up did not start inside it.",
                "Run it again; if it repeats, report it.",
            )
        _wait_stopped(copy)
        about = portable.About(
            made=f"{datetime.now(UTC):%Y-%m-%d}",
            mirror=__version__,
            host_os=host_os(),
            arch=host_arch(),
            vm_type=vm_type,
            lima=pins.LIMA_VERSION,
            guest=guest,
            disk_gb=resources.disk_gb,
            images=kept,
        )
        extras: dict[str, Path] = {}
        lima = pins.LIMA_ARCHIVES.get((host_os(), host_arch()))
        if lima and (engine.root / "downloads" / lima[0]).is_file():
            extras[lima[0]] = engine.root / "downloads" / lima[0]
        _say(on_step, f"Packing {dest.name} (a few minutes)")
        return portable.pack(dest, about, copy.instance_dir / "disk", extras, on_step)
    finally:
        if copy._instance() is not None:  # pyright: ignore[reportPrivateUsage]
            copy._limactl("delete", "--force", COPY, timeout=300)  # pyright: ignore[reportPrivateUsage]
        shutil.rmtree(work, ignore_errors=True)


def _wait_stopped(copy: LimaEngine, timeout: float = 300) -> None:
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        inst = copy._instance()  # pyright: ignore[reportPrivateUsage]
        if inst is not None and inst.get("status") != "Running":
            return
        time.sleep(3)
    raise MirrorError(
        "The copy of the engine did not finish cleaning.",
        f"It was still running after {int(timeout)} seconds.",
        "Run it again; if it repeats, report it.",
    )


def check_fits(about: portable.About, src: Path) -> None:
    """Refuse an export this computer cannot run, before unpacking it."""
    here = (host_os(), host_arch())
    if (about.host_os, about.arch) != here:
        raise MirrorError(
            f"The engine in {src.name} was made for {about.host_os} on {about.arch}.",
            f"This computer is {here[0]} on {here[1]}; an engine's disk runs only on the "
            "kind of computer it was made on.",
            "Make the export on a computer of this kind.",
        )


def import_(
    engine: object,
    src: Path,
    resources: Resources,
    on_step: StepFn = None,
    sha256: str | None = None,
) -> EngineStatus:
    """Make this computer's engine from an export. With `sha256`, only if the disk in it
    has that checksum: the one the export printed."""
    engine = _supported(engine)
    about = portable.read_about(src)
    check_fits(about, src)
    if engine.status().state != "absent":
        raise MirrorError(
            "This computer already has an engine.",
            "An import makes the engine; it does not replace one, and the worlds in it.",
            "To replace it: mirror engine destroy, then this again.",
        )
    make_dir(engine.root, owner_only=True)
    make_dir(engine.lima_home, owner_only=True)
    downloads = engine.root / "downloads"
    make_dir(downloads, owner_only=True)
    disk = downloads / "prepared-engine.raw"
    try:
        _say(on_step, f"Unpacking {src.name} (a few minutes)")
        _about, digest = portable.unpack(src, disk, downloads, on_step)
        _say(on_step, f"SHA-256 of the engine's disk: {digest}")
        if sha256 is not None and sha256.lower().removeprefix("sha256:") != digest:
            raise MirrorError(
                f"The engine in {src.name} is not the one that checksum names.",
                f"You gave {sha256}; the disk in the file hashes to {digest}.",
                "Check the checksum the export printed. If it differs, do not use this file.",
            )
        engine.ensure_lima(on_step)
        wanted = resources.model_copy(update={"disk_gb": max(resources.disk_gb, about.disk_gb)})
        write_text(
            engine.config_path,
            render_config(wanted, _guest_arch(), about.vm_type, prepared=disk),
            owner_only=True,
        )
        _say(on_step, "Creating the engine from the export")
        done = engine._limactl(  # pyright: ignore[reportPrivateUsage]
            "start",
            f"--name={engine.instance}",
            "--tty=false",
            "--timeout=15m",
            str(engine.config_path),
            timeout=1200,
        )
        if done.returncode != 0:
            raise engine._provision_error(done.stderr.strip()[-400:])  # pyright: ignore[reportPrivateUsage]
    finally:
        disk.unlink(missing_ok=True)
    return engine.start(on_step)
