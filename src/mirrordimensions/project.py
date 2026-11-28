# SPDX-License-Identifier: Apache-2.0
"""Locate a project directory: the folder holding `mirror.yaml`."""

from __future__ import annotations

import secrets
from pathlib import Path

from pydantic import BaseModel

from mirrordimensions.errors import NotAProjectError

MANIFEST = "mirror.yaml"
STATE_DIR = ".mirror"

# A new world's seed: 16 digits, about 53 bits. Every value is a whole number JavaScript holds
# exactly (below 2**53), so the portal shows and sends it back unchanged (decision 0031).
_SEED_LOW = 10**15
_SEED_SPAN = 8 * 10**15


def draw_seed() -> int:
    """A seed for a new world, from the operating system's random source and nothing else:
    never the computer's hardware, its name or the time (decision 0031)."""
    return _SEED_LOW + secrets.randbelow(_SEED_SPAN)


class Project(BaseModel):
    root: Path

    @property
    def manifest_path(self) -> Path:
        return self.root / MANIFEST

    @property
    def state_dir(self) -> Path:
        return self.root / STATE_DIR

    @property
    def agents_dir(self) -> Path:
        return self.root / "agents"

    @property
    def scenarios_dir(self) -> Path:
        return self.root / "scenarios"


def find_project(start: Path) -> Project:
    """The nearest folder at or above `start` that holds a manifest."""
    start = start.resolve()
    for folder in (start, *start.parents):
        if (folder / MANIFEST).is_file():
            return Project(root=folder)
    raise NotAProjectError(str(start))
