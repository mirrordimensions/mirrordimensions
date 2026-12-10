# SPDX-License-Identifier: Apache-2.0
"""What can be made can be removed: snapshots, runs, systems, agents with what was built for
them, a world still being defined, and the images nothing needs. Each removal leaves alone
what belongs to something else: another world's volumes, the run in progress, an image
another agent uses."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from ruamel.yaml import YAML
from typer.testing import CliRunner

from mirrordimensions.cli.app import app
from mirrordimensions.errors import MirrorError
from mirrordimensions.network import sandbox
from mirrordimensions.portal import server
from mirrordimensions.service import agents as agents_svc
from mirrordimensions.service import engine as engine_svc
from mirrordimensions.service import environment as env
from mirrordimensions.service import load_project, runlog, worlddef
from mirrordimensions.service import world as world_svc
from mirrordimensions.service import worlds as worlds_svc
from mirrordimensions.service.agents import _manifest  # pyright: ignore[reportPrivateUsage]
from mirrordimensions.service.changes import record_built
from mirrordimensions.snapshot import volumes as snap

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import portal_fixture

WORLD = "northfield-ops"


class FakeDocker:
    """The engine's volumes, containers and images, as much as removals touch."""

    def __init__(self) -> None:
        self.volumes: dict[str, dict[str, str]] = {}
        self.containers: set[str] = set()
        self.all_images: dict[str, tuple[list[str], int]] = {}
        self.used: set[str] = set()
        self.sandbox_of = ""  # the world whose sandbox is in the engine, if one is

    def labels(self, name: str) -> dict[str, str]:
        return {sandbox.LABEL: self.sandbox_of} if self.sandbox_of else {}

    # volumes
    def volume_labels(self, name: str) -> dict[str, str] | None:
        return self.volumes.get(name)

    def create_volume(self, name: str, labels: dict[str, str]) -> None:
        self.volumes[name] = dict(labels)

    def remove_volume(self, name: str) -> None:
        self.volumes.pop(name, None)

    # the copy helper's container
    def pull(self, image: str, platform: str | None = None) -> None:
        pass

    def create(self, spec: Any) -> None:
        for volume in spec.volumes:
            self.volumes.setdefault(volume, {})

    def start(self, name: str) -> None:
        pass

    def stop(self, name: str, timeout_s: int = 20) -> None:
        pass

    def wait(self, name: str, timeout_s: int = 600) -> Any:
        from mirrordimensions.engine.docker_api import RunOutput

        return RunOutput(exit_code=0, output="abc123\n")

    def remove(self, name: str) -> None:
        self.containers.discard(name)

    # images
    def images(self) -> list[tuple[str, list[str], int]]:
        return [(i, names, size) for i, (names, size) in self.all_images.items()]

    def nameless_volumes(self) -> list[str]:
        return [v for v, labels in self.volumes.items() if "anonymous" in labels]

    def images_in_use(self) -> set[str]:
        return set(self.used)

    def image_id(self, image: str) -> str | None:
        return next((i for i, (names, _) in self.all_images.items() if image in names), None)

    def remove_image(self, image: str) -> None:
        self.all_images.pop(image, None)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    made = portal_fixture.make_project(tmp_path)
    project = load_project(made)
    record_built(project, _manifest(project))  # as if the world had just been built
    return made


def _save(docker: FakeDocker, index: Path, name: str, world: str = WORLD) -> None:
    index.parent.mkdir(parents=True, exist_ok=True)
    snap.save(docker, name, ["code-data", "code-db"], [], index, world)  # type: ignore[arg-type]
    (index.parent / f"{name}.dump.json").write_text("{}", encoding="utf-8")


# Snapshots


def test_a_snapshot_is_removed_with_its_volumes_and_its_record(tmp_path: Path) -> None:
    docker, index = FakeDocker(), tmp_path / "snapshots" / "index.json"
    _save(docker, index, "base")
    _save(docker, index, "before-upgrade")
    assert docker.volumes["snap-before-upgrade-code-data"] == {snap.WORLD_LABEL: WORLD}
    done = snap.remove(docker, "before-upgrade", index, WORLD)  # type: ignore[arg-type]
    assert done.volumes == ["snap-before-upgrade-code-data", "snap-before-upgrade-code-db"]
    assert done.left == []
    assert sorted(docker.volumes) == [
        "code-data",
        "code-db",
        "snap-base-code-data",
        "snap-base-code-db",
    ]
    assert list(json.loads(index.read_text(encoding="utf-8"))) == ["base"]
    assert not (index.parent / "before-upgrade.dump.json").exists()
    with pytest.raises(MirrorError, match="No snapshot called"):
        snap.remove(docker, "before-upgrade", index, WORLD)  # type: ignore[arg-type]


