# SPDX-License-Identifier: Apache-2.0
"""Atomic state files, snapshot names and saves, the run lock, the collector, and clones."""

from __future__ import annotations

import json
import stat
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos import files
from mirrordimensions.hostos.lock import ProjectLock
from mirrordimensions.network.events import Collector
from mirrordimensions.snapshot import volumes as snap


def test_write_text_replaces_whole_and_leaves_no_temporary(tmp_path: Path) -> None:
    target = tmp_path / "a" / "state.json"
    files.write_text(target, "one\r\ntwo\n")
    files.write_text(target, "three\n")
    assert target.read_bytes() == b"three\n"
    assert [p.name for p in target.parent.iterdir()] == ["state.json"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_owner_only_file_is_never_wider_than_0600(tmp_path: Path) -> None:
    target = tmp_path / "secret.json"
    files.write_text(target, "x\n", owner_only=True)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_a_cut_short_state_file_is_a_refusal_naming_it(tmp_path: Path) -> None:
    path = tmp_path / "create.json"
    path.write_text('{"last_stage": 3, "ha', encoding="utf-8")
    with pytest.raises(MirrorError) as caught:
        files.read_json(path)
    assert "create.json" in caught.value.what and str(path) in caught.value.fix


def test_snapshot_names() -> None:
    snap.check_new_name("before-cleanup", ["base"])
    for bad in ("base", "BASE", "Base", "a b", "../x", "x/y", "1abc", "", "A", "a" * 40):
        with pytest.raises(MirrorError):
            snap.check_new_name(bad, [])
    with pytest.raises(MirrorError):
        snap.check_new_name("before", ["Before"])


class FakeDocker:
    def __init__(self, fail_copy: bool = False) -> None:
        self.fail_copy = fail_copy
        self.labels_of: dict[str, dict[str, str]] = {}
        self.stopped: list[str] = []

    def stop(self, name: str) -> None:
        self.stopped.append(name)

    def volume_labels(self, name: str) -> dict[str, str] | None:
        return self.labels_of.get(name)

    def create_volume(self, name: str, labels: dict[str, str]) -> None:
        self.labels_of[name] = labels

    def remove_volume(self, name: str) -> None:
        self.labels_of.pop(name, None)

    def pull(self, image: str) -> None:
        pass

    def create(self, spec: Any) -> None:
        pass

    def start(self, name: str) -> None:
        pass

    def remove(self, name: str) -> None:
        pass

    def wait(self, name: str, timeout_s: int) -> Any:
        code = 1 if self.fail_copy else 0
        return type("R", (), {"exit_code": code, "output": "abcd1234\n"})()


def test_a_failed_resave_leaves_no_entry_pointing_at_a_half_copied_volume(tmp_path: Path) -> None:
    index = tmp_path / "snapshots" / "index.json"
    snap.save(FakeDocker(), "mine", ["v"], ["c"], index, "acme")  # type: ignore[arg-type]
    assert "mine" in json.loads(index.read_text(encoding="utf-8"))
    with pytest.raises(MirrorError):
        snap.save(FakeDocker(fail_copy=True), "mine", ["v"], ["c"], index, "acme")  # type: ignore[arg-type]
    assert "mine" not in json.loads(index.read_text(encoding="utf-8"))


def test_only_a_run_makes_a_run_live(tmp_path: Path) -> None:
    from mirrordimensions.project import Project
    from mirrordimensions.service import runlog

    project = Project(root=tmp_path)
    project.state_dir.mkdir()
    assert not runlog.running(project)
    with ProjectLock(project.state_dir, "build"):
        assert not runlog.running(project)
    with ProjectLock(project.state_dir, "run"):
        assert runlog.running(project)


def test_read_body_refuses_refs_that_could_leave_the_run_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mirrordimensions.project import Project
    from mirrordimensions.service import runlog

    project = Project(root=tmp_path)
    run = tmp_path / ".mirror" / "runs" / "r_abcde12345"
    (run / "bodies").mkdir(parents=True)
    (run / "events.jsonl").write_text("", encoding="utf-8")
    (run / "bodies" / "ok").write_bytes(b"{}")
    assert runlog.read_body(project, "r_abcde12345", "bodies/ok")[0] == b"{}"
    for ref in ("bodies/..\\x", "bodies/c:x", "bodies/a\x00b", "bodies/..", "../x"):
        with pytest.raises(MirrorError):
            runlog.read_body(project, "r_abcde12345", ref)


class FollowDocker:
    def __init__(self) -> None:
        self.gate = threading.Event()
        self.closed: list[str] = []

    def follow(self, name: str, since: int | None = None) -> Iterator[str]:
        try:
            yield "first"
            self.gate.wait(5)
            yield "second"
        finally:
            self.closed.append(name)


def test_a_closed_collector_records_nothing_more_and_releases_its_stream(tmp_path: Path) -> None:
    docker = FollowDocker()
    collector = Collector(
        docker,  # type: ignore[arg-type]
        tmp_path / "e.jsonl",
        {},
        names=("a", "b", "c"),
    )
    seen = {"n": 0}

    def parse(line: str) -> dict[str, Any]:
        seen["n"] += 1
        return {"source": "t", "type": "x", "data": {"line": line}}

    collector._follow("a", parse, 0)
    # Not closed: both lines are recorded, in order, with ascending sequence numbers.
    docker.gate.set()
    assert [e["seq"] for e in collector.events] == [1, 2]
    collector.close()
    collector._follow("a", parse, 0)
    assert len(collector.events) == 2 and "a" in docker.closed


def test_clone_copies_the_files_the_manifest_names(tmp_path: Path) -> None:
    from mirrordimensions.service import worlddef

    src, dst = tmp_path / "src", tmp_path / "dst"
    worlddef.new_world(src, template="software-team", seed=7)
    manifest = (src / "mirror.yaml").read_text(encoding="utf-8")
    spec = (
        "openapi: 3.0.0\ninfo: {title: Help Desk, version: '1'}\n"
        "paths:\n  /tickets:\n    get:\n      responses: {'200': {description: ok}}\n"
    )
    (src / "specs").mkdir()
    (src / "specs" / "helpdesk.yaml").write_text(spec, encoding="utf-8")
    entry = (
        "  - id: helpdesk\n    kind: described-service\n    hostname: help.example-co.net\n"
        "    visibility: granted\n    described:\n      spec: specs/helpdesk.yaml\n"
    )
    domain = manifest.split("domain: ", 1)[1].splitlines()[0]
    entry = entry.replace("example-co.net", domain)
    (src / "mirror.yaml").write_text(
        manifest.replace("links:", entry + "links:", 1), encoding="utf-8"
    )
    worlddef.clone_world(src, dst)
    assert (dst / "specs" / "helpdesk.yaml").read_text(encoding="utf-8") == spec


def test_another_worlds_sandbox_is_refused_not_reported_on() -> None:
    from mirrordimensions.network import sandbox
    from mirrordimensions.service.sandbox import check_owner

    class Engine:
        def __init__(self, owner: str) -> None:
            self.owner = owner

        def labels(self, name: str) -> dict[str, str]:
            return {sandbox.LABEL: self.owner} if self.owner else {}

    plan = type("P", (), {"world": "acme"})()
    check_owner(Engine("acme"), plan)  # type: ignore[arg-type]
    for owner in ("other", ""):
        with pytest.raises(MirrorError):
            check_owner(Engine(owner), plan)  # type: ignore[arg-type]
