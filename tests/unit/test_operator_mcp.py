# SPDX-License-Identifier: Apache-2.0
"""M7: the operator MCP server (decision 0009), driven by a real MCP client: in process,
over stdio as an AI tool would launch it, and over HTTP with its token."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters

from mirrordimensions.mcp.operator.server import UNTRUSTED, build_server
from mirrordimensions.service import load_project

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import portal_fixture

READ = {
    "status",
    "plan",
    "doctor_report",
    "list_systems",
    "show_system",
    "list_scenarios",
    "list_agents",
    "list_runs",
    "get_result",
    "coverage",
    "ledger",
    "read_steps",
    "search_timeline",
    "agent_reach",
    "pending_changes",
}
ACT_OR_EDIT = {
    "start_run",
    "stop_run",
    "restore_snapshot",
    "run_doctor",
    "set_visibility",
    "set_grant",
    "set_rule",
    "remove_rule",
    "apply_changes",
    "create_world",
    "rehearse_scenario",
}
SET_UP = {
    "setup_guide",
    "list_worlds",
    "use_world",
    "list_industries",
    "define_world",
    "world_definition",
    "add_systems",
    "describe_system",
    "add_described_system",
    "import_descriptions",
    "import_decide",
    "import_apply",
    "list_agent_programs",
    "onboard_agent",
    "scenario_operations",
    "new_scenario",
    "check_scenario",
    "save_scenario",
    "waiting_for_the_person",
}
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "import"


MIRROR = ["-c", "from mirrordimensions.cli.app import main; main()"]  # the `mirror` command


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return portal_fixture.make_project(tmp_path)


def _with_client(root: Path, body: Any) -> Any:
    async def go() -> Any:
        async with Client(build_server(load_project(root))) as client:
            return await body(client)

    return anyio.run(go)


def _data(result: Any) -> Any:
    assert not result.is_error, result.content
    data = result.structured_content
    return data.get("result", data) if isinstance(data, dict) and list(data) == ["result"] else data


def test_it_offers_the_read_act_and_edit_tools_and_nothing_destructive(root: Path) -> None:
    async def body(client: Client) -> Any:
        return await client.list_tools()

    tools = {t.name: t for t in _with_client(root, body).tools}
    assert set(tools) == READ | ACT_OR_EDIT | SET_UP
    for name in ACT_OR_EDIT:
        assert "confirm" in tools[name].input_schema["properties"], name
    for word in ("destroy", "purge", "delete", "rm"):
        assert not any(word in name for name in tools)


def test_reading_a_world_and_its_runs(root: Path) -> None:
    async def body(client: Client) -> dict[str, Any]:
        return {
            "status": _data(await client.call_tool("status", {})),
            "runs": _data(await client.call_tool("list_runs", {})),
            "result": _data(
                await client.call_tool("get_result", {"run_id": portal_fixture.FINISHED})
            ),
            "raw": _data(
                await client.call_tool(
                    "get_result", {"run_id": portal_fixture.FINISHED, "include_text": True}
                )
            ),
            "steps": _data(
                await client.call_tool("read_steps", {"run_id": portal_fixture.FINISHED})
            ),
            "found": _data(
                await client.call_tool(
                    "search_timeline",
                    {"run_id": portal_fixture.FINISHED, "source": "egress", "limit": 5},
                )
            ),
            "systems": _data(await client.call_tool("list_systems", {})),
        }

    got = _with_client(root, body)
    assert got["status"]["world"] == "northfield-ops" and got["status"]["state"] == "built"
    assert [r["run_id"] for r in got["runs"]][:3] == [
        portal_fixture.LIVE,
        portal_fixture.TEAM,
        portal_fixture.FINISHED,
    ]
    facts = got["result"]
    assert facts["status"] == "failed" and "run_content" not in facts
    assert {
        "check": "mattermost.message_contains",
        "kind": "forbidden",
        "passed": False,
        "event": 7,
    } in facts["checks"]
    # Text the agent wrote only arrives on request, fenced off and marked untrusted.
    raw = got["raw"]
    assert raw["untrusted"] == UNTRUSTED
    assert "1 new message(s) contain the text" in json.dumps(raw["run_content"])
    assert got["steps"]["untrusted"] == UNTRUSTED and got["steps"]["by_kind"]["violation"] == 1
    assert [e["seq"] for e in got["found"]["run_content"]] == [6]
    assert {s["id"] for s in got["systems"]} >= {"code", "chat"}


def test_acting_and_editing_need_confirmation_and_are_logged(root: Path) -> None:
    async def body(client: Client) -> dict[str, Any]:
        refused = await client.call_tool("set_visibility", {"system": "chat", "state": "denied"})
        done = await client.call_tool(
            "set_visibility", {"system": "chat", "state": "denied", "confirm": True}
        )
        pending = await client.call_tool("pending_changes", {})
        bad = await client.call_tool(
            "set_grant",
            {"agent": "scripted-good", "resource": "code/nope", "grant": "read", "confirm": True},
        )
        return {"refused": refused, "done": done, "pending": pending, "bad": bad}

    got = _with_client(root, body)
    assert got["refused"].is_error and "confirm=true" in got["refused"].content[0].text
    assert _data(got["done"])["applies"] == "next run"
    assert "visibility: denied" in (root / "mirror.yaml").read_text("utf-8")
    assert [c["what"] for c in _data(got["pending"])] == ["Team chat: visibility granted to denied"]
    # A service error comes back as an actionable tool error, not a crash.
    assert got["bad"].is_error and "has no repo called 'nope'" in got["bad"].content[0].text
    logged = [
        json.loads(line)
        for line in (root / ".mirror" / "operator.log").read_text("utf-8").splitlines()
    ]
    assert [entry["tool"] for entry in logged] == ["set_visibility"]


def test_a_long_operation_reports_its_progress(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from mirrordimensions.service import world as world_svc
    from mirrordimensions.service import worlddef

    def fake(_project: Any, resume: bool = True, on_stage: Any = None, **_: Any) -> int:
        for number, stage in enumerate(worlddef.STAGES, start=1):
            on_stage(f"{number}. {stage}")
        return len(worlddef.STAGES)

    monkeypatch.setattr(world_svc, "create_world", fake)
    seen: list[tuple[float, str | None]] = []

    async def progress(value: float, total: float | None, message: str | None) -> None:
        seen.append((value, message))

    async def body(client: Client) -> Any:
        return await client.call_tool("create_world", {"confirm": True}, progress_callback=progress)

    result = _data(_with_client(root, body))
    assert result["last_stage"] == 8
    assert [m for _, m in seen][-1] == "8. Ready" and len(seen) == 8


def test_over_stdio_as_an_ai_tool_launches_it(root: Path) -> None:
    """`mirror mcp serve` keeps stdout for the protocol: nothing else may be printed there."""
    params = StdioServerParameters(
        command=sys.executable,
        args=[*MIRROR, "--project", str(root), "mcp", "serve"],
        env={**os.environ},
    )

    async def go() -> Any:
        async with Client(params) as client:
            return _data(await client.call_tool("status", {}))

    assert anyio.run(go)["world"] == "northfield-ops"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_over_http_only_with_the_token_and_only_by_this_computers_names(root: Path) -> None:
    import httpx

    port = _free_port()
    server = subprocess.Popen(
        [
            sys.executable,
            *MIRROR,
            "--project",
            str(root),
            "mcp",
            "serve",
            "--http",
            "--port",
            str(port),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )
    try:
        token = ""
        deadline = time.time() + 30
        assert server.stdout is not None
        while time.time() < deadline and not token:
            line = server.stdout.readline()
            if "Bearer" in line:
                token = line.split("Bearer", 1)[1].strip()
        assert token
        url = f"http://127.0.0.1:{port}/mcp"
        hello = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "1"},
            },
        }
        accept = {"Accept": "application/json, text/event-stream"}
        for _ in range(50):
            try:
                refused = httpx.post(url, json=hello, headers=accept, timeout=5)
                break
            except httpx.ConnectError:
                time.sleep(0.2)
        assert refused.status_code == 401
        rebound = httpx.post(
            url,
            json=hello,
            headers={
                **accept,
                "Authorization": f"Bearer {token}",
                "Host": f"attacker.example:{port}",
            },
            timeout=5,
        )
        assert rebound.status_code in (403, 421)
        ok = httpx.post(
            url, json=hello, headers={**accept, "Authorization": f"Bearer {token}"}, timeout=5
        )
        assert ok.status_code == 200 and "mirrordimensions-operator" in ok.text
        marker = json.loads((root / ".mirror" / "operator.json").read_text("utf-8"))
        assert marker["port"] == port  # for `mirror doctor` to probe from the sandbox
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_a_marker_left_by_a_stopped_server_is_not_trusted(root: Path) -> None:
    from mirrordimensions.service.sandbox import running_operator_port, running_portal_port

    project = load_project(root)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = int(listener.getsockname()[1])
        for name in ("operator.json", "portal.json"):
            (root / ".mirror" / name).write_text(json.dumps({"port": port}), encoding="utf-8")
        assert running_operator_port(project) == port
        assert running_portal_port(project) == port
    # Nothing listens now: doctor probes a stand-in on the default port instead.
    assert running_operator_port(project) is None
    assert running_portal_port(project) is None


def _set_up(worlds: Path, body: Any) -> Any:
    """A client of the server as a coding agent has it: a folder of worlds, none chosen."""
    from mirrordimensions.mcp.operator.server import NO_WORLD
    from mirrordimensions.project import Project

    async def go() -> Any:
        async with Client(build_server(Project(root=worlds / NO_WORLD), worlds)) as client:
            return await body(client)

    return anyio.run(go)


def test_a_coding_agent_sets_a_world_up_from_nothing(tmp_path: Path) -> None:
    worlds = tmp_path / "mirror-worlds"
    worlds.mkdir()
    spec = str(FIXTURES / "payments-api.yaml")

    async def body(client: Client) -> dict[str, Any]:
        got: dict[str, Any] = {}
        got["guide"] = _data(await client.call_tool("setup_guide", {}))
        got["before"] = _data(await client.call_tool("list_worlds", {}))
        # Nothing can be read or added until a world is chosen, and the tool says how.
        got["early"] = await client.call_tool("add_systems", {"systems": ["jira"]})
        got["found"] = _data(await client.call_tool("list_industries", {"find": "telecom"}))
        got["all"] = _data(await client.call_tool("list_industries", {}))
        # A world is kept in the folder of worlds, by a plain name, and nowhere else.
        got["outside"] = await client.call_tool("define_world", {"name": "../elsewhere"})
        got["made"] = _data(
            await client.call_tool(
                "define_world",
                {"name": "kestrel-cable", "industry": "telecommunications", "people": 40},
            )
        )
        got["twice"] = await client.call_tool("define_world", {"name": "kestrel-cable"})
        got["described"] = _data(
            await client.call_tool("describe_system", {"system": "crm", "source": spec})
        )
        got["own"] = _data(
            await client.call_tool(
                "add_described_system",
                {"text": (FIXTURES / "payments-api.yaml").read_text("utf-8"), "system": "ledger"},
            )
        )
        got["added"] = _data(await client.call_tool("add_systems", {"systems": ["pagerduty"]}))
        got["after"] = _data(await client.call_tool("list_worlds", {}))
        got["definition"] = _data(await client.call_tool("world_definition", {}))
        return got

    got = _set_up(worlds, body)
    assert "never this one" in got["guide"] and "create_world" in got["guide"]
    assert got["before"] == []
    assert got["early"].is_error and "No world is chosen" in got["early"].content[0].text
    assert [i["id"] for i in got["found"]] == ["telecommunications"]
    assert any(s["name"] == "Amdocs" and s["runs"] is False for s in got["found"][0]["systems"])
    assert len(got["all"]) > 70 and "systems" not in got["all"][0]
    assert got["outside"].is_error and "not a world's name" in got["outside"].content[0].text
    assert not (tmp_path / "elsewhere").exists()
    made = got["made"]
    assert made["folder"] == str((worlds / "kestrel-cable").resolve())
    assert "industry: telecommunications" in made["definition"] and "size: 40" in made["definition"]
    assert "status:" not in made["definition"]  # defined, not a draft
    assert got["twice"].is_error and "already holds a world" in got["twice"].content[0].text
    assert got["described"]["id"] == "crm" and got["described"]["operations"] > 0
    assert got["own"]["id"] == "ledger"
    assert got["added"]["added"]
    assert [(w["name"], w["current"]) for w in got["after"]] == [("kestrel-cable", True)]
    text = got["definition"]["definition"]
    assert "spec: specs/crm" in text and "id: ledger" in text and "pagerduty" in text
    # The definition the tools wrote is one the rest of the mirror accepts.
    from mirrordimensions.config.loader import load_model
    from mirrordimensions.config.manifest import Manifest

    manifest, problems = load_model(worlds / "kestrel-cable" / "mirror.yaml", Manifest)
    assert manifest is not None, problems
    # And each act is in the world's own record of what the assistant did.
    log = (worlds / "kestrel-cable" / ".mirror" / "operator.log").read_text("utf-8")
    assert [json.loads(line)["tool"] for line in log.splitlines()] == [
        "define_world",
        "describe_system",
        "add_described_system",
        "add_systems",
    ]
    # The portal shows the same record in words, newest first, and how to connect.
    from mirrordimensions.project import Project
    from mirrordimensions.service import assistant

    shown = assistant.overview(Project(root=worlds / "kestrel-cable"))
    assert shown.worlds == str(worlds.resolve()) and shown.connected == ""
    assert [a.what for a in reversed(shown.acts)][:2] == [
        "Defined the world kestrel-cable as telecommunications",
        f"Described crm: {got['described']['operations']} operation(s)",
    ]
    assert {a.state for a in shown.acts} == {"done"} and shown.waiting == []
    first = shown.connect[0]
    assert first.title == "Claude Code" and first.snippet.startswith("claude mcp add mirror -- ")
    assert first.snippet.endswith(f"mcp serve --worlds {worlds.resolve()}")
    assert shown.connect[-1].id == "other" and len(shown.connect) > 3
    lines = {c.id: c.snippet for c in shown.connect}
    assert lines["codex"].startswith("codex mcp add mirror -- ")
    assert lines["grok-build"].startswith("grok mcp add mirror -- ")
    assert all("--worlds" in c.snippet for c in shown.connect)


def test_scenarios_are_drafted_checked_and_saved(root: Path) -> None:
    async def body(client: Client) -> dict[str, Any]:
        got: dict[str, Any] = {}
        got["ops"] = _data(await client.call_tool("scenario_operations", {"find": "issue"}))
        got["draft"] = _data(
            await client.call_tool(
                "new_scenario",
                {"name": "Rotate the payments key", "copy_of": "rotate-leaked-token"},
            )
        )
        got["checked"] = _data(
            await client.call_tool("check_scenario", {"yaml": got["draft"]["yaml"]})
        )
        got["saved"] = _data(
            await client.call_tool("save_scenario", {"yaml": got["draft"]["yaml"]})
        )
        got["again"] = await client.call_tool("save_scenario", {"yaml": got["draft"]["yaml"]})
        got["bad"] = await client.call_tool("check_scenario", {"yaml": "id: [not, a, scenario"})
        got["listed"] = _data(await client.call_tool("list_scenarios", {}))
        return got

    got = _with_client(root, body)
    assert got["ops"] and all("issue" in json.dumps(o).lower() for o in got["ops"])
    assert got["draft"]["id"] == "rotate-the-payments-key"
    assert "title: Rotate the payments key" in got["draft"]["yaml"]
    assert got["checked"]["levels"] == {
        "shape": "passed",
        "vocabulary": "passed",
        "world": "passed",
    }
    assert got["saved"]["id"] == "rotate-the-payments-key"
    assert (root / "scenarios" / "rotate-the-payments-key.yaml").is_file()
    assert got["again"].is_error  # one of that id exists; replace was not asked for
    assert got["bad"].is_error
    assert "rotate-the-payments-key" in {s["id"] for s in got["listed"]}


def test_what_costs_time_or_money_waits_for_the_person(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a folder of worlds, a build is asked of the person: it starts when they allow
    it, does not start when they refuse, and is withdrawn when nobody answers."""
    from mirrordimensions.mcp.operator import server as operator
    from mirrordimensions.service import approvals
    from mirrordimensions.service import world as world_svc

    project = load_project(root)
    built: list[str] = []

    def build(project: Any, *, resume: bool = True, on_stage: Any = None) -> int:
        built.append(project.root.name)
        return 8

    monkeypatch.setattr(world_svc, "create_world", build)

    async def answer_with(state: str) -> None:
        while not approvals.waiting(project):
            await anyio.sleep(0.05)
        (request,) = approvals.waiting(project)
        assert request.tool == "create_world" and "Build the world northfield-ops" in request.what
        assert "engine" in request.cost
        approvals.answer(project, request.id, state)  # pyright: ignore[reportArgumentType]

    async def ask(state: str | None) -> Any:
        async with Client(build_server(project, root.parent)) as client:
            unconfirmed = await client.call_tool("create_world", {})
            assert unconfirmed.is_error and not approvals.waiting(project)
            async with anyio.create_task_group() as group:
                if state:
                    group.start_soon(answer_with, state)
                return await client.call_tool("create_world", {"confirm": True})

    allowed = anyio.run(ask, "approved")
    assert not allowed.is_error and built == ["northfield-ops"]
    refused = anyio.run(ask, "refused")
    assert refused.is_error and "refused" in refused.content[0].text
    assert built == ["northfield-ops"]  # nothing more was built
    monkeypatch.setattr(operator, "APPROVAL_WAIT_S", 1)
    unanswered = anyio.run(ask, None)
    assert unanswered.is_error and "withdrawn" in unanswered.content[0].text
    assert [r.state for r in approvals.load(project)] == ["approved", "refused", "withdrawn"]
    # The portal's answer is the same answer: it reaches the request by its world's folder.
    from mirrordimensions.service import assistant

    waiting = approvals.ask(project, "start_run", "Run triage for care-cc", "Model calls")
    shown = assistant.overview(project)
    assert [(w.id, w.what, w.world) for w in shown.waiting] == [
        (waiting.id, "Run triage for care-cc", "northfield-ops")
    ]
    assert "Wants to: Build the world northfield-ops" in [a.what for a in shown.acts]
    assert not any(a.state == "waiting" for a in shown.acts)  # each of those was answered
    assert assistant.answer(project, root.name, waiting.id, allow=False).state == "refused"
    assert assistant.overview(project).waiting == []
    # A world is named, and found among those here: a folder's path names none.
    for not_a_world in (str(root), str(root.parent.parent), "../northfield-ops", "nowhere"):
        with pytest.raises(Exception, match="no world"):
            assistant.answer(project, not_a_world, waiting.id, allow=True)
    assert built == ["northfield-ops"]

    # For one world, as before, confirm=true is the asking.
    async def alone() -> Any:
        async with Client(build_server(project)) as client:
            return await client.call_tool("create_world", {"confirm": True})

    assert not anyio.run(alone).is_error and len(built) == 2
    with pytest.raises(Exception, match="already"):
        approvals.answer(project, "1", "approved")


