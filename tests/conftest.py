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
