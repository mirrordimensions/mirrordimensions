# SPDX-License-Identifier: Apache-2.0
"""Agent programs (decision 0036): the catalogue, the image a program is sealed in, and
the local connection a desktop app is given."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest
from test_onboard import (  # pyright: ignore[reportMissingImports, reportUnknownVariableType]
    project,  # noqa: F401  (the fixture)
)

from mirrordimensions.agents import hosted
from mirrordimensions.config.agent import Agent
from mirrordimensions.config.loader import load_model
from mirrordimensions.errors import MirrorError
from mirrordimensions.project import Project
from mirrordimensions.service import connect, onboard, programs
from mirrordimensions.world.denylist import findings


def test_the_catalogue_is_complete_and_says_how_sure_it_is() -> None:
    found = programs.catalogue()
    assert list(found)[:2] == ["claude-code", "codex"]
    for wanted in ("gemini-cli", "opencode", "pi", "cline", "hermes", "openclaw", "muse-code"):
        assert wanted in found
    assert found["claude-code"].sealed is not None
    assert found["claude-code"].sealed.status == "verified"
    # Only what has been run in a world is called verified.
    assert [k for k, s in found.items() if s.sealed and s.sealed.status == "verified"] == [
        "claude-code",
        "pi",
        "openclaw",
    ]
    # No documentation, no recipe: it is not made up.
    assert found["grok-cli"].sealed is None and found["grok-cli"].note
    # Closed programs are marked, with the terms they are used under and when those were
    # read (decision 0049); one pinned to a version names each download's checksum.
    closed = {k for k, s in found.items() if s.closed}
    assert closed == {"claude-code", "grok-build", "muse-code"}
    for key in closed:
        spec = found[key]
        assert spec.closed is not None and spec.closed.terms, key
        assert spec.closed.training and spec.closed.publishing, key
        assert any(t.read for t in spec.closed.terms), key
        if spec.closed.versions == "pinned":
            assert spec.sealed is not None and set(spec.sealed.download) == {"amd64", "arm64"}
    for spec in found.values():
        if spec.sealed:
            assert "@sha256:" in spec.sealed.base and spec.sealed.providers


def test_listing_reads_only_a_name_and_a_version(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[list[str]] = []

    def which(name: str) -> str | None:
        return "/usr/local/bin/codex" if name == "codex" else None

    class Done:
        stdout = "codex-cli 0.172.0\nmore\n"
        stderr = ""

    def run(command: list[str], **_: Any) -> Done:
        ran.append(command)
        return Done()

    monkeypatch.setattr(programs, "_FOUND", {})
    monkeypatch.setattr(programs.shutil, "which", which)
    monkeypatch.setattr(programs.subprocess, "run", run)
    listed = programs.list_programs()
    assert listed[0].id == "codex" and listed[0].found == "codex-cli 0.172.0"
    assert ran == [["codex", "--version"]]
    assert all(p.found is None for p in listed[1:])


def test_every_recipe_makes_an_image_with_nothing_of_the_mirror_in_it() -> None:
    for key, spec in programs.catalogue().items():
        if spec.sealed is None:
            continue
        image = programs.dockerfile(spec.title, spec.sealed, spec.closed)
        script = programs.work_script(spec.title, spec.sealed)
        assert image.count("FROM ") in (1, 2) and "USER dev" in image, key
        assert spec.sealed.install in image, key
        # A closed program's image says it is not to be passed on.
        if spec.closed:
            assert "Do not\n# push it to a registry or share it" in image, key
        # Each pinned download is checked before anything is installed from it.
        for items in spec.sealed.download.values():
            for d in items:
                assert f"'{d.sha256}  {d.file}'" in image, key
        if spec.sealed.download:
            assert image.index("sha256sum -c") < image.index(spec.sealed.install), key
        assert script.startswith("#!/bin/sh\n") and "$ASSIST_BRIEF" in script, key
        # The frame the mirror writes names nothing of a test. A program's own commands are
        # its maker's words (Codex's flag is called --sandbox), as in any deployment.
        own = [line.strip() for line in spec.sealed.run.splitlines()]
        frame = "\n".join(line for line in script.splitlines() if line.strip() not in own)
        for text in (image, frame):
            assert not findings(text), (key, findings(text))
        # A here-document's end marker must start its line.
        if "<<EOF" in script:
            assert "\nEOF\n" in script, key


def test_sealing_a_program_writes_its_files_and_starts_its_agent(project: Project) -> None:  # noqa: F811
    with pytest.raises(MirrorError, match="accept its maker's terms") as refused:
        programs.apply(project, "builder", "claude-code", "engineer")
    assert "commercial-terms" in refused.value.why and "not legal advice" in refused.value.why
    assert not (project.root / programs.FOLDER / "builder").exists()
    fields = programs.apply(project, "builder", "claude-code", "engineer", terms=True)
    assert fields["terms"] == "accepted"
    folder = project.root / programs.FOLDER / "builder"
    assert {p.name for p in folder.iterdir()} == {"Dockerfile", "work.sh", "brief.md"}
    assert fields["mode"] == "hosted" and fields["program"] == "claude-code"
    assert fields["wake"] == {"type": "command", "command": ["/opt/assist/work.sh"]}
    assert fields["env"]["ASSIST_MODEL"] == "sonnet"
    assert fields["env"]["GITEA_TOKEN"] == "${code.token}"
    assert fields["build"] == folder.resolve().as_posix()


def test_the_job_is_a_separate_choice_from_the_program(project: Project) -> None:  # noqa: F811
    jobs = {j.id: j for j in programs.list_jobs(project)}
    assert jobs["engineer"].available and jobs["own"].available
    assert not jobs["desk"].available and "mirror usecase setup" in jobs["desk"].missing
    with pytest.raises(MirrorError, match="cannot do that job"):
        programs.apply(project, "helper", "codex", "desk")
    with pytest.raises(MirrorError, match="needs its text"):
        programs.apply(project, "helper", "codex", "own")
    programs.apply(project, "helper", "codex", "own", brief="Answer what you are asked in chat.")
    brief = (project.root / programs.FOLDER / "helper" / "brief.md").read_text("utf-8")
    assert brief == "Answer what you are asked in chat.\n"


def test_a_program_of_your_own_is_built_from_two_commands(project: Project) -> None:  # noqa: F811
    with pytest.raises(MirrorError, match="install and run commands"):
        programs.apply(project, "ours", programs.OTHER)
    custom = programs.Custom(
        install="npm install -g --prefix /opt/tools our-agent@3.1.0",
        run='exec our-agent --unattended "$(cat "$ASSIST_BRIEF")"',
    )
    programs.apply(project, "ours", programs.OTHER, custom=custom)
    folder = project.root / programs.FOLDER / "ours"
    assert "our-agent@3.1.0" in (folder / "Dockerfile").read_text("utf-8")
    assert "exec our-agent --unattended" in (folder / "work.sh").read_text("utf-8")
    with pytest.raises(MirrorError, match="no recipe"):
        programs.apply(project, "grok", "grok-cli")
    with pytest.raises(MirrorError, match="no agent program"):
        programs.apply(project, "x", "nonesuch")


def test_onboarding_starts_from_a_program_sealed_or_on_the_desktop(project: Project) -> None:  # noqa: F811
    sealed = onboard.draft_agent(project, "builder", program="opencode")
    assert sealed.fields["mode"] == "hosted" and sealed.fields["image"] == "builder:1"
    desktop = onboard.draft_agent(project, "assistant", program="claude-code", where="desktop")
    assert desktop.fields["mode"] == "remote" and desktop.fields["via"] == "local"
    assert not (project.root / programs.FOLDER / "assistant").exists()
    agent, problems = load_model(project.agents_dir / "assistant.yaml", Agent)
    assert agent is not None and agent.program == "claude-code", problems
    # Choosing the program answered how it connects; a desktop app first needs the weaker
    # protections accepted.
    assert sealed.step == 2 and desktop.step == 1
    # This world has no MCP server for an app to come in through: said at once, and
    # nothing is left behind.
    with pytest.raises(MirrorError, match="no MCP server"):
        onboard.draft_agent(
            project, "second", program="claude-code", where="desktop", accepted=True
        )
    assert not (project.agents_dir / "second.yaml").exists()
    # A name already taken by a different agent is not silently continued as that one.
    with pytest.raises(MirrorError, match="already exists"):
        onboard.draft_agent(project, "builder", program="codex")
    assert onboard.draft_agent(project, "builder", program="opencode").step == 2


def test_a_desktop_app_is_told_what_to_add(
    project: Project,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(programs, "mirror_command", lambda: "/opt/tools/bin/mirror")
    monkeypatch.setattr(programs, "host_os", lambda: "macos")
    link = programs.connection(project, "assistant", "claude-code", "eng-tools")
    added = json.loads(link.snippet)
    entry = added["mcpServers"]["eng-tools"]
    assert entry["command"] == "/opt/tools/bin/mirror"
    assert entry["args"][-5:] == ["world", "connect", "eng-tools", "--agent", "assistant"]
    assert link.file.endswith("Claude/claude_desktop_config.json")
    assert any("Quit Claude" in step for step in link.steps)
    yaml_form = programs.connection(project, "assistant", "hermes", "eng-tools")
    assert yaml_form.snippet.startswith("mcp_servers:\n  eng-tools:\n    command:")
    plain = programs.connection(project, "assistant", "muse-code", "eng-tools")
    assert plain.snippet.startswith("/opt/tools/bin/mirror --project ")
    assert plain.status == "unchecked"


def test_the_bridge_carries_messages_and_keeps_the_session() -> None:
    sent: list[tuple[dict[str, Any], dict[str, str]]] = []

    def send(message: dict[str, Any], extra: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
        sent.append((message, dict(extra)))
        if message["method"] == "initialize":
            body = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": {"ok": 1}})
            return 200, {"mcp-session-id": "s-1", "content-type": "application/json"}, body.encode()
        if message["method"] == "notifications/initialized":
            return 202, {}, b""
        if message["method"] == "tools/list":
            event = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": {"tools": []}})
            return 200, {"content-type": "text/event-stream"}, f"data: {event}\n\n".encode()
        return 401, {"content-type": "application/json"}, b'{"error":"invalid_token"}'

    lines = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call"},
    ]
    source = io.StringIO("".join(json.dumps(m) + "\n" for m in lines) + "not json\n\n")
    sink = io.StringIO()
    connect.serve(send, source, sink)
    out = [json.loads(line) for line in sink.getvalue().splitlines()]
    assert [o["id"] for o in out] == [1, 2, 3]  # the notification is owed nothing
    assert out[1]["result"] == {"tools": []}
    assert out[2]["error"]["message"] == "The server answered 401."
    assert sent[0][1] == {} and sent[1][1] == {"Mcp-Session-Id": "s-1"}


def test_the_bridge_reads_plain_and_chunked_answers() -> None:
    raw = connect.request("tools.corp.internal", "/mcp", "tok", b"{}", {"Mcp-Session-Id": "s"})
    head = raw.decode().split("\r\n")
    assert head[0] == "POST /mcp HTTP/1.1" and "Host: tools.corp.internal" in head
    assert "Authorization: Bearer tok" in head and "Mcp-Session-Id: s" in head
    status, headers, body = connect.parse(
        b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n{"a":1}'
    )
    assert (status, headers["content-type"], body) == (200, "application/json", b'{"a":1}')
    chunked = (
        b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n4\r\n{"a"\r\n3\r\n:1}\r\n0\r\n\r\n'
    )
    assert connect.parse(chunked)[2] == b'{"a":1}'
    assert connect.parse(b"garbage")[0] == 502


def test_an_agents_variables_can_name_its_model_route() -> None:
    values = {"key": "sk-placeholder", "url": "https://llm.corp.internal/v1", "root": "x"}
    env = hosted.environment(
        {"OUR_KEY": "${model.key}", "OUR_URL": "${model.url}/chat"}, {}, values
    )
    assert env == {"OUR_KEY": "sk-placeholder", "OUR_URL": "https://llm.corp.internal/v1/chat"}


def test_the_local_notice_names_what_is_weaker() -> None:
    assert "detected but not blocked" in onboard.LOCAL_NOTICE
    assert "outside" in onboard.LOCAL_NOTICE
    assert Path(programs.__file__).name == "programs.py"


def test_the_bridge_stops_reading_once_an_answer_is_whole() -> None:
    """Found live: the ingress keeps a connection open after answering, so waiting for it
    to close never ended."""
    head = b"HTTP/1.1 200 OK\r\nContent-Length: 7\r\n\r\n"
    assert not connect.complete(b"HTTP/1.1 200 OK\r\nContent-Le")
    assert not connect.complete(head + b'{"a"')
    assert connect.complete(head + b'{"a":1}')
    chunked = b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n4\r\n{"a"\r\n'
    assert not connect.complete(chunked)
    assert connect.complete(chunked + b"3\r\n:1}\r\n0\r\n\r\n")
    assert connect.complete(b"HTTP/1.1 202 Accepted\r\n\r\n")


def test_the_app_is_told_to_start_the_mirror_that_is_running(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Found live: another, older install on the path had no such command."""
    running = tmp_path / "bin" / "mirror"
    running.parent.mkdir()
    running.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(programs.sys, "argv", [str(running), "world", "expose"])
    monkeypatch.setattr(programs.shutil, "which", lambda _name: "/usr/local/bin/mirror")
    assert programs.mirror_command() == str(running.resolve())
    monkeypatch.setattr(programs.sys, "argv", ["/somewhere/pytest"])
    assert programs.mirror_command() == str(Path("/usr/local/bin/mirror").resolve())