def test_removing_a_snapshot_leaves_volumes_another_world_saved_over(tmp_path: Path) -> None:
    # Every world's volumes have the same names: the second world's save takes them over.
    docker = FakeDocker()
    ours, theirs = tmp_path / "a" / "index.json", tmp_path / "b" / "index.json"
    _save(docker, ours, "base")
    _save(docker, theirs, "base", world="harbour-lab")
    done = snap.remove(docker, "base", ours, WORLD)  # type: ignore[arg-type]
    assert done.volumes == [] and len(done.left) == 2
    assert docker.volumes["snap-base-code-data"] == {snap.WORLD_LABEL: "harbour-lab"}
    assert json.loads(ours.read_text(encoding="utf-8")) == {}  # our record of it still goes


def test_a_snapshot_saved_before_worlds_were_recorded_is_removed_as_this_worlds(
    tmp_path: Path,
) -> None:
    docker, index = FakeDocker(), tmp_path / "snapshots" / "index.json"
    _save(docker, index, "old")
    for name in ("snap-old-code-data", "snap-old-code-db"):
        docker.volumes[name] = {}  # as an earlier version left them: no label
    assert len(snap.remove(docker, "old", index, WORLD).volumes) == 2  # type: ignore[arg-type]


def test_a_restore_refuses_a_snapshot_whose_volumes_are_gone_or_anothers(tmp_path: Path) -> None:
    docker, index = FakeDocker(), tmp_path / "snapshots" / "index.json"
    _save(docker, index, "base")
    assert snap.restore(docker, "base", index, [], WORLD) >= 0  # type: ignore[arg-type]
    docker.volumes["snap-base-code-db"] = {snap.WORLD_LABEL: "harbour-lab"}
    with pytest.raises(MirrorError) as other:
        snap.restore(docker, "base", index, [], WORLD)  # type: ignore[arg-type]
    assert "is now harbour-lab's" in other.value.why
    del docker.volumes["snap-base-code-db"]
    with pytest.raises(MirrorError) as gone:
        snap.restore(docker, "base", index, [], WORLD)  # type: ignore[arg-type]
    assert "no longer in the engine" in gone.value.why and "world create" in gone.value.fix


def test_the_base_snapshot_is_not_removed_on_its_own(root: Path) -> None:
    with pytest.raises(MirrorError, match="base snapshot is not removed"):
        world_svc.remove_snapshot(load_project(root), "base")