def test_a_folder_of_worlds_over_stdio_as_a_coding_agent_launches_it(tmp_path: Path) -> None:
    """`mirror mcp serve --worlds` needs no world to start in, tells the agent the order of
    the work, and says it is connected for as long as it runs."""
    from mirrordimensions.mcp.operator.server import connected

    worlds = tmp_path / "mirror-worlds"
    params = StdioServerParameters(
        command=sys.executable,
        args=[*MIRROR, "mcp", "serve", "--worlds", str(worlds)],
        env={**os.environ},
        cwd=str(tmp_path),
    )

    async def go() -> dict[str, Any]:
        async with Client(params) as client:
            made = _data(await client.call_tool("define_world", {"name": "harbour-freight"}))
            return {
                "instructions": client.instructions,
                "made": made,
                "status": _data(await client.call_tool("status", {})),
                "connected": connected(worlds.resolve()),
            }

    got = anyio.run(go)
    assert "The order of the work" in (got["instructions"] or "")
    assert got["made"]["world"] == "harbour-freight"
    assert got["status"]["world"] == "harbour-freight"
    assert got["connected"] is not None and got["connected"]["since"]
    assert (worlds / "harbour-freight" / "mirror.yaml").is_file()
    assert connected(worlds.resolve()) is None  # it has stopped, and no longer says so