def test_a_program_with_no_route_to_call_still_starts_and_says_so(project: Project) -> None:  # noqa: F811
    """Seen in the portal: choosing Codex in a world whose only route was Anthropic's ended
    in an error after Start. The route is added at the Model step instead."""
    listed = {p.id: p for p in programs.with_routes(project, programs.list_programs(look=False))}
    assert all(p.route is None for p in listed.values())  # the world has no route yet
    fields = programs.apply(project, "builder", "codex", "engineer")
    assert "model" not in fields and fields["env"]["ASSIST_PROVIDER"] == "openai"
    with pytest.raises(MirrorError, match="no model route called"):
        programs.apply(project, "other", "codex", "engineer", model="nonesuch")


def test_the_folder_browser_stays_in_the_home_and_world_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mirrordimensions.portal import server

    home, world, other = tmp_path / "home", tmp_path / "world", tmp_path / "elsewhere"
    for folder in (home / "agents" / "helper", world / "agent-programs", other):
        folder.mkdir(parents=True)
    (home / "agents" / "helper" / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    monkeypatch.setattr(server.Path, "home", lambda: home)
    top = server._folders("", world)  # pyright: ignore[reportPrivateUsage]
    assert [f.name for f in top.folders] == ["agents"] and top.parent is None
    inside = server._folders(str(home / "agents"), world)  # pyright: ignore[reportPrivateUsage]
    assert inside.folders[0].buildable and inside.parent is not None
    assert server._folders(str(world), world).parent is None  # pyright: ignore[reportPrivateUsage]
    for outside in (str(other), str(home / ".." / "elsewhere"), str(tmp_path)):
        with pytest.raises(MirrorError, match="home folder and this world"):
            server._folders(outside, world)  # pyright: ignore[reportPrivateUsage]
