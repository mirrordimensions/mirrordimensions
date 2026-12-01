# SPDX-License-Identifier: Apache-2.0
"""One world uses the engine at a time. Every world's sandbox has the same container names,
so a second world that builds, starts or runs while the first is doing so takes the
containers from under it. This lock makes the second one wait its turn, and say why."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from mirrordimensions.errors import LockHeldError, MirrorError
from mirrordimensions.hostos.dirs import data_dir
from mirrordimensions.hostos.lock import ProjectLock
from mirrordimensions.project import Project


def lock_dir() -> Path:
    """Where the engine's lock is kept: with the engine's own files, for every world."""
    return data_dir() / "engine-use"


@contextmanager
def engine_in_use(project: Project, operation: str) -> Generator[None]:
    """Hold the engine for one world's operation. Refused, naming who has it, while
    another world's is in progress."""
    lock = ProjectLock(lock_dir(), f"{operation}` in {project.root.name}, `{project.root}")
    try:
        lock.acquire()
    except LockHeldError as held:
        raise MirrorError(
            "The engine is busy with another world.",
            f"{held.why} One world uses the engine at a time: starting this one now would "
            "take the containers from under that one.",
            "Wait for it to finish, then run this again.",
        ) from held
    try:
        yield
    finally:
        lock.release()
