# SPDX-License-Identifier: Apache-2.0
"""Keeping worlds out of training data (decision 0050): the canary on public material, which
never reaches anything an agent sees, and retired seeds, whose runs may be published."""

from __future__ import annotations

import subprocess
from datetime import date
from pathlib import Path

import pytest
from test_onboard import (  # pyright: ignore[reportMissingImports, reportUnknownVariableType]
    project,  # noqa: F401  (the fixture)
)
from typer.testing import CliRunner

from mirrordimensions.cli.app import app
from mirrordimensions.errors import MirrorError
from mirrordimensions.project import Project
from mirrordimensions.service import retired
from mirrordimensions.world.denylist import CANARY, CANARY_GUID, findings

ROOT = Path(__file__).resolve().parents[2]
# The owner's own document, edited outside these changes; it gets the canary when next
# committed.
NOT_YET = {"docs/constitution.md"}


def _tracked(pattern: str) -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", pattern], cwd=ROOT, capture_output=True, text=True, check=True
    )
    return out.stdout.split()


def test_every_public_document_carries_the_canary() -> None:
    public = [
        f for f in _tracked("*.md") if not f.startswith(("src/", ".github/")) and f not in NOT_YET
    ]
    assert len(public) > 50
    missing = [f for f in public if CANARY_GUID not in (ROOT / f).read_text(encoding="utf-8")]
    assert not missing, f"add the canary line to: {missing}"


def test_nothing_an_agent_reads_carries_it() -> None:
    package = ROOT / "src" / "mirrordimensions"
    carriers = [
        p.relative_to(ROOT).as_posix()
        for p in package.rglob("*")
        if p.is_file()
        and "node_modules" not in p.parts
        and p.suffix in {".md", ".yaml", ".yml", ".txt", ".json", ".html"}
        and CANARY_GUID in p.read_text(encoding="utf-8", errors="ignore")
    ]
    assert not carriers


def test_the_canary_is_a_tell_wherever_the_lint_looks() -> None:
    assert CANARY_GUID in findings(f"Weekly notes. {CANARY}")
    assert CANARY_GUID in findings(f"ref {CANARY_GUID.upper()}")


def test_a_retired_seed_is_recorded_once_and_its_world_is_not_run_again(
    project: Project,  # noqa: F811
) -> None:
    first = retired.retire(project, 48213, 'blog post "comparing agents"', date(2026, 12, 9))
    again = retired.retire(project, 48213, "another reason", date(2026, 12, 10))
    assert again == first
    assert retired.load(project).seeds == [first]
    assert retired.is_retired(project, 7) is None
    with pytest.raises(MirrorError, match="seed 48213 is retired") as caught:
        retired.refuse_if_retired(project, 48213)
    assert "company.seed" in caught.value.fix
    retired.refuse_if_retired(project, 7)  # another seed runs


def test_mirror_world_retire_retires_the_seed_mirror_yaml_names(project: Project) -> None:  # noqa: F811
    result = CliRunner().invoke(
        app, ["--project", str(project.root), "world", "retire", "--why", "published runs"]
    )
    assert result.exit_code == 0, result.output
    assert "Seed 48213 is retired" in result.output
    entry = retired.is_retired(project, 48213)
    assert entry is not None and entry.why == "published runs"


def test_a_broken_file_of_retired_seeds_says_how_to_fix_it(project: Project) -> None:  # noqa: F811
    (project.root / retired.FILE).write_text("seeds: [{seed: many}]\n", encoding="utf-8")
    with pytest.raises(MirrorError, match="not a list of retired seeds"):
        retired.load(project)
