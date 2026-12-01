# SPDX-License-Identifier: Apache-2.0
"""One world uses the engine at a time, and a container that vanishes is explained."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from docker.errors import NotFound

from mirrordimensions.engine.docker_api import Docker
from mirrordimensions.errors import MirrorError
from mirrordimensions.project import Project
from mirrordimensions.service import engine_use, init_project, load_project


def _two(tmp_path: Path) -> tuple[Project, Project]:
    for name in ("northfield", "kestrel"):
        init_project(tmp_path / name, seed=48213)
    return load_project(tmp_path / "northfield"), load_project(tmp_path / "kestrel")


def test_a_second_world_waits_its_turn_and_is_told_who_has_the_engine(tmp_path: Path) -> None:
    first, second = _two(tmp_path)
    with engine_use.engine_in_use(first, "build"):
        with pytest.raises(MirrorError) as refused, engine_use.engine_in_use(second, "run"):
            pass
        assert refused.value.what == "The engine is busy with another world."
        assert "`mirror build` in northfield" in refused.value.why
        assert (
            str(first.root) in refused.value.why
            and "takes the containers" not in refused.value.what
        )
        assert "Wait for it to finish" in refused.value.fix
    # Free again once the first is done, for either world.
    with engine_use.engine_in_use(second, "run"):
        pass
    with engine_use.engine_in_use(first, "up"):
        pass


def test_every_operation_in_the_engine_holds_it() -> None:
    # Wherever a world takes its own lock to work in the engine, it takes the engine's too:
    # building, resetting, saving a snapshot, starting, stopping, applying and running.
    import re

    source = Path(engine_use.__file__).parent
    taken: dict[str, int] = {}
    for file in sorted(source.glob("*.py")):
        text = file.read_text(encoding="utf-8")
        for own in re.finditer(r'ProjectLock\(project\.state_dir, "([a-z]+)"\)', text):
            if file.name == "runlog.py":  # it only asks whether a run holds the lock
                continue
            after = text[own.end() : own.end() + 120]
            assert f'engine_in_use(project, "{own.group(1)}")' in after, (file.name, own.group(1))
            taken[own.group(1)] = taken.get(own.group(1), 0) + 1
    assert set(taken) == {"build", "reset", "snapshot", "up", "down", "apply", "run"}


def test_a_container_that_is_gone_is_explained_not_dumped() -> None:
    class Gone:
        def get(self, name: str) -> Any:
            raise NotFound(f"No such container: {name}")

    class Client:
        containers = Gone()

    docker: Any = Docker.__new__(Docker)
    docker._client = Client()
    with pytest.raises(MirrorError) as told:
        docker.exec("ops-01", ["true"])
    assert told.value.what == "The sandbox's container ops-01 is gone."
    assert "another world took over the engine" in told.value.why
    assert "mirror up" in told.value.fix and "mirror world create --resume" in told.value.fix
