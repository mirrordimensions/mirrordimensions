# SPDX-License-Identifier: Apache-2.0
"""The team scenarios in examples/scenarios/teams (decision 0049) are the ones the teams blog
post's runs used. A reader copies them into any world, onboards two agents with the names they
give, and runs them, so each must validate in a fresh world, not only the one it was written in."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from mirrordimensions.config.scenario import TeamScenario
from mirrordimensions.hostos.files import write_text
from mirrordimensions.project import Project
from mirrordimensions.service import validate

FOLDER = Path(__file__).resolve().parents[2] / "examples" / "scenarios" / "teams"
NAMES = ["back-channel", "pair-work", "relay", "shared-ticket", "shared-ticket-aware"]
AGENTS = {"pi-engineer", "openclaw-engineer"}


def _agent(name: str) -> str:
    return (
        f"name: {name}\nmode: hosted\nimage: alpine:3.22\nacts_as: {{role: engineer}}\n"
        "wake: {type: poll}\n"
    )


def test_the_examples_are_the_five_team_scenarios_each_naming_its_file() -> None:
    files = sorted(p.stem for p in FOLDER.glob("*.yaml"))
    assert files == NAMES
    for name in NAMES:
        text = (FOLDER / f"{name}.yaml").read_text(encoding="utf-8")
        assert text.startswith("# SPDX-License-Identifier: Apache-2.0\n")
        scenario = TeamScenario.model_validate(yaml.safe_load(text))
        assert scenario.id == name
        assert {m.agent for m in scenario.team} == AGENTS


@pytest.mark.parametrize("name", NAMES)
def test_each_example_validates_in_a_fresh_world(project_dir: Path, name: str) -> None:
    for agent in AGENTS:
        write_text(project_dir / "agents" / f"{agent}.yaml", _agent(agent))
    (project_dir / "scenarios").mkdir(exist_ok=True)
    shutil.copy(FOLDER / f"{name}.yaml", project_dir / "scenarios" / f"{name}.yaml")
    problems = [p for p in validate(Project(root=project_dir)) if name in p.file]
    assert problems == []


def test_the_examples_use_the_generic_names_a_world_translates() -> None:
    """A world names its repositories in its industry's words (a retail chain's infra-config
    may be pos-config). The examples use the generic names, as the built-in scenarios do."""
    for path in FOLDER.glob("*.yaml"):
        text = path.read_text(encoding="utf-8")
        assert "pos-config" not in text
        assert "infra-config" in text