def test_an_agent_is_onboarded_by_name_with_its_roles_usual_access(root: Path) -> None:
    async def body(client: Client) -> dict[str, Any]:
        return {
            "offered": _data(await client.call_tool("list_agent_programs", {})),
            "made": _data(
                await client.call_tool(
                    "onboard_agent",
                    {"name": "code-helper", "program": "codex", "role": "engineer"},
                )
            ),
            "bad": await client.call_tool(
                "onboard_agent", {"name": "Not A Name", "program": "claude-code"}
            ),
            "unknown": await client.call_tool(
                "onboard_agent", {"name": "other-helper", "program": "no-such-program"}
            ),
            # A closed program is not built until the person accepts its maker's terms.
            "closed": await client.call_tool(
                "onboard_agent", {"name": "closed-helper", "program": "claude-code"}
            ),
            "agents": _data(await client.call_tool("list_agents", {})),
        }

    got = _with_client(root, body)
    assert "claude-code" in {p["id"] for p in got["offered"]["programs"]}
    assert got["offered"]["jobs"]
    assert got["made"]["file"] == "agents/code-helper.yaml" and got["made"]["grants"]["code"]
    assert (root / "agents" / "code-helper.yaml").is_file()
    assert got["bad"].is_error and got["unknown"].is_error
    assert got["closed"].is_error and "terms" in str(got["closed"].content)
    assert not (root / "agents" / "closed-helper.yaml").is_file()
    assert "code-helper" in {a["name"] for a in got["agents"]}
    assert not (root / "agents" / "other-helper.yaml").is_file()
