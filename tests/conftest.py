# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from pathlib import Path

import pytest

from mirrordimensions.service import init_project

GOLDEN_SEED = 48213


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    """A freshly initialized project with the golden seed."""
    root = tmp_path / "northfield-ops"
    init_project(root, seed=GOLDEN_SEED)
    return root


@pytest.fixture(autouse=True)
def no_company_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Tests never read or write this computer's own company network setting."""
    from mirrordimensions.engine import outbound

    file = tmp_path / "config" / outbound.FILE
    monkeypatch.setattr(outbound, "path", lambda: file)
    return file


@pytest.fixture(autouse=True)
def own_engine_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Tests never take this computer's own engine lock: a world being built here while the
    tests run is not in their way, nor they in its."""
    from mirrordimensions.service import engine_use

    folder = tmp_path / "engine-use"
    monkeypatch.setattr(engine_use, "lock_dir", lambda: folder)
    return folder


@pytest.fixture(autouse=True)
def no_engine(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No test reaches the engine unless it is marked `integration`.

    The engine on a developer's computer may be holding a world of theirs. A test that
    opened it through the real code (an endpoint that runs the checks, builds or starts a
    run) would act in that sandbox, and a test that only read its state would pass or fail
    by what that computer happens to be running.

    So for every other test this computer has no engine: the folders the mirror keeps one
    in are empty ones of the test's own, as on a machine where none was ever set up, and
    opening the engine's Docker API is refused outright. Tests that need Docker stand in
    their own; one that needs the real engine says so with the marker, and is not run by
    default."""
    if request.node.get_closest_marker("integration") is not None:
        return
    import importlib

    from mirrordimensions.engine import docker_api
    from mirrordimensions.errors import MirrorError

    data = tmp_path / "no-engine" / "data"
    vm = tmp_path / "no-engine" / "vm"
    for module, names in (
        ("mirrordimensions.engine.lima", ("data_dir", "engine_vm_dir")),
        ("mirrordimensions.engine.wsl", ("data_dir",)),
        ("mirrordimensions.engine.registry", ("data_dir",)),
        ("mirrordimensions.service.engine", ("data_dir", "engine_vm_dir")),
        ("mirrordimensions.service.engine_use", ("data_dir",)),
    ):
        found = importlib.import_module(module)
        for name in names:
            assert hasattr(found, name), f"{module} no longer takes {name} from hostos.dirs"
            monkeypatch.setattr(found, name, (lambda: data) if name == "data_dir" else (lambda: vm))

    def refuse(self: object, *args: object, **kwargs: object) -> None:
        raise MirrorError(
            "A test reached for the engine.",
            "Only tests marked integration may; this one would act in whatever sandbox is up.",
            "Stand in for Docker in the test, or mark it: @pytest.mark.integration",
        )

    monkeypatch.setattr(docker_api.Docker, "__init__", refuse)
