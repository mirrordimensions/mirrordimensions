# SPDX-License-Identifier: Apache-2.0
"""Closed agent programs under the owner's conditions (decision 0049): marked, built only
once their maker's terms are accepted, never pushed, never built by the project's CI, and
each run records which version ran."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mirrordimensions.config.agent import Agent
from mirrordimensions.engine.docker_api import Docker, RunOutput
from mirrordimensions.errors import MirrorError
from mirrordimensions.service import agents, programs

ROOT = Path(__file__).resolve().parents[2]
CLOSED = [k for k, s in programs.catalogue().items() if s.closed]


def _agent(program: str, **more: Any) -> Agent:
    return Agent.model_validate(
        {
            "name": "builder",
            "mode": "hosted",
            "program": program,
            "image": "builder:1",
            "build": "/nowhere",
            "acts_as": {"role": "engineer"},
            "wake": {"type": "command", "command": ["/opt/assist/work.sh"]},
            **more,
        }
    )


class _Engine:
    """Stands in for the engine: records what was asked of it."""

    def __init__(self, output: str = "", code: int = 0) -> None:
        self.ran: list[tuple[str, list[str], str | None]] = []
        self.output, self.code = output, code

    def run(self, image: str, command: list[str], *, network: str | None = None) -> RunOutput:
        self.ran.append((image, command, network))
        return RunOutput(exit_code=self.code, output=self.output)


def test_a_closed_program_is_not_built_without_its_terms_accepted() -> None:
    # An agent file written by hand is held to it too: refused before anything is built.
    for key in CLOSED:
        with pytest.raises(MirrorError, match="closed source") as refused:
            agents.ensure_image(_Engine(), _agent(key))  # type: ignore[arg-type]
        assert "terms: accepted" in refused.value.fix
        assert "not legal advice" in refused.value.why


def test_each_run_records_the_program_and_the_version_its_image_holds() -> None:
    engine = _Engine("Muse Code 1.4.28 (1.4.28-R10562.1)\n")
    found = agents.program_version(engine, _agent("muse-code", terms="accepted"))  # type: ignore[arg-type]
    assert found == {"id": "muse-code", "version": "Muse Code 1.4.28 (1.4.28-R10562.1)"}
    # Asked of the image with no network, by the program's own version command.
    assert engine.ran == [("builder:1", ["muse", "--version"], "none")]
    # Not known is not made up; an agent from no program records nothing.
    assert agents.program_version(_Engine("", 1), _agent("pi")) == {"id": "pi"}  # type: ignore[arg-type]
    assert (
        agents.program_version(_Engine(), _agent("pi").model_copy(update={"program": None})) is None
    )  # type: ignore[arg-type]


def test_the_engine_has_no_way_to_push_an_image() -> None:
    # Images of closed programs are never pushed or shared: nothing in the mirror pushes.
    assert not [name for name in dir(Docker) if "push" in name.lower()]
    source = "\n".join(p.read_text("utf-8") for p in (ROOT / "src").rglob("*.py"))
    assert "images.push" not in source and ".push(" not in source


def test_the_projects_ci_never_builds_a_closed_program() -> None:
    workflows = "\n".join(
        p.read_text("utf-8") for p in (ROOT / ".github" / "workflows").glob("*.y*ml")
    )
    for key in CLOSED:
        assert key not in workflows, key
        assert "--accept-terms" not in workflows
    # Nor do the tests: no closed program's download is fetched by any of them.
    for spec in programs.catalogue().values():
        for items in spec.sealed.download.values() if spec.sealed else ():
            for d in items:
                for test in (ROOT / "tests").rglob("*.py"):
                    assert d.url not in test.read_text("utf-8"), (test, d.url)