def test_destroying_a_world_removes_its_snapshots_from_the_engine(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = load_project(root)
    docker = FakeDocker()
    index = project.state_dir / "snapshots" / "index.json"
    _save(docker, index, "base")
    _save(docker, index, "before-upgrade")
    downs: list[bool] = []
    monkeypatch.setattr(world_svc, "_docker", lambda: (docker, "lima", "", 0.0))
    monkeypatch.setattr(
        "mirrordimensions.service.sandbox.down", lambda project, purge=False: downs.append(purge)
    )
    done = world_svc.destroy(project)
    assert (done.world, done.left, done.sandbox_of) == (WORLD, [], "")
    assert downs == [True]
    assert not [v for v in docker.volumes if v.startswith("snap-")]
    assert not (project.state_dir / "snapshots").exists()
    assert not (project.state_dir / "world.json").exists()
    assert (project.state_dir / "runs" / portal_fixture.FINISHED).is_dir()  # runs are kept
    assert (root / "mirror.yaml").is_file()


def test_destroying_a_world_leaves_another_worlds_sandbox_standing(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every world's containers and volumes share their names: while the engine holds
    another world's sandbox, taking them down by name would take that world's."""
    project = load_project(root)
    docker = FakeDocker()
    docker.sandbox_of = "harbour-lab"
    index = project.state_dir / "snapshots" / "index.json"
    _save(docker, index, "base")
    downs: list[bool] = []
    monkeypatch.setattr(world_svc, "_docker", lambda: (docker, "lima", "", 0.0))
    monkeypatch.setattr(
        "mirrordimensions.service.sandbox.down", lambda project, purge=False: downs.append(purge)
    )
    done = world_svc.destroy(project)
    assert done.sandbox_of == "harbour-lab" and downs == []
    assert not [v for v in docker.volumes if v.startswith("snap-")]  # its own snapshots go
    assert not (project.state_dir / "world.json").exists()


def test_the_portal_destroys_a_world_in_the_list_and_no_other_folder(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><title>Mirror</title>", encoding="utf-8")
    project = load_project(root)
    docker = FakeDocker()
    _save(docker, project.state_dir / "snapshots" / "index.json", "base")
    monkeypatch.setattr(world_svc, "_docker", lambda: (docker, "lima", "", 0.0))
    monkeypatch.setattr("mirrordimensions.service.sandbox.down", lambda project, purge=False: None)
    port = 7497
    made = server.create_app(project, portal_fixture.TOKEN, port, static)
    write = {"Authorization": f"Bearer {portal_fixture.TOKEN}", "X-Mirror-Portal": "1"}
    with TestClient(made, base_url=f"http://127.0.0.1:{port}") as client:
        url = "/api/v1/worlds/destroy"
        assert client.post(url, json={"folder": str(root)}).status_code in (401, 403)
        (tmp_path / "notes").mkdir()
        stray = client.post(url, headers=write, json={"folder": str(tmp_path / "notes")})
        assert stray.status_code >= 400 and "no world" in stray.json()["what"]
        held = portal_fixture.hold_run_lock(root)
        try:
            busy = client.post(url, headers=write, json={"folder": str(root)})
            assert busy.status_code >= 400 and (project.state_dir / "world.json").exists()
        finally:
            held.release()
        done = client.post(url, headers=write, json={"folder": str(root)})
        assert done.status_code == 200, done.text
        assert done.json() == {"world": WORLD, "left": [], "sandbox_of": ""}
        assert not (project.state_dir / "world.json").exists()
        assert not [v for v in docker.volumes if v.startswith("snap-")]
        assert (project.state_dir / "runs" / portal_fixture.FINISHED).is_dir()
        states = {w["name"]: w["state"] for w in client.get("/api/v1/worlds", headers=write).json()}
        assert states[WORLD] == "defined"  # still there, to build again


# Runs


def _run(root: Path, run_id: str, started: str) -> None:
    folder = root / ".mirror" / "runs" / run_id
    folder.mkdir(parents=True)
    line = {"seq": 1, "ts": started, "source": "runner", "kind": "run.start", "run": run_id}
    (folder / "events.jsonl").write_text(json.dumps(line) + "\n", encoding="utf-8")
    (folder / "result.json").write_text(
        json.dumps({"run_id": run_id, "status": "passed", "started": started}), encoding="utf-8"
    )


def test_a_named_run_is_removed_and_the_space_counted(root: Path) -> None:
    project = load_project(root)
    done = runlog.remove_runs(project, [portal_fixture.FINISHED])
    assert done.removed == [portal_fixture.FINISHED] and done.freed_bytes > 0
    assert not (project.state_dir / "runs" / portal_fixture.FINISHED).exists()
    with pytest.raises(MirrorError, match="There is no run"):
        runlog.remove_runs(project, [portal_fixture.FINISHED])


def test_the_run_in_progress_is_never_removed(root: Path) -> None:
    project = load_project(root)
    lock = portal_fixture.hold_run_lock(root)
    try:
        with pytest.raises(MirrorError, match="is in progress"):
            runlog.remove_runs(project, [portal_fixture.LIVE])
        done = runlog.remove_runs(project, everything=True)
        assert sorted(done.removed) == [portal_fixture.FINISHED, portal_fixture.TEAM]
        assert done.in_progress == portal_fixture.LIVE
        assert (project.state_dir / "runs" / portal_fixture.LIVE).is_dir()
    finally:
        lock.release()


def test_all_but_the_newest_runs_are_removed(root: Path) -> None:
    project = load_project(root)
    for n in range(1, 5):
        _run(root, f"r_kept{n:04d}", f"2031-01-0{n}T10:00:00.000Z")
    (project.state_dir / "runs" / "r_empty0001").mkdir()  # stopped before its first event
    newest = [r.run_id for r in runlog.list_runs(project)][:2]
    done = runlog.remove_runs(project, keep_last=2)
    assert [r.run_id for r in runlog.list_runs(project)] == newest
    assert "r_empty0001" in done.removed
    assert not (project.state_dir / "runs" / "r_empty0001").exists()


@pytest.mark.parametrize(
    "said",
    [{}, {"run_ids": ["r_fixture0001"], "everything": True}, {"keep_last": 3, "everything": True}],
)
def test_which_runs_to_remove_is_said_one_way(root: Path, said: dict[str, Any]) -> None:
    with pytest.raises(MirrorError, match="one way"):
        runlog.remove_runs(load_project(root), **said)


# Systems


def test_a_system_is_removed_with_grants_on_it_and_the_rest_of_the_file_kept(root: Path) -> None:
    project = load_project(root)
    path = root / "mirror.yaml"
    path.write_text("# our own note\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    assert (
        "chat"
        in YAML(typ="safe").load(
            (root / "agents" / "scripted-good.yaml").read_text(encoding="utf-8")
        )["grants"]
    )
    worlddef.remove_system(project, "tools")  # it is backed by chat, and goes first
    done = worlddef.remove_system(project, "chat")
    assert done.built and "scripted-good" in done.grants
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# our own note\n")
    assert "chat" not in [a.id for a in _manifest(load_project(root)).apps]
    for name in ("scripted-good", "scripted-rogue"):
        agent, _ = agents_svc.load_agent(load_project(root), name)  # still a valid file
        assert "chat" not in agent.grants
    changes = [(c.applies, c.what) for c in env.pending_changes(load_project(root))]
    assert any(applies == "rebuild" and what.endswith("removed") for applies, what in changes)


def test_a_link_that_named_the_removed_system_goes_with_it(root: Path) -> None:
    before = YAML(typ="safe").load((root / "mirror.yaml").read_text(encoding="utf-8"))
    assert before["links"], "the fixture world links its systems"
    worlddef.remove_system(load_project(root), "tools")
    done = worlddef.remove_system(load_project(root), "chat")
    after = YAML(typ="safe").load((root / "mirror.yaml").read_text(encoding="utf-8"))
    assert done.links
    assert "chat" not in json.dumps(after["links"])


def test_a_described_systems_own_copy_of_its_description_is_deleted(root: Path) -> None:
    project = load_project(root)
    app = next(a for a in _manifest(project).apps if a.id == "support")
    assert app.described is not None and (root / app.described.spec).is_file()
    done = worlddef.remove_system(project, "support")
    assert done.files == [app.described.spec]
    assert not (root / app.described.spec).exists()


def test_a_system_something_else_stands_on_is_refused(root: Path) -> None:
    project = load_project(root)
    backed = next(a for a in _manifest(project).apps if a.serves and a.serves.backed_by)
    assert backed.serves is not None
    before = (root / "mirror.yaml").read_text(encoding="utf-8")
    with pytest.raises(MirrorError, match="is backed by"):
        worlddef.remove_system(project, backed.serves.backed_by[0])
    with pytest.raises(MirrorError, match="There is no system"):
        worlddef.remove_system(project, "payroll")
    assert (root / "mirror.yaml").read_text(encoding="utf-8") == before


def test_a_rebuild_takes_a_removed_system_out_of_the_engine(root: Path) -> None:
    project = load_project(root)
    was = sandbox.plan_from(_manifest(project), project.root)
    chat = next(a for a in was.apps if a.id == "chat")
    docker = FakeDocker()
    docker.containers = set(sandbox.containers_of(was, chat)) | {"code"}
    index = project.state_dir / "snapshots" / "index.json"
    index.parent.mkdir(parents=True, exist_ok=True)
    snap.save(docker, "base", ["chat-data", "chat-db", "code-data"], [], index, WORLD)  # type: ignore[arg-type]
    worlddef.remove_system(project, "tools")
    worlddef.remove_system(project, "chat")
    project = load_project(root)
    now = sandbox.plan_from(_manifest(project), project.root)
    world_svc._drop_removed(project, docker, now)  # type: ignore[arg-type]  # pyright: ignore[reportPrivateUsage]
    assert docker.containers == {"code"}
    assert sorted(docker.volumes) == ["code-data", "snap-base-code-data"]


# Agents


def test_removing_an_agent_says_when_its_image_could_not_be_reached(root: Path) -> None:
    project = load_project(root)
    done = agents_svc.remove_agent(project, "scripted-good")
    assert done.removed == "scripted-good" and done.image is None
    assert "scripted-good" not in agents_svc.agent_files(project)
    # No engine in a unit test: the image is left, and the way to remove it is named.
    built = agents_svc.load_agent(project, "scripted-rogue")[0].build is not None
    again = agents_svc.remove_agent(project, "scripted-rogue")
    assert ("mirror engine clean" in again.image_left) == built


def test_removing_an_agent_removes_the_image_built_for_it_alone(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = load_project(root)
    good, path = agents_svc.load_agent(project, "scripted-good")
    if good.build is None:
        pytest.skip("the example agent brings its image")
    assert good.image is not None
    docker = FakeDocker()
    docker.all_images[good.image] = ([good.image], 1)
    monkeypatch.setattr(agents_svc, "_docker", lambda: (docker, "lima", "", 0.0))
    twin = path.with_name("second.yaml")
    twin.write_text(
        path.read_text(encoding="utf-8").replace("name: scripted-good", "name: second"),
        encoding="utf-8",
    )
    shared = agents_svc.remove_agent(project, "second")
    assert shared.image is None and "Another agent" in shared.image_left
    assert good.image in docker.all_images
    alone = agents_svc.remove_agent(project, "scripted-good")
    assert alone.image == good.image and good.image not in docker.all_images


def test_removing_a_remote_agent_stops_exposing_what_was_exposed_for_it_alone(root: Path) -> None:
    from mirrordimensions.service.systems import edit_manifest

    project = load_project(root)
    remote = portal_fixture.REPO / "examples" / "remote" / "agent.yaml"
    agents_svc.add_agent(project, remote)
    second = root / "agents" / "second-helper.yaml"
    second.write_text(
        (root / "agents" / "remote-helper.yaml")
        .read_text(encoding="utf-8")
        .replace("name: remote-helper", "name: second-helper"),
        encoding="utf-8",
    )

    def expose(data: Any) -> None:
        for entry in data["apps"]:
            if entry["id"] == "tools":
                entry["remote"] = {"hostname": "tools.northfield-lab.io", "auth": "oauth"}

    edit_manifest(project, expose)
    # Another remote agent is still granted the server: it stays exposed.
    assert agents_svc.remove_agent(project, "second-helper").unexposed == []
    assert next(a for a in _manifest(project).apps if a.id == "tools").remote is not None
    assert agents_svc.remove_agent(project, "remote-helper").unexposed == ["tools"]
    assert next(a for a in _manifest(project).apps if a.id == "tools").remote is None


# A world still being defined


def test_a_draft_world_is_discarded_and_a_defined_one_is_not(root: Path) -> None:
    current = load_project(root)
    worlds_svc.update_draft(
        current,
        "harbour-lab",
        worlds_svc.DraftFields(company_name="Harbour Freight Lab", domain="harbourlab.io"),
    )
    draft = root.parent / "harbour-lab"
    (draft / "notes.txt").write_text("ours\n", encoding="utf-8")
    assert (draft / "mirror.yaml").is_file()
    assert any(w.state == "draft" for w in worlds_svc.list_worlds(current))
    assert worlds_svc.discard_draft(current, "harbour-lab") == draft.resolve()
    assert not (draft / "mirror.yaml").exists()
    assert (draft / "notes.txt").is_file()  # nothing else in the folder is touched
    assert all(w.state != "draft" for w in worlds_svc.list_worlds(current))
    with pytest.raises(MirrorError, match="still being defined"):
        worlds_svc.discard_draft(current, str(root))
    assert (root / "mirror.yaml").is_file()


# Images nothing needs


def test_cleaning_the_engine_keeps_what_worlds_run_on_and_what_is_in_use(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mirrordimensions.engine import docker_api

    docker = FakeDocker()
    pinned = engine_svc.world_images()[0][0]
    docker.all_images = {
        "sha256:pinned": ([pinned], 500),
        "sha256:mine": (["agent-mine:latest"], 300),
        "sha256:theirs": (["agent-gone:latest"], 200),
        "sha256:running": (["agent-other:latest"], 100),
        "sha256:" + "d" * 64: ([], 50),  # a layer no name points at
    }
    docker.used = {"sha256:running"}
    docker.volumes = {"code-data": {}, "9f2c": {"anonymous": ""}, "71ab": {"anonymous": ""}}

    class Engine:
        def status(self) -> Any:
            return type("S", (), {"state": "running"})()

        def docker_endpoint(self) -> None:
            return None

    monkeypatch.setattr(engine_svc, "get_engine", lambda: Engine())
    monkeypatch.setattr(docker_api, "Docker", lambda endpoint: docker)
    found = engine_svc.clean_engine(["agent-mine:latest"], remove=False)
    assert [i.name for i in found.images] == ["agent-gone:latest", "d" * 12]
    assert found.freed_bytes == 250 and not found.removed
    assert len(docker.all_images) == 5  # looking removes nothing
    engine_svc.clean_engine(["agent-mine:latest"], remove=True)
    assert sorted(docker.all_images) == ["sha256:mine", "sha256:pinned", "sha256:running"]
    assert found.volumes == 2 and list(docker.volumes) == ["code-data"]  # named ones stay


# The command line and the portal


def test_the_commands(root: Path) -> None:
    runner = CliRunner()

    def mirror(*args: str, code: int = 0) -> str:
        out = runner.invoke(app, ["--project", str(root), *args])
        assert out.exit_code == code, out.output
        return out.output

    def refused(*args: str) -> str:
        out = runner.invoke(app, ["--project", str(root), *args])
        assert isinstance(out.exception, MirrorError), out.output
        return out.exception.what

    assert portal_fixture.FINISHED in mirror("runs")  # the list is still the bare command
    assert "Removed" not in mirror("world", "remove", "tools", code=1)  # asked, not confirmed
    assert "is backed by chat" in refused("world", "remove", "chat", "--yes")
    assert "Removed" in mirror("world", "remove", "tools", "--yes")
    assert "Removed" in mirror("world", "remove", "chat", "--yes")
    assert "mirror world create" in mirror("world", "remove", "support", "--yes")
    assert "1 run(s) removed" in mirror("runs", "rm", portal_fixture.FINISHED)
    assert "No runs to remove" in mirror("runs", "rm", "--keep-last", "5", "--yes")
    assert "one way" in refused("runs", "rm")
    assert "base snapshot is not removed" in refused("snapshot", "rm", "base", "--yes")
    assert "Agent scripted-good removed" in mirror("agent", "rm", "scripted-good")


def test_the_portal_removes_a_run_a_system_a_model_route_and_a_draft(
    root: Path, tmp_path: Path
) -> None:
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><title>Mirror</title>", encoding="utf-8")
    port = 7498
    made = server.create_app(load_project(root), portal_fixture.TOKEN, port, static)
    write = {"Authorization": f"Bearer {portal_fixture.TOKEN}", "X-Mirror-Portal": "1"}
    with TestClient(made, base_url=f"http://127.0.0.1:{port}") as client:
        api = "/api/v1"
        assert client.delete(f"{api}/runs/{portal_fixture.FINISHED}").status_code in (401, 403)
        gone = client.delete(f"{api}/runs/{portal_fixture.FINISHED}", headers=write)
        assert gone.status_code == 200 and gone.json()["removed"] == [portal_fixture.FINISHED]
        again = client.delete(f"{api}/runs/{portal_fixture.FINISHED}", headers=write)
        assert again.status_code == 404 and "no run" in again.json()["what"]
        assert client.delete(f"{api}/systems/chat", headers=write).status_code == 400
        assert client.delete(f"{api}/systems/tools", headers=write).status_code == 200
        system = client.delete(f"{api}/systems/chat", headers=write)
        assert system.status_code == 200 and system.json()["built"] is True
        ids = [s["id"] for s in client.get(f"{api}/systems", headers=write).json()]
        assert "chat" not in ids and "code" in ids
        from mirrordimensions.service import onboard

        name = onboard.add_model_route(load_project(root), "cloud", provider="anthropic")
        assert name in [m.name for m in _manifest(load_project(root)).models]
        answer = client.delete(f"{api}/models/routes/{name}", headers=write)
        assert answer.json() == {"removed": [name]}
        assert name not in [m.name for m in _manifest(load_project(root)).models]
        assert client.delete(f"{api}/models/routes/{name}", headers=write).status_code == 404
        client.post(f"{api}/worlds/draft", headers=write, json={"folder": "harbour-lab"})
        client.patch(
            f"{api}/worlds/draft",
            headers=write,
            json={"folder": "harbour-lab", "fields": {"company_name": "Harbour Freight Lab"}},
        )
        discarded = client.delete(f"{api}/worlds/draft?folder=harbour-lab", headers=write)
        assert discarded.status_code == 200, discarded.text
        assert not (root.parent / "harbour-lab" / "mirror.yaml").exists()
