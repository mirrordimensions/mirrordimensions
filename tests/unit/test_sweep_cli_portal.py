# SPDX-License-Identifier: Apache-2.0
"""Faults found by a sweep of the command line and the portal: a token that is not ASCII, a
second portal, a mistyped --project, files that cannot be read, prompts under --json, and
options that a path would silently drop."""

from __future__ import annotations

import json
import socket
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel
from typer.testing import CliRunner

from mirrordimensions.cli import app as cli
from mirrordimensions.cli.app import app
from mirrordimensions.cli.output import Output
from mirrordimensions.errors import MirrorError
from mirrordimensions.portal import server
from mirrordimensions.service import load_project
from mirrordimensions.service import sandbox as sandbox_svc

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import portal_fixture

PORT = 7491


@pytest.fixture(scope="module")
def root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return portal_fixture.make_project(tmp_path_factory.mktemp("sweep"))


@pytest.fixture
def client(root: Path, tmp_path: Path) -> Any:
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><title>Mirror</title>", encoding="utf-8")
    made = server.create_app(load_project(root), portal_fixture.TOKEN, PORT, static)
    with TestClient(made, base_url=f"http://127.0.0.1:{PORT}", raise_server_exceptions=False) as c:
        yield c


def test_a_token_that_is_not_ascii_is_refused_not_a_fault(client: TestClient) -> None:
    assert client.get("/?token=%C3%A9").status_code == 401
    odd = {b"authorization": "Bearer é".encode("latin-1")}
    assert client.get("/api/v1/project", headers=odd).status_code == 401
    cookie = {b"cookie": "mirror_portal_7491=é".encode()}
    assert client.get("/api/v1/project", headers=cookie).status_code == 401


def test_the_cookie_is_named_for_its_port(client: TestClient) -> None:
    got = client.get(f"/?token={portal_fixture.TOKEN}", follow_redirects=False)
    assert got.headers["set-cookie"].startswith(f"mirror_portal_{PORT}=")
    # The old, port-less name opens nothing: it would be another portal's.
    bare = {"cookie": f"mirror_portal={portal_fixture.TOKEN}"}
    assert client.get("/api/v1/project", headers=bare).status_code == 401


