# SPDX-License-Identifier: Apache-2.0
"""Copy twin volumes to and from snapshot volumes, without leaving the engine.

A throwaway helper container with no network mounts the live volume and its snapshot and
copies one onto the other. Twins are stopped while their volumes are copied, so the copy is
consistent. Snapshots never cross to the host; the project keeps only their index.

Every world's volumes have the same names, so a snapshot's volumes carry a label saying
which world saved them. Removing a snapshot leaves a volume another world has since saved
over, and restoring refuses one that is no longer this world's.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from mirrordimensions.engine.docker_api import ContainerSpec, Docker
from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos.files import read_json, write_text

WORLD_LABEL = "com.mirrordimensions.world"  # as on the sandbox's containers
BASE = "base"  # the snapshot every run starts from
HELPER_IMAGE = "alpine:3.22@sha256:49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f"


class SnapshotInfo(BaseModel):
    name: str
    volumes: list[str]
    digest: str
    created: str
    seconds: float


def snapshot_volume(name: str, volume: str) -> str:
    return f"snap-{name}-{volume}"


def _copy(docker: Docker, source: str, target: str) -> str:
    """Make `target` an exact copy of `source`; return a digest of the copied tree."""
    spec = ContainerSpec(
        name=f"ops-sync-{hashlib.sha256(target.encode()).hexdigest()[:8]}",
        image=HELPER_IMAGE,
        command=[
            "sh",
            "-c",
            "set -e; rm -rf /dst/..?* /dst/.[!.]* /dst/* ; cp -a /src/. /dst/; "
            "cd /dst && find . -type f -exec sha256sum {} + | sort | sha256sum | cut -c1-16",
        ],
        network_mode="none",
        networks={},
        volumes={source: "/src", target: "/dst"},
        cap_add=["CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID"],
    )
    docker.pull(HELPER_IMAGE)
    docker.create(spec)
    docker.start(spec.name)
    result = docker.wait(spec.name, timeout_s=600)
    docker.remove(spec.name)
    if result.exit_code != 0:
        raise MirrorError(
            "Copying a volume failed.",
            f"{source} -> {target}: {result.output.strip()[-200:]}",
            "Free disk in the engine (mirror engine status) and try again.",
        )
    return result.output.strip().splitlines()[-1] if result.output.strip() else ""


_NAME = re.compile(r"[a-z][a-z0-9-]{0,30}")


def check_new_name(name: str, existing: list[str]) -> None:
    """Refuse a name a user may not save a snapshot under. The name goes into engine volume
    names and file names, which differ in case rules by host, and `base` is the one every
    run starts from: only building the world makes it."""
    if name.casefold() == BASE:
        raise MirrorError(
            "The base snapshot is not saved over.",
            "Every run starts from it, and only building the world makes it.",
            "Save under another name: mirror snapshot save <name>",
        )
    if not _NAME.fullmatch(name):
        raise MirrorError(
            f"{name!r} cannot be a snapshot's name.",
            "A name is lowercase letters, digits and dashes, starting with a letter, "
            "at most 31 characters.",
            "Choose another: mirror snapshot save before-cleanup",
        )
    clash = next((n for n in existing if n.casefold() == name.casefold() and n != name), None)
    if clash:
        raise MirrorError(
            f"{name!r} is the same name as the snapshot {clash!r} ignoring case.",
            "macOS and Windows cannot hold files whose names differ only in case.",
            "Choose another name.",
        )


def read_index(index: Path) -> dict[str, Any]:
    return (
        read_json(index, f"Remove {index} and build the world again: mirror world create")
        if index.is_file()
        else {}
    )


def _owner(docker: Docker, volume: str) -> str | None:
    """The world a snapshot volume belongs to: "" for one saved before worlds were
    recorded, None when the engine has no such volume."""
    labels = docker.volume_labels(volume)
    return None if labels is None else labels.get(WORLD_LABEL, "")


def _claim(docker: Docker, volume: str, world: str) -> None:
    """Make the snapshot volume this world's: one left by another world, or saved before
    worlds were recorded, is replaced, since a volume's labels cannot be changed."""
    owner = _owner(docker, volume)
    if owner == world:
        return
    if owner is not None:
        docker.remove_volume(volume)
    docker.create_volume(volume, {WORLD_LABEL: world})


def save(
    docker: Docker,
    name: str,
    volumes: list[str],
    containers: list[str],
    index: Path,
    world: str,
) -> SnapshotInfo:
    started = time.time()
    for c in containers:
        docker.stop(c)
    # Drop the old entry first: a copy that fails half-way would leave it pointing at
    # volumes that are part old, part new. A save that fails then leaves no snapshot.
    current = read_index(index)
    if current.pop(name, None) is not None:
        write_text(index, json.dumps(current, indent=2, sort_keys=True) + "\n")
    for v in volumes:
        _claim(docker, snapshot_volume(name, v), world)
    digests = [_copy(docker, v, snapshot_volume(name, v)) for v in volumes]
    info = SnapshotInfo(
        name=name,
        volumes=volumes,
        digest=hashlib.sha256("".join(digests).encode()).hexdigest()[:16],
        created=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        seconds=round(time.time() - started, 1),
    )
    current = read_index(index)
    current[name] = info.model_dump()
    write_text(index, json.dumps(current, indent=2, sort_keys=True) + "\n")
    return info


def restore(
    docker: Docker, name: str, index: Path, containers: list[str], world: str | None = None
) -> float:
    current = read_index(index)
    if name not in current:
        raise MirrorError(
            f"No snapshot called {name!r}.",
            f"Snapshots: {', '.join(current) or 'none'}.",
            "Run: mirror build, or mirror snapshot list",
        )
    info = SnapshotInfo.model_validate(current[name])
    for volume in info.volumes:
        # Mounting a volume that is not there makes an empty one, and the restore would
        # then empty the system without a word.
        owner = _owner(docker, snapshot_volume(name, volume))
        if owner is None or (world is not None and owner not in ("", world)):
            whose = "is no longer in the engine" if owner is None else f"is now {owner}'s"
            raise MirrorError(
                f"The snapshot {name!r} cannot be restored.",
                f"Its copy of {volume} {whose}: every world's volumes have the same names, "
                "and the engine was set up again or another world was built since.",
                "Build this world again: mirror world create",
            )
    started = time.time()
    for c in containers:
        docker.stop(c)
    for volume in info.volumes:
        _copy(docker, snapshot_volume(name, volume), volume)
    return time.time() - started


class Removed(BaseModel):
    """What removing a snapshot did."""

    name: str
    volumes: list[str] = []  # removed from the engine
    left: list[str] = []  # another world has saved over these since; they are its own


def remove(docker: Docker, name: str, index: Path, world: str) -> Removed:
    """Remove a snapshot: its volumes in the engine, its entry and its saved dump."""
    current = read_index(index)
    if name not in current:
        raise MirrorError(
            f"No snapshot called {name!r}.",
            f"Snapshots: {', '.join(current) or 'none'}.",
            "Run: mirror snapshot list",
        )
    info = SnapshotInfo.model_validate(current[name])
    done = Removed(name=name)
    for volume in info.volumes:
        target = snapshot_volume(name, volume)
        owner = _owner(docker, target)
        if owner is None:
            continue
        if owner not in ("", world):
            done.left.append(target)
            continue
        docker.remove_volume(target)
        done.volumes.append(target)
    del current[name]
    write_text(index, json.dumps(current, indent=2, sort_keys=True) + "\n")
    (index.parent / f"{name}.dump.json").unlink(missing_ok=True)
    return done
