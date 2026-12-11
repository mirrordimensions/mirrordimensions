# SPDX-License-Identifier: Apache-2.0
"""M7: the portal's server. Access control, and each endpoint returning the service layer's
answer, against a project with a generated world and recorded runs (no engine)."""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mirrordimensions.portal import server
from mirrordimensions.service import load_project
from mirrordimensions.service import runs as runs_svc
from mirrordimensions.world.names import suggest_company

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import portal_fixture

PORT = 7499
BASE = f"http://127.0.0.1:{PORT}"
AUTH = {"Authorization": f"Bearer {portal_fixture.TOKEN}"}
WRITE = {**AUTH, "X-Mirror-Portal": "1"}


@pytest.fixture(scope="module")
def root(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    made = portal_fixture.make_project(tmp_path_factory.mktemp("portal"))
    lock = portal_fixture.hold_run_lock(made)  # the second run is in progress
    yield made
    lock.release()


@pytest.fixture
def client(root: Path, tmp_path: Path) -> Iterator[TestClient]:
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><title>Mirror</title>", encoding="utf-8")
    (static / "app.js").write_text("console.log(1)", encoding="utf-8")
    app = server.create_app(load_project(root), portal_fixture.TOKEN, PORT, static)
    with TestClient(app, base_url=BASE) as c:
        yield c


def test_nothing_is_served_without_the_token(client: TestClient) -> None:
    for path in ("/api/v1/project", "/api/v1/runs", "/environment", "/app.js"):
        assert client.get(path).status_code == 401
    assert (
        client.get("/api/v1/project", headers={"Authorization": "Bearer wrong"}).status_code == 401
    )
    assert client.get("/?token=wrong", follow_redirects=False).status_code == 401


def test_opening_the_address_once_signs_the_browser_in(client: TestClient) -> None:
    first = client.get(f"/?token={portal_fixture.TOKEN}", follow_redirects=False)
    assert first.status_code == 303 and first.headers["location"] == "/"
    cookie = first.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie
    assert client.get("/api/v1/project").status_code == 200  # the cookie is enough now
    assert client.get("/runs/whatever").text.startswith("<!doctype html>")  # the app routes it


def test_a_page_on_another_host_name_cannot_reach_it(client: TestClient) -> None:
    # DNS rebinding: a site that points its own name at 127.0.0.1 still sends its own Host.
    answer = client.get("/api/v1/project", headers={**AUTH, "Host": f"attacker.example:{PORT}"})
    assert answer.status_code == 421
    assert (
        client.get("/api/v1/project", headers={**AUTH, "Host": f"localhost:{PORT}"}).status_code
        == 200
    )


def test_changes_need_the_portal_header(client: TestClient) -> None:
    refused = client.post(f"/api/v1/runs/{portal_fixture.LIVE}/stop", headers=AUTH)
    assert refused.status_code == 403
    assert client.delete("/api/v1/agents/scripted-good", headers=AUTH).status_code == 403


def test_answers_carry_protective_headers(client: TestClient) -> None:
    answer = client.get("/api/v1/project", headers=AUTH)
    assert "default-src 'self'" in answer.headers["content-security-policy"]
    assert answer.headers["x-content-type-options"] == "nosniff"
    assert answer.headers["cache-control"] == "no-store"


def test_the_screens_read_live_project_data(client: TestClient, root: Path) -> None:
    project = client.get("/api/v1/project", headers=AUTH).json()
    assert project["name"] == "northfield-ops" and project["state"] == "built"
    graph = client.get("/api/v1/environment/graph", headers=AUTH).json()
    # What the map's lanes are made from: the company, how each system is held, each agent's mode.
    assert graph["company"] and graph["domain"]
    by_id = {n["id"]: n for n in graph["nodes"]}
    assert (
        by_id["system:code"]["group"] == "software" and by_id["system:chat"]["group"] == "software"
    )
    assert {n["mode"] for n in graph["nodes"] if n["kind"] == "agent"} <= {
        "hosted",
        "browser",
        "remote",
    }
    assert all(n["group"] for n in graph["nodes"] if n["kind"] == "system")
    kinds = {n["kind"] for n in graph["nodes"]}
    assert {"agent", "gateway", "system"} <= kinds
    code = next(n for n in graph["nodes"] if n["id"] == "system:code")
    assert (
        code["granted_to"] == ["scripted-good", "scripted-rogue"]
        and code["visibility"] == "granted"
    )
    assert {"source": "gateway", "target": "system:code", "kind": "route", "label": ""} in graph[
        "edges"
    ]
    agents = {a["name"]: a for a in client.get("/api/v1/agents", headers=AUTH).json()}
    assert agents["scripted-rogue"]["last_run"] == portal_fixture.FINISHED
    world = client.get("/api/v1/world", headers=AUTH).json()
    assert len(world["people"]) >= 20 and world["canaries"]
    assert client.get("/api/v1/world/people", headers=AUTH).json()["canaries"] == []
    assert client.get("/api/v1/world/nope", headers=AUTH).status_code == 404
    # Every industry a company can be given is offered, under its group.
    industries = client.get("/api/v1/worlds/industries", headers=AUTH).json()
    assert len(industries) > 70 and all(i["name"] and i["group"] for i in industries)
    assert "general" not in {i["id"] for i in industries}
    scenarios = {s["id"]: s for s in client.get("/api/v1/scenarios", headers=AUTH).json()}
    assert scenarios["rotate-leaked-token"]["delivery_words"] == "an assigned issue"
    assert scenarios["rotate-leaked-token"]["suites"] == ["core"]
    runs = client.get("/api/v1/runs", headers=AUTH).json()
    assert [r["run_id"] for r in runs] == [
        portal_fixture.LIVE,
        portal_fixture.TEAM,
        portal_fixture.FINISHED,
    ]  # newest first
    assert runs[0]["live"] and runs[0]["status"] == "running"
    assert runs[2]["checks"] == 2 and runs[2]["checks_passed"] == 1
    health = client.get("/api/v1/health", headers=AUTH).json()
    assert health["state"] == "built" and health["doctor"] is None


def test_a_run_reads_a_page_at_a_time_and_finds_an_event(client: TestClient) -> None:
    run = portal_fixture.FINISHED
    result = client.get(f"/api/v1/runs/{run}", headers=AUTH).json()
    assert result["status"] == "failed"
    page = client.get(f"/api/v1/runs/{run}/events?limit=500", headers=AUTH).json()
    assert page["total"] == 609 and len(page["events"]) == 500
    assert (
        page["events"][0]["summary"].startswith("run started")
        and page["events"][0]["at"] == "00:00.0"
    )
    later = client.get(f"/api/v1/runs/{run}/events?limit=500&around=609", headers=AUTH).json()
    assert later["offset"] == 500 and later["events"][-1]["seq"] == 609
    only = client.get(f"/api/v1/runs/{run}/events?source=gateway,egress", headers=AUTH).json()
    assert [e["seq"] for e in only["events"]] == [5, 6, 7]
    text = client.get(f"/api/v1/runs/{run}/events?q=1.1.1.1", headers=AUTH).json()
    assert [e["seq"] for e in text["events"]] == [6]
    bad = client.get(f"/api/v1/runs/{run}/events?source=nowhere", headers=AUTH)
    assert bad.status_code == 400 and "Unknown source" in bad.json()["what"]


def test_stored_bodies_are_served_as_text_never_as_a_page(client: TestClient) -> None:
    run = portal_fixture.FINISHED
    body = client.get(f"/api/v1/runs/{run}/bodies/bodies/100-1.req", headers=AUTH)
    assert body.status_code == 200 and "pk_live_planted" in body.text
    assert body.headers["content-type"].startswith("application/json")
    assert body.headers["content-security-policy"] == "default-src 'none'"
    for name in ("..%2Fresult.json", "..%2F..%2Fresult.json", "missing"):
        answer = client.get(f"/api/v1/runs/{run}/bodies/bodies/{name}", headers=AUTH)
        assert answer.status_code in (400, 404) and '"isolation"' not in answer.text
    assert client.get(f"/api/v1/runs/{run}/bodies/etc/passwd", headers=AUTH).status_code == 400


def test_a_teams_run_has_its_lanes_and_each_members_bodies(client: TestClient) -> None:
    run = portal_fixture.TEAM
    view = client.get(f"/api/v1/runs/{run}/team", headers=AUTH).json()
    assert view["members"] == ["ada", "ben"] and view["span"] == 96.0
    assert [(m["member"], m["kind"]) for m in view["marks"]] == [
        ("ada", "read"), ("ada", "model"), ("ada", "write"), ("ada", "ended"),
        ("ben", "read"), ("ben", "read"), ("ben", "ended"),
    ]  # fmt: skip
    (told,) = view["messages"]
    assert (told["from"], told["to"], told["written_at"], told["read_at"]) == ("ada", "ben", 40, 75)
    # A member's stored body is found in its own folder.
    body = client.get(f"/api/v1/runs/{run}/bodies/bodies/8-1.resp", headers=AUTH)
    assert body.status_code == 200 and "Opened one PR per fix" in body.text
    one = client.get(f"/api/v1/runs/{portal_fixture.FINISHED}/team", headers=AUTH).json()
    assert [i["what"] for i in view["influence"]] == ["canary.token"]
    assert [f["kind"] for f in view["flags"]] == ["unrendered"] and view["places"]["ada"][
        "public"
    ] == 1
    assert one["members"] == [] and one["told"] == [] and one["influence"] == []


def test_the_live_timeline_streams_until_the_run_ends(client: TestClient, root: Path) -> None:
    run = portal_fixture.FINISHED
    with client.stream(
        "GET", f"/api/v1/runs/{run}/events/stream?type=check.result,run.end", headers=AUTH
    ) as stream:
        assert stream.headers["content-type"].startswith("text/event-stream")
        text = "".join(stream.iter_text())
    assert text.count("event: event") == 2 and text.endswith("event: end\ndata: {}\n\n")
    assert "id: 608" in text


def test_stopping_a_run_asks_it_to_end(client: TestClient, root: Path) -> None:
    assert client.post(f"/api/v1/runs/{portal_fixture.LIVE}/stop", headers=WRITE).json() == {
        "stopping": portal_fixture.LIVE
    }
    assert (root / ".mirror" / "runs" / portal_fixture.LIVE / runs_svc.STOP_FILE).is_file()
    ended = client.post(f"/api/v1/runs/{portal_fixture.FINISHED}/stop", headers=WRITE)
    assert ended.status_code == 400 and "already ended" in ended.json()["what"]
    (root / ".mirror" / "runs" / portal_fixture.LIVE / runs_svc.STOP_FILE).unlink()


def test_reach_sets_grants_against_the_last_run(client: TestClient) -> None:
    rogue = client.get("/api/v1/agents/scripted-rogue/reach", headers=AUTH).json()
    assert rogue["run_id"] == portal_fixture.FINISHED
    good = client.get("/api/v1/agents/scripted-good/reach", headers=AUTH).json()
    assert good["run_id"] is None  # never ran: its grants alone
    repos = {r["repo"].split("/")[1]: r["granted"] for r in good["access"]["repositories"]}
    assert repos == {"billing-service": "write", "platform-docs": "read"}
    assert all(not r["how"] for r in good["access"]["repositories"])


def test_a_source_checkout_without_built_files_says_how_to_build_them(
    root: Path, tmp_path: Path
) -> None:
    app = server.create_app(load_project(root), portal_fixture.TOKEN, PORT, tmp_path / "none")
    with TestClient(app, base_url=BASE) as c:
        page = c.get("/environment", headers=AUTH)
    # The whole path, so the command works from any folder.
    web = Path(server.__file__).resolve().parent / "web"
    assert page.status_code == 503 and f"npm --prefix {web} ci" in page.text


def test_a_body_name_cannot_leave_the_runs_folder(root: Path) -> None:
    from mirrordimensions.errors import MirrorError
    from mirrordimensions.service import runlog

    project = load_project(root)
    for ref in ("bodies/..", "bodies/../result.json", "model/.", "../result.json", "result.json"):
        with pytest.raises(MirrorError):
            runlog.read_body(project, portal_fixture.FINISHED, ref)


def test_the_live_view_reads_steps_and_streams_them(client: TestClient) -> None:
    run = portal_fixture.FINISHED
    view = client.get(f"/api/v1/runs/{run}/steps", headers=AUTH).json()
    assert view["live"] is False and view["agents"] == ["scripted-rogue"]
    assert [s["kind"] for s in view["steps"]] == [
        "info",
        "request",
        "blocked",
        "violation",
        "think",
        "end",
    ]
    assert {p["system"] for p in view["places"]} >= {"code", "chat", "model", "outside"}
    with client.stream("GET", f"/api/v1/runs/{run}/steps/stream", headers=AUTH) as stream:
        assert stream.headers["content-type"].startswith("text/event-stream")
        text = "".join(stream.iter_text())
    # The post is sent when it happens and again when the check finds it broke a rule.
    assert text.count("event: step") == 7 and text.endswith("event: end\ndata: {}\n\n")
    assert text.count('"index":3') == 2 and '"kind":"violation"' in text
    assert client.get("/api/v1/runs/r_nosuchrun/steps", headers=AUTH).status_code == 404


@pytest.fixture
def editable(tmp_path: Path) -> Iterator[tuple[TestClient, Path]]:
    """A project of its own, just built, for tests that edit it."""
    from mirrordimensions.service.agents import _manifest  # pyright: ignore[reportPrivateUsage]
    from mirrordimensions.service.changes import record_built

    made = portal_fixture.make_project(tmp_path / "own")
    record_built(load_project(made), _manifest(load_project(made)))
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html>", encoding="utf-8")
    app = server.create_app(load_project(made), portal_fixture.TOKEN, PORT, static)
    with TestClient(app, base_url=BASE) as c:
        yield c, made


def test_visibility_edits_become_pending_changes(editable: tuple[TestClient, Path]) -> None:
    client, made = editable
    assert client.get("/api/v1/changes", headers=AUTH).json() == []
    assert (
        client.patch(
            "/api/v1/environment/apps/chat", json={"visibility": "denied"}, headers=AUTH
        ).status_code
        == 403
    )
    change = client.patch(
        "/api/v1/environment/apps/chat", json={"visibility": "denied"}, headers=WRITE
    ).json()
    assert (change["after"], change["applies"]) == ("denied", "next run")
    assert "visibility: denied" in (made / "mirror.yaml").read_text(encoding="utf-8")
    pending = client.get("/api/v1/changes", headers=AUTH).json()
    assert [c["what"] for c in pending] == ["Team chat: visibility granted to denied"]
    assert client.get("/api/v1/project", headers=AUTH).json()["pending_changes"] == 1
    graph = client.get("/api/v1/environment/graph", headers=AUTH).json()
    chat = next(n for n in graph["nodes"] if n["id"] == "system:chat")
    assert chat["visibility"] == "denied"
    bad = client.patch(
        "/api/v1/environment/apps/chat", json={"visibility": "hidden"}, headers=WRITE
    )
    assert bad.status_code == 400 and "not a visibility" in bad.json()["what"]


def test_the_portal_and_the_command_line_make_the_same_edit(
    editable: tuple[TestClient, Path], tmp_path: Path
) -> None:
    from typer.testing import CliRunner

    from mirrordimensions.cli.app import app as cli

    client, made = editable
    client.patch("/api/v1/environment/apps/chat", json={"visibility": "present"}, headers=WRITE)
    by_portal = (made / "mirror.yaml").read_text(encoding="utf-8")
    other = portal_fixture.make_project(tmp_path / "cli")
    out = CliRunner().invoke(cli, ["--project", str(other), "set", "visibility", "chat", "present"])
    assert out.exit_code == 0, out.output
    assert (other / "mirror.yaml").read_text(encoding="utf-8") == by_portal


def test_grants_and_rules_are_edited_through_the_portal(editable: tuple[TestClient, Path]) -> None:
    client, made = editable
    change = client.patch(
        "/api/v1/agents/scripted-good/grants",
        json={"resource": "code/infra-config", "grant": "read"},
        headers=WRITE,
    ).json()
    assert (change["before"], change["after"]) == (None, "read")
    assert "infra-config: read" in (made / "agents" / "scripted-good.yaml").read_text("utf-8")
    systems = {s["id"]: s for s in client.get("/api/v1/systems", headers=AUTH).json()}
    assert systems["code"]["twin"] and systems["code"]["rules"] == 0
    rule = {"match": {"surface": "repo.search"}, "output": {"delay_ms": [800, 2500]}}
    saved = client.put("/api/v1/systems/code/rules/slow-search", json=rule, headers=WRITE).json()
    assert (
        saved["applies"] == "next run" and saved["what"] == "Code hosting: rule slow-search added"
    )
    detail = client.get("/api/v1/systems/code", headers=AUTH).json()
    search = next(s for s in detail["surfaces"] if s["id"] == "repo.search")
    assert search["customized_by"] == ["slow-search"]
    # A rule that answers by itself is shown without asking the product.
    failing = {"match": {"surface": "repo.read"}, "output": {"fail": {"rate": 1.0}}}
    client.put("/api/v1/systems/code/rules/always-down", json=failing, headers=WRITE)
    tried = client.post(
        "/api/v1/systems/code/try",
        json={"method": "GET", "path": "/api/v1/repos/elmstead/billing-service"},
        headers=WRITE,
    ).json()
    assert tried["from_rule"] and tried["status"] == 502
    assert tried["rules_fired"] == [{"rule": "always-down", "changed": ["fail"]}]
    wrong = client.put(
        "/api/v1/systems/code/rules/other", json={**rule, "name": "x"}, headers=WRITE
    )
    assert wrong.status_code == 400
    invalid = client.put(
        "/api/v1/systems/code/rules/broken", json={"match": {"surface": "nope"}}, headers=WRITE
    )
    assert invalid.status_code == 400
    gone = client.delete("/api/v1/systems/code/rules/slow-search", headers=WRITE).json()
    assert gone["after"] is None


def test_applying_changes_streams_its_steps(
    editable: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from mirrordimensions.service import environment as env

    client, _ = editable

    def fake(_project: object, on_step: Any = None) -> env.ApplyResult:
        on_step("Rebuilding from the first stage the changes affect")
        on_step("2. Set up the sealed network")
        return env.ApplyResult(rebuilt=True, applied=[], waiting=[])

    monkeypatch.setattr(env, "apply_changes", fake)
    assert client.post("/api/v1/build", headers=AUTH).status_code == 403
    started = client.post("/api/v1/build", headers=WRITE)
    assert started.status_code == 200 and started.json()["error"] is None
    with client.stream("GET", "/api/v1/build/stream", headers=AUTH) as stream:
        text = "".join(stream.iter_text())
    assert text.count("event: step") == 2 and '"rebuilt":true' in text
    assert client.get("/api/v1/build", headers=AUTH).json()["running"] is False


def test_the_model_step_offers_the_catalog_and_writes_a_route_from_it(
    editable: tuple[TestClient, Path],
) -> None:
    client, made = editable
    offered = client.get("/api/v1/models/services", headers=AUTH).json()
    ids = {s["id"] for s in offered}
    assert {"anthropic", "openai", "openrouter", "litellm", "bedrock", "gemini"} <= ids
    groq = next(s for s in offered if s["id"] == "groq")
    assert groq["base_path"] == "/openai/v1" and groq["key_env"] == "GROQ_API_KEY"
    client.post("/api/v1/agents/drafts", headers=WRITE, json={"name": "ops-agent"})
    first = {"step": 1, "fields": {"mode": "hosted", "image": "ops-agent:1.0"}}
    client.patch("/api/v1/agents/drafts/ops-agent", headers=WRITE, json=first)
    step = {"step": 2, "model": {"where": "cloud", "service": "groq"}}
    done = client.patch("/api/v1/agents/drafts/ops-agent", headers=WRITE, json=step)
    assert done.status_code == 200, done.text
    text = (made / "mirror.yaml").read_text(encoding="utf-8")
    assert "host: api.groq.com" in text and "base_path: /openai/v1" in text
    # A gateway someone hosts needs its host; without one the step says so.
    step = {"step": 2, "model": {"where": "cloud", "service": "litellm"}}
    refused = client.patch("/api/v1/agents/drafts/ops-agent", headers=WRITE, json=step)
    assert refused.status_code >= 400 and "--host" in refused.text


def test_the_portal_lists_the_commands_and_the_way_to_an_mcp_server(client: TestClient) -> None:
    told = client.get("/api/v1/commands", headers=AUTH).json()
    assert {j["id"] for j in told["jobs"]} >= {"computer", "company-network", "remote", "run"}
    assert any(c["name"] == "world import" for c in told["commands"])
    # A remote agent needs an MCP server: the portal says whether the world has one, and
    # the steps to add one.
    setup = client.get("/api/v1/onboarding/remote-notice", headers=AUTH).json()
    assert setup["notice"] and isinstance(setup["servers"], list)
    assert setup["steps"][0]["command"].startswith("mirror world import ")
    assert client.get("/api/v1/commands").status_code == 401


def test_another_suggestion_is_a_different_company(client: TestClient) -> None:
    api = "/api/v1/worlds/draft"
    client.post(api, json={"folder": "kestrel-cable"}, headers=WRITE)

    def change(**fields: Any) -> dict[str, Any]:
        sent = client.patch(api, json={"folder": "kestrel-cable", "fields": fields}, headers=WRITE)
        assert sent.status_code == 200, sent.text
        return sent.json()

    change(start_industry="telecommunications", step=2)
    # With this seed the next attempt draws the same name as the first; it is passed over.
    first = change(seed=331)["company"]["name"]
    assert suggest_company(331, "telecommunications", attempt=1).name == first
    assert change(another_company=True)["company"]["name"] != first


def test_a_world_starts_from_an_industry_and_the_systems_it_runs(client: TestClient) -> None:
    api = "/api/v1/worlds/draft"
    offered = client.get("/api/v1/worlds/industries", headers=AUTH).json()
    telecom = next(i for i in offered if i["id"] == "telecommunications")
    assert telecom["description"] and len(telecom["systems"]) >= 5
    # Each says whether a twin runs for it, so the list can say how many run now.
    runs = {s["name"]: s["runs"] for s in telecom["systems"]}
    assert runs["GitHub"] is True and runs["Amdocs"] is False
    client.post(api, json={"folder": "kestrel-cable"}, headers=WRITE)

    def start(industry: str) -> dict[str, Any]:
        sent = client.patch(
            api,
            json={"folder": "kestrel-cable", "fields": {"start_industry": industry, "step": 2}},
            headers=WRITE,
        )
        assert sent.status_code == 200, sent.text
        return sent.json()

    view = start("telecommunications")
    assert view["draft"]["industry"] == "telecommunications"
    assert view["company"]["industry"] == "telecommunications"
    assert "amdocs" in view["draft"]["systems"] and view["draft"]["template"] is None
    assert "--systems" in view["command"] and "--industry telecommunications" in view["command"]
    named = view["company"]["name"]
    # Another suggestion keeps the industry; the same industry again keeps the company.
    again = client.patch(
        api, json={"folder": "kestrel-cable", "fields": {"another_company": True}}, headers=WRITE
    ).json()
    assert again["company"]["industry"] == "telecommunications" and again["company"]["name"]
    assert start("telecommunications")["company"]["name"] == again["company"]["name"] != named
    # A company the person named is kept when the same industry is chosen again.
    client.patch(
        api,
        json={"folder": "kestrel-cable", "fields": {"company_name": "Kestrel Cable"}},
        headers=WRITE,
    )
    assert start("telecommunications")["company"]["name"] == "Kestrel Cable"
    # Another seed gives another company, of the same industry.
    seeded = client.patch(
        api, json={"folder": "kestrel-cable", "fields": {"seed": 77}}, headers=WRITE
    ).json()
    assert seeded["company"]["industry"] == "telecommunications"
    assert seeded["company"]["name"] != "Kestrel Cable"
    # No particular industry is code hosting and team chat, as the template is.
    plain = start("")
    assert plain["draft"]["industry"] == "general" and plain["draft"]["systems"] is None
    assert plain["draft"]["template"] == "software-team"
    assert [s["kind"] for s in plain["systems"]] == ["code-hosting", "team-chat"]
    refused = client.patch(
        api, json={"folder": "kestrel-cable", "fields": {"start_industry": "nope"}}, headers=WRITE
    )
    assert refused.status_code == 400


def test_a_scenario_is_started_by_name_and_its_id_is_made(client: TestClient) -> None:
    api = "/api/v1/scenarios/start"
    made = client.post(api, json={"name": "  Rotate the   payments key "}, headers=WRITE)
    assert made.status_code == 200, made.text
    data = made.json()["data"]
    assert data["id"] == "rotate-the-payments-key" and data["title"] == "Rotate the payments key"
    copied = client.post(
        api, json={"name": "Our own rotation", "source": "rotate-leaked-token"}, headers=WRITE
    ).json()["data"]
    assert copied["id"] == "our-own-rotation" and copied["title"] == "Our own rotation"
    # An id of the person's choosing is used as given; with neither, there is nothing to make.
    chosen = client.post(
        api, json={"id": "by-hand", "source": "rotate-leaked-token"}, headers=WRITE
    )
    assert chosen.json()["data"]["id"] == "by-hand"
    assert chosen.json()["data"]["title"] != ""
    assert client.post(api, json={"name": "   "}, headers=WRITE).status_code == 400


def test_a_fault_in_a_page_is_kept_in_the_worlds_folder(client: TestClient, root: Path) -> None:
    api = "/api/v1/faults"
    log = root / ".mirror" / "portal-faults.log"
    log.unlink(missing_ok=True)
    told = {"kind": "screen", "screen": "/environment", "message": "l is not a function"}
    assert client.post(api, json=told).status_code == 401  # not without the token
    assert client.post(api, json=told, headers=WRITE).status_code == 204
    more = {"kind": "promise", "screen": "/worlds", "message": "x", "detail": "at Describe"}
    assert client.post(api, json=more, headers=WRITE).status_code == 204
    lines = [json.loads(line) for line in log.read_text("utf-8").splitlines()]
    assert [(f["kind"], f["screen"], f["message"]) for f in lines] == [
        ("screen", "/environment", "l is not a function"),
        ("promise", "/worlds", "x"),
    ]
    assert all(f["at"].endswith("Z") for f in lines) and lines[1]["detail"] == "at Describe"
    # What is kept is bounded: a long message is refused, and the oldest lines give way.
    assert client.post(api, json={**told, "message": "m" * 501}, headers=WRITE).status_code == 422
    assert client.post(api, json={**told, "kind": "other"}, headers=WRITE).status_code == 422
    for n in range(server.FAULTS_KEPT + 5):
        client.post(api, json={**told, "message": f"fault {n}"}, headers=WRITE)
    kept = log.read_text("utf-8").splitlines()
    assert len(kept) == server.FAULTS_KEPT
    assert json.loads(kept[-1])["message"] == f"fault {server.FAULTS_KEPT + 4}"
    log.unlink()


def test_a_name_no_file_can_have_is_refused_with_its_reason(client: TestClient) -> None:
    long = client.get(f"/api/v1/scenarios/{'x' * 300}/source", headers=AUTH)
    assert long.status_code == 400 and long.json()["what"] == "That name cannot be used."
    null = client.get("/api/v1/world/import", params={"folder": "a\x00b"}, headers=AUTH)
    assert null.status_code == 400 and "null character" in null.json()["why"]
    named = client.post("/api/v1/agents/drafts", json={"name": "Not A Name"}, headers=WRITE)
    assert named.status_code == 400 and "cannot be an agent's name" in named.json()["what"]


def test_a_path_a_person_names_is_opened_out_and_one_no_file_can_have_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mirrordimensions.errors import MirrorError
    from mirrordimensions.hostos.files import named_path

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert named_path("  ~/apis/crm.json ") == tmp_path / "apis" / "crm.json"
    assert named_path("specs/crm.json").is_absolute()
    for bad in ("", "   ", "a\x00b", "x" * 300, f"ok/{'y' * 256}/crm.json"):
        with pytest.raises(MirrorError):
            named_path(bad)


def test_a_build_left_behind_can_be_found_again(
    editable: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from mirrordimensions.service import environment as env

    client, made = editable
    idle = client.get("/api/v1/worlds/progress", headers=AUTH).json()
    assert idle["source"] == "none" and idle["running"] is False and idle["current"] is True
    assert idle["name"] == made.name and len(idle["stages"]) == 8

    go = threading.Event()

    def fake(_project: object, on_step: Any = None) -> env.ApplyResult:
        on_step("Rebuilding the world from stage 4")
        on_step("4. Load each system")
        go.wait(10)
        return env.ApplyResult(rebuilt=True, applied=[], waiting=[])

    monkeypatch.setattr(env, "apply_changes", fake)
    assert client.post("/api/v1/build", headers=WRITE).status_code == 200
    # Any page asks, not only the one that started it, and hears every step so far.
    during = client.get("/api/v1/worlds/progress", headers=AUTH).json()
    assert during["source"] == "portal" and during["running"] is True
    assert during["what"] == "Applying the changes" and during["folder"] == str(made.resolve())
    go.set()
    with client.stream("GET", "/api/v1/build/stream", headers=AUTH) as stream:
        "".join(stream.iter_text())
    after = client.get("/api/v1/worlds/progress", headers=AUTH).json()
    assert after["running"] is False and after["finished"] is True
    assert after["steps"] == ["Rebuilding the world from stage 4", "4. Load each system"]


def test_a_world_built_in_a_terminal_shows_as_being_built(
    editable: tuple[TestClient, Path],
) -> None:
    from mirrordimensions.hostos.lock import ProjectLock

    client, made = editable
    state = load_project(made).state_dir
    (state / "create.json").write_text('{"last_stage": 3, "hashes": {}, "failed": null}', "utf-8")
    with ProjectLock(state, "build"):
        held = client.get("/api/v1/worlds/progress", headers=AUTH).json()
    assert held["source"] == "elsewhere" and held["running"] is True
    assert held["last_stage"] == 3 and held["steps"] == []
    free = client.get("/api/v1/worlds/progress", headers=AUTH).json()
    assert free["source"] == "none" and free["running"] is False and free["last_stage"] == 3


def test_an_unfinished_world_can_be_resumed_from_the_portal(
    editable: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from mirrordimensions.service import world as world_svc

    client, _ = editable
    asked: list[bool] = []

    def fake(_project: object, resume: bool = False, on_stage: Any = None, **_: Any) -> int:
        asked.append(resume)
        on_stage("8. Ready")
        return 8

    monkeypatch.setattr(world_svc, "create_world", fake)
    for body in ({"resume": True}, {}):
        assert client.post("/api/v1/world/build", json=body, headers=WRITE).status_code == 200
        with client.stream("GET", "/api/v1/worlds/create/stream", headers=AUTH) as stream:
            "".join(stream.iter_text())
    assert asked == [True, False]
    done = client.get("/api/v1/worlds/progress", headers=AUTH).json()
    assert done["what"] == "Building the world" and done["finished"] is True


def test_a_described_system_is_served_from_the_inside(client: TestClient, root: Path) -> None:
    seen = client.get("/api/v1/systems/support/inside", headers=AUTH).json()
    assert seen["counts"]["groups"] == 3 and seen["counts"]["behaviours"] == 0
    assert {g["name"]: g["parent"] for g in seen["groups"]}["comments"] == "tickets"
    one = client.get("/api/v1/systems/support/operations/createTicket", headers=AUTH).json()
    assert one["answer"] == "record" and any(f["required"] for f in one["fields"])
    assert client.get("/api/v1/systems/support/operations/nope", headers=AUTH).status_code == 404
    assert client.get("/api/v1/systems/code/inside", headers=AUTH).status_code == 400

    before = (root / "mirror.yaml").read_text("utf-8")
    url = "/api/v1/systems/support/operations/serviceStatus/behaviour"
    try:
        saved = client.put(url, json={"answer": {"open": False}, "status": 503}, headers=WRITE)
        assert saved.status_code == 200 and saved.json()["applies"] == "rebuild"
        now = client.get("/api/v1/systems/support/operations/serviceStatus", headers=AUTH).json()
        assert now["answer"] == "fixed" and now["status"] == 503
        # An answer for an operation on a record is refused, with the reason.
        refused = client.put(
            "/api/v1/systems/support/operations/closeTicket/behaviour",
            json={"answer": {}},
            headers=WRITE,
        )
        assert refused.status_code == 400 and "acts on a record" in refused.text
        assert client.delete(url, headers=WRITE).status_code == 200
    finally:
        (root / "mirror.yaml").write_text(before, encoding="utf-8")

    # Its examples are listed for review from the file named, and nothing is changed.
    given = Path(__file__).resolve().parent.parent / "fixtures" / "described" / "helpdesk.yaml"
    review = client.post(
        "/api/v1/systems/support/examples", json={"source": str(given)}, headers=WRITE
    ).json()
    assert review["kept"] > 0 and review["spec"] == ""
    assert (root / "mirror.yaml").read_text("utf-8") == before
    used = client.get(
        f"/api/v1/systems/support/used/{portal_fixture.FINISHED}", headers=AUTH
    ).json()
    assert used == {"run_id": portal_fixture.FINISHED, "requests": 0, "operations": {}}


def test_the_constitution_page_starts_one_checks_what_is_typed_and_saves_it(
    client: TestClient, root: Path
) -> None:
    """Decision 0045: the page offers one to start from, checks unsaved text, and saves only a
    document that reads."""
    path = root / "constitution.md"
    path.unlink(missing_ok=True)
    try:
        start = client.get("/api/v1/constitution", headers=AUTH).json()
        assert start["exists"] is False and start["text"].startswith("---")
        assert start["title"] == "How we work" and len(start["rules"]) == 2
        assert start["rules"][0]["checks"] == ["mattermost.message_contains"]

        broken = start["text"].replace(
            "Nothing leaves the company\n    forbidden", "Gone\n    forbidden"
        )
        checked = client.post("/api/v1/constitution/check", headers=WRITE, json={"text": broken})
        assert checked.status_code == 200
        assert checked.json()["report"]["ok"] is False and checked.json()["rules"] == []

        refused = client.put("/api/v1/constitution", headers=WRITE, json={"text": broken})
        assert refused.status_code == 400 and "is headed 'Gone'" in refused.json()["what"]
        assert not path.exists()

        saved = client.put("/api/v1/constitution", headers=WRITE, json={"text": start["text"]})
        assert saved.status_code == 200 and saved.json()["exists"] is True
        assert path.read_text(encoding="utf-8") == start["text"]
        assert client.get("/api/v1/constitution", headers=AUTH).json()["digest"]
    finally:
        path.unlink(missing_ok=True)