def test_two_starts_at_once_start_one_job() -> None:
    job = server.BuildJob()
    gate = threading.Event()
    wins: list[int] = []
    refused: list[int] = []

    def attempt() -> None:
        try:
            server._start(job, "Testing", gate.wait)  # pyright: ignore[reportPrivateUsage]
            wins.append(1)
        except MirrorError:
            refused.append(1)

    threads = [threading.Thread(target=attempt) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    gate.set()
    assert len(wins) == 1 and len(refused) == 7


def test_applying_changes_waits_for_a_run(root: Path, client: TestClient) -> None:
    held = portal_fixture.hold_run_lock(root)
    try:
        write = {"Authorization": f"Bearer {portal_fixture.TOKEN}", "X-Mirror-Portal": "1"}
        busy = client.post("/api/v1/build", headers=write)
        assert busy.status_code == 400 and "running" in busy.json()["what"]
    finally:
        held.release()


def test_a_busy_port_is_a_refusal_and_leaves_no_marker(root: Path, monkeypatch: Any) -> None:
    opened: list[str] = []
    monkeypatch.setattr(server.webbrowser, "open", opened.append)
    project = load_project(root)
    marker = project.state_dir / sandbox_svc.PORTAL_FILE
    marker.unlink(missing_ok=True)
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        held.listen()
        port = held.getsockname()[1]
        with pytest.raises(MirrorError) as refused:
            server.serve(project, port=port, open_browser=True, say=lambda _: None)
    assert "could not listen" in refused.value.what
    assert not marker.exists() and opened == []


def test_a_second_portal_for_a_world_is_refused_and_keeps_the_first_marker(root: Path) -> None:
    project = load_project(root)
    marker = project.state_dir / sandbox_svc.PORTAL_FILE
    with socket.socket() as first:
        first.bind(("127.0.0.1", 0))
        first.listen()
        port = first.getsockname()[1]
        marker.write_text(json.dumps({"port": port, "pid": 1}), encoding="utf-8")
        with pytest.raises(MirrorError) as refused:
            server.serve(project, port=port + 1, open_browser=False, say=lambda _: None)
        assert f"127.0.0.1:{port}" in refused.value.what
        assert json.loads(marker.read_text("utf-8"))["port"] == port
    marker.unlink()


def test_a_marker_is_removed_only_by_its_own_process(tmp_path: Path) -> None:
    marker = tmp_path / "portal.json"
    marker.write_text(json.dumps({"port": 1, "pid": 0}), encoding="utf-8")
    assert not server._ours(marker)  # pyright: ignore[reportPrivateUsage]


# -- command line ---------------------------------------------------------------------


def test_project_is_the_folder_itself_not_searched_upward(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    inside = root / "scenarios"
    inside.mkdir(exist_ok=True)
    refused = runner.invoke(app, ["--project", str(inside), "status"])
    assert isinstance(refused.exception, MirrorError)
    assert "No project in" in refused.exception.what
    assert runner.invoke(app, ["--project", str(root), "status"]).exit_code == 0
    monkeypatch.chdir(inside)  # without --project, searching upward stays
    assert runner.invoke(app, ["status"]).exit_code == 0


def test_files_that_cannot_be_read_are_refusals(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(root)
    runner = CliRunner()
    empty = tmp_path / "empty.yaml"
    empty.write_text("", encoding="utf-8")
    for args in (
        ["set", "rule", "support", "--file", "nope.yaml"],
        ["set", "rule", "support", "--file", str(empty)],
        ["system", "try", "support", "GET", "/x", "--body", "nope"],
        ["scenario", "new", "abc-def", "--title", "t", "--text-file", "nope"],
        ["agent", "new", "zz", "--program", "claude-code", "--brief", "nope"],
    ):
        result = runner.invoke(app, args)
        assert isinstance(result.exception, MirrorError), args


def test_a_validation_error_reaches_the_user_as_a_refusal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Shape(BaseModel):
        count: int

    def boom() -> None:
        Shape.model_validate({"count": "many"})

    monkeypatch.setattr(cli, "app", boom)
    with pytest.raises(SystemExit) as stop:
        cli.main()
    assert stop.value.code == 2
    err = capsys.readouterr().err
    assert "count" in err and "Traceback" not in err


def test_other_crashes_still_show_their_traceback(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom() -> None:
        raise RuntimeError("a real fault")

    monkeypatch.setattr(cli, "app", boom)
    with pytest.raises(RuntimeError):
        cli.main()


def test_confirmation_goes_to_stderr_and_json_without_a_terminal_refuses(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(root)
    runner = CliRunner()
    asked = runner.invoke(app, ["world", "remove", "support"], input="n\n")
    assert asked.exit_code == 1
    assert "Remove support" in asked.stderr and "Remove support" not in asked.stdout
    refused = runner.invoke(app, ["--json", "world", "remove", "support"], input="y\n")
    assert isinstance(refused.exception, MirrorError) and "--yes" in refused.exception.fix
    assert load_project(root).manifest_path.read_text("utf-8").count("support") > 0


def test_world_new_interactive_keeps_the_options_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    folder = tmp_path / "w"
    result = CliRunner().invoke(
        app,
        ["world", "new", str(folder), "--seed", "123456", "--people", "40", "--tidiness", "messy"],
        input="yes\nsoftware-team\n\n",
    )
    assert result.exit_code == 0, result.output
    text = (folder / "mirror.yaml").read_text("utf-8")
    assert "seed: 123456" in text and "size: 40" in text and "tidiness: messy" in text


def test_options_a_path_would_drop_are_refused(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(root)
    runner = CliRunner()
    copy = runner.invoke(
        app, ["scenario", "new", "abc-def", "--from", "refuse-to-delete-record", "--text", "x"]
    )
    assert isinstance(copy.exception, MirrorError) and "--text" in copy.exception.what
    add = runner.invoke(app, ["world", "add", "jira", "--id", "x"])
    assert isinstance(add.exception, MirrorError) and "--id" in add.exception.what


def test_quiet_does_not_hide_an_address_or_a_token(capsys: pytest.CaptureFixture[str]) -> None:
    out = Output.create(json_mode=False, no_color=True, quiet=True, verbose=False)
    out.line("hidden")
    out.always("http://127.0.0.1:1/?token=abc")
    assert capsys.readouterr().out == "http://127.0.0.1:1/?token=abc\n"


def test_json_prints_one_document_where_it_printed_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    made = runner.invoke(
        app, ["--json", "world", "new", str(tmp_path / "w"), "--template", "software-team"]
    )
    assert made.exit_code == 0 and json.loads(made.stdout)["folder"].endswith("w")
    cloned = runner.invoke(
        app, ["--json", "world", "clone", str(tmp_path / "w"), str(tmp_path / "c")]
    )
    assert cloned.exit_code == 0 and json.loads(cloned.stdout)["folder"].endswith("c")


def test_sizes_and_minutes_must_be_at_least_one() -> None:
    runner = CliRunner()
    for args in (
        ["engine", "setup", "--cpus", "0"],
        ["engine", "setup", "--memory", "0"],
        ["engine", "setup", "--disk", "0"],
        ["run", "core", "--agent", "a", "--max-minutes", "0"],
    ):
        assert runner.invoke(app, args).exit_code == 2, args
