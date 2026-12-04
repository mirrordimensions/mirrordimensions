# SPDX-License-Identifier: Apache-2.0
"""M8: world import (decision 0025). The importers against synthetic fixtures, the common
draft, conflicts, decisions, and apply into a world definition that builds."""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from ruamel.yaml import YAML

from mirrordimensions.config.loader import load_model
from mirrordimensions.config.manifest import Manifest
from mirrordimensions.errors import MirrorError
from mirrordimensions.importers import mcp_config, mcp_tools, openapi, terraform
from mirrordimensions.importers._common import load_document
from mirrordimensions.project import Project
from mirrordimensions.service import imports, load_project

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import portal_fixture

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "import"
# Planted in the fixtures to prove they are never kept.
SECRETS = (
    "3f9c2a7be41d8806c5f1e2a9b7d43c6e8f0a1b2c",  # code host token in an MCP server's variables
    "k7wq3n9xpb1rz5tm8dhy2fcs6a",  # chat token
    "Tr0ub4dor-northfield-77",  # database password, sensitive and in an output
    "wJ9pQe2Lr7Vt4Ky8Nc3Hs6Bd1Mf5Gz0XaUoTiRe",  # access key secret
    "AKIAZ7QX3NORTHFIELD1",  # access key id
    "Harbor-Kestrel-2291",  # a user's password
)
PEOPLE = ("Priya Raman", "priya.raman", "@northfield-logistics.com", "orders_admin", "deploy-bot")


def _yaml(path: Path) -> dict[str, Any]:
    return YAML(typ="safe").load(path.read_text(encoding="utf-8"))


def _read(importer: Any, name: str) -> Any:
    path = FIXTURES / name
    data = load_document(path)
    assert importer.detect(path, data)
    return importer.read(path, data)


@pytest.fixture
def project(tmp_path: Path) -> Project:
    return load_project(portal_fixture.make_project(tmp_path))


def _all(project: Project) -> imports.ImportReview:
    return imports.import_sources(project, sorted(FIXTURES.iterdir()))


# -- each importer --------------------------------------------------------------------------


def test_the_mcp_configuration_names_servers_products_and_hostnames() -> None:
    result = _read(mcp_config.McpConfig(), "mcp.json")
    by = {(f.subject, f.kind): f.value for f in result.facts}
    assert by[("mcp:eng-tools", "hostname")] == {
        "hostname": "mcp.northfield-logistics.com",
        "endpoint": "/mcp",
    }
    # Servers on the agent's machine say which products it works in, and where.
    assert by[("gitea", "system")]["product"] == "gitea"
    assert by[("gitea", "hostname")] == {"hostname": "git.northfield-logistics.com"}
    assert by[("mattermost", "hostname")] == {"hostname": "chat.northfield-logistics.com"}
    # One header and two tokens in variables.
    assert result.skipped_secrets == 3


def test_an_exported_tool_list_belongs_to_its_server() -> None:
    result = _read(mcp_tools.McpTools(), "eng-tools.tools.json")
    tools = [f for f in result.facts if f.kind == "tool"]
    assert {f.subject for f in result.facts} == {"mcp:eng-tools"}
    assert len(tools) == 12 and tools[0].value["inputSchema"]["type"] == "object"
    server = next(f for f in result.facts if f.kind == "system").value
    assert server["server_info"] == {"name": "eng-tools", "version": "2.3.1"}


def test_a_swagger_2_description_is_imported_like_an_openapi_3_one() -> None:
    old = {
        "swagger": "2.0",
        "info": {"title": "Dock Scheduling"},
        "host": "docks.northfield-logistics.com",
        "basePath": "/v2",
        "paths": {"/slots": {"get": {"operationId": "listSlots", "responses": {"200": {}}}}},
    }
    reader = openapi.OpenApi()
    assert reader.detect(Path("docks.json"), old)
    result = reader.read(Path("docks.json"), old)
    kinds = {f.kind: f.value for f in result.facts}
    assert kinds["hostname"] == {"hostname": "docks.northfield-logistics.com", "base_path": "/v2"}
    assert kinds["endpoint"] == {"method": "GET", "path": "/slots", "operation": "listSlots"}


def test_an_openapi_description_gives_the_system_its_hostname_and_endpoints() -> None:
    result = _read(openapi.OpenApi(), "payments-api.yaml")
    system = next(f for f in result.facts if f.kind == "system")
    assert system.subject == "payments-api" and system.value["kind"] == "internal-service"
    host = next(f for f in result.facts if f.kind == "hostname").value
    assert host == {"hostname": "eu.payments.northfield-logistics.com", "base_path": "/v2"}
    assert sum(f.kind == "endpoint" for f in result.facts) == 5
    gitea = _read(openapi.OpenApi(), "gitea-api.json")
    assert {f.subject for f in gitea.facts} == {"gitea"}  # the title names the product


def test_terraform_state_keeps_structure_and_drops_secrets_and_people() -> None:
    result = _read(terraform.Terraform(), "terraform.json")
    kept = {f.subject: f.value for f in result.facts}
    assert kept["database:orders-db"] == {
        "category": "database",
        "name": "orders-db",
        "type": "aws_db_instance",
        "engine": "postgres",
    }
    assert "queue:shipment-events" in kept and "bucket:northfield-shipping-labels" in kept
    assert kept["dns:git.northfield-logistics.com"]["hostname"] == "git.northfield-logistics.com"
    assert kept["gitea"]["product"] == "gitea"  # a resource of the product's own provider
    # The database password (sensitive), the access key's id and secret, and the sensitive
    # output; the user resource is skipped whole, as a person.
    assert result.skipped_secrets == 4 and result.skipped_people == 1


def test_a_file_of_no_known_kind_is_refused_with_the_kinds_it_could_be(tmp_path: Path) -> None:
    other = tmp_path / "notes.json"
    other.write_text('{"meeting": "Tuesday"}', encoding="utf-8")
    with pytest.raises(MirrorError, match="not a kind of file import reads") as info:
        imports.detect_source(other)
    assert "--as" in info.value.fix
    with pytest.raises(MirrorError, match="No importer called"):
        imports.detect_source(other, "spreadsheet")


# -- the draft ------------------------------------------------------------------------------


def test_no_secret_from_any_fixture_is_written_anywhere_in_the_project(project: Project) -> None:
    _all(project)
    imports.decide(project, "gitea.hostname", "git.northfield-logistics.com")
    imports.apply_import(project)
    written = [p for p in project.root.rglob("*") if p.is_file()]
    assert any(p.name == "draft.json" for p in written)
    for path in written:
        text = path.read_bytes().decode("utf-8", "replace")
        for secret in SECRETS:
            assert secret not in text, f"{secret} in {path.relative_to(project.root)}"


def test_no_persons_name_or_email_is_in_any_fact(project: Project) -> None:
    review = _all(project)
    draft = (project.state_dir / "import" / "draft.json").read_text(encoding="utf-8")
    facts = json.dumps(json.loads(draft)["facts"])
    for detail in PEOPLE:
        assert detail not in facts, detail
    assert review.skipped_people == 2  # the user resource, and an address in a tool's text
    # The draft holds what is needed and is readable only by its owner.
    if sys.platform != "win32":
        assert (project.state_dir / "import" / "draft.json").stat().st_mode & 0o077 == 0


def test_disagreeing_hostnames_are_a_conflict_that_apply_waits_for(project: Project) -> None:
    review = _all(project)
    (conflict,) = review.conflicts
    assert conflict.id == "gitea.hostname"
    choices = {c.value: c.sources for c in conflict.choices}
    assert set(choices) == {"git.northfield-logistics.com", "code.northfield-logistics.com"}
    # The DNS record in Terraform supports what the agent's configuration says.
    assert any("Terraform" in s for s in choices["git.northfield-logistics.com"])
    with pytest.raises(MirrorError, match="not settled"):
        imports.apply_import(project)
    with pytest.raises(MirrorError, match="not one of the values"):
        imports.decide(project, "gitea.hostname", "gitea.northfield-logistics.com")
    settled = imports.decide(project, "gitea.hostname", "git.northfield-logistics.com")
    assert settled.open_conflicts == 0
    assert next(f for f in settled.findings if f.id == "gitea").hostname == (
        "git.northfield-logistics.com"
    )


def test_apply_writes_a_world_that_builds_with_unavailable_systems_listed(
    project: Project,
) -> None:
    from mirrordimensions.mcp.world import toolset
    from mirrordimensions.network.sandbox import plan_from

    review = _all(project)
    tools = next(f for f in review.findings if f.id == "mcp:eng-tools")
    unavailable = {t.name: t.reason for t in tools.tools if not t.mapped}
    assert unavailable == {
        "search_wiki": "no system in this import serves it",
        "create_release": "no system in this import serves it",
    }
    imports.decide(project, "gitea.hostname", "git.northfield-logistics.com")
    imports.decide(project, "queue:shipment-events", "leave-out")
    # An internal service is built from its specification unless the admin says otherwise.
    imports.decide(project, "payments-api", "unavailable")
    changes = imports.apply_import(project)
    assert any(
        "not served (no system backs them): search_wiki, create_release" in c.what for c in changes
    )
    manifest, problems = load_model(project.manifest_path, Manifest)
    assert manifest is not None, problems
    apps = {a.id: a for a in manifest.apps}
    assert apps["code"].hostname == "git.northfield-logistics.com"  # updated in place
    assert apps["payments-api"].build == "unavailable"
    assert manifest.company.domain == "northfield-logistics.com"
    assert [i["name"] for i in manifest.infrastructure] == [
        "northfield-shipping-labels",
        "orders-db",
    ]
    server = apps["eng-tools"]
    assert server.serves is not None and server.serves.backed_by == ["chat", "code"]
    loaded = toolset.load(project.root, "eng-tools", server.serves.model_dump(), set(apps))
    assert len(loaded.names) == 10 and "search_wiki" not in loaded.names
    plan = plan_from(manifest)
    assert "payments-api" not in {a.id for a in plan.apps}  # recorded, left out of creation
    # Every entry the import wrote is traced to the facts it came from.
    traced = imports.provenance(project)
    assert {"apps.code", "apps.eng-tools", "apps.payments-api", "company"} <= set(traced)
    assert all(traced[k] for k in traced)


def test_applying_twice_changes_nothing_more(project: Project) -> None:
    _all(project)
    imports.decide(project, "gitea.hostname", "git.northfield-logistics.com")
    imports.apply_import(project)
    first = project.manifest_path.read_text(encoding="utf-8")
    imports.apply_import(project)
    assert project.manifest_path.read_text(encoding="utf-8") == first


def test_reading_a_file_again_replaces_what_it_said(project: Project) -> None:
    _all(project)
    first = len(imports.get_import(project).findings)
    imports.import_sources(project, [FIXTURES / "terraform.json"])
    assert len(imports.get_import(project).findings) == first
    imports.discard_import(project)
    with pytest.raises(MirrorError, match="Nothing has been imported"):
        imports.get_import(project)


def test_the_command_line_reads_settles_and_applies(project: Project) -> None:
    from typer.testing import CliRunner

    from mirrordimensions.cli.app import app

    def mirror(*args: str) -> Any:
        return CliRunner().invoke(app, ["--project", str(project.root), *args])

    read = mirror("world", "import", *[str(p) for p in sorted(FIXTURES.iterdir())])
    assert read.exit_code == 0, read.output
    assert "1 disagreement(s) to settle" in read.output and "none stored" in read.output
    refused = mirror("world", "import", "apply")
    assert refused.exit_code != 0
    shown = mirror("world", "import", "show", "--conflicts")
    assert "gitea.hostname" in shown.output and "git.northfield-logistics.com" in shown.output
    assert (
        mirror(
            "world", "import", "decide", "gitea.hostname", "git.northfield-logistics.com"
        ).exit_code
        == 0
    )
    applied = mirror("world", "import", "apply")
    assert applied.exit_code == 0, applied.output
    assert "Payments API added" in applied.output and "mirror world create" in applied.output


# -- a world that starts from the import, and the portal (M8 part 2) -------------------------


def _fixture_paths() -> list[str]:
    return [str(p) for p in sorted(FIXTURES.iterdir())]


def test_a_new_world_starts_from_the_import_and_waits_for_a_disagreement(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from mirrordimensions.cli.app import app

    folder = tmp_path / "northfield"
    given = [w for p in _fixture_paths() for w in ("--import", p)]
    stopped = CliRunner().invoke(app, ["world", "new", str(folder), *given, "--seed", "4242"])
    assert stopped.exit_code != 0
    assert isinstance(stopped.exception, MirrorError)
    assert (
        "--decide" in stopped.exception.fix
        and f"mirror world new {folder}" in stopped.exception.fix
    )
    # Settled, the same command finishes; the systems are the import's, not a template's.
    again = CliRunner().invoke(
        app,
        ["world", "new", str(folder), "--decide", "gitea.hostname=git.northfield-logistics.com"],
    )
    assert again.exit_code == 0, again.output
    manifest, problems = load_model(folder / "mirror.yaml", Manifest)
    assert manifest is not None, problems
    assert manifest.status == "defined" and manifest.company.domain == "northfield-logistics.com"
    assert [a.id for a in manifest.apps] == ["code", "chat", "payments-api", "eng-tools"]
    assert len(manifest.links) == 2  # code hosting and chat both came from the import
    assert (folder / "tools" / "eng-tools.json").is_file()


@pytest.fixture
def portal(tmp_path: Path) -> Iterator[tuple[TestClient, Path]]:
    from fastapi.testclient import TestClient

    from mirrordimensions.portal import server

    worlds = tmp_path / "worlds"
    worlds.mkdir()
    root = portal_fixture.make_project(worlds)
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html>", encoding="utf-8")
    app = server.create_app(load_project(root), portal_fixture.TOKEN, 7499, static)
    with TestClient(app, base_url="http://127.0.0.1:7499") as client:
        yield client, root


WRITE = {"Authorization": f"Bearer {portal_fixture.TOKEN}", "X-Mirror-Portal": "1"}


def test_the_portal_reads_settles_and_applies_the_same_draft_as_the_command_line(
    portal: tuple[TestClient, Path],
) -> None:
    from typer.testing import CliRunner

    from mirrordimensions.cli.app import app

    client, root = portal
    api = "/api/v1/world/import"
    assert client.get(api, headers=WRITE).json() is None  # nothing yet, and not a world "part"
    kinds = {k["name"] for k in client.get(f"{api}/kinds", headers=WRITE).json()}
    assert {"mcp-config", "mcp-tools", "openapi", "terraform"} <= kinds
    read = client.post(api, json={"paths": _fixture_paths()}, headers=WRITE)
    assert read.status_code == 200, read.text
    assert read.json()["open_conflicts"] == 1 and read.json()["words"]["leave-out"] == "Leave out"
    refused = client.post(f"{api}/apply", json={}, headers=WRITE)
    assert refused.status_code == 400 and "not settled" in refused.json()["what"]
    # Settled from the command line, seen by the portal: one draft.
    settled = CliRunner().invoke(
        app,
        [
            "--project",
            str(root),
            "world",
            "import",
            "decide",
            "gitea.hostname",
            "git.northfield-logistics.com",
        ],
    )
    assert settled.exit_code == 0, settled.output
    assert client.get(api, headers=WRITE).json()["open_conflicts"] == 0
    left = client.patch(
        f"{api}/findings/queue:shipment-events", json={"decision": "leave-out"}, headers=WRITE
    )
    assert left.status_code == 200, left.text
    applied = client.post(f"{api}/apply", json={}, headers=WRITE)
    assert applied.status_code == 200, applied.text
    assert applied.json()["wizard"] is False and applied.json()["changes"]
    infra = [i["name"] for i in Manifest.model_validate(_yaml(root / "mirror.yaml")).infrastructure]
    assert "shipment-events" not in infra
    assert client.delete(api, headers=WRITE).status_code == 204
    assert client.get(api, headers=WRITE).json() is None


def test_the_wizard_starts_a_world_from_the_import_as_the_command_line_does(
    portal: tuple[TestClient, Path], tmp_path: Path
) -> None:
    import shlex

    from typer.testing import CliRunner

    from mirrordimensions.cli.app import app
    from mirrordimensions.service import worlds as worlds_svc

    client, root = portal
    client.post("/api/v1/worlds/draft", json={"folder": "northfield"}, headers=WRITE)
    early = client.patch(
        "/api/v1/worlds/draft",
        json={"folder": "northfield", "fields": {"imported": True}},
        headers=WRITE,
    )
    assert early.status_code == 400  # nothing imported yet
    api = "/api/v1/world/import"
    read = client.post(api, json={"folder": "northfield", "paths": _fixture_paths()}, headers=WRITE)
    assert read.status_code == 200, read.text
    assert client.get(f"{api}?folder=northfield", headers=WRITE).json()["found"] == 8
    client.patch(
        f"{api}/findings/gitea.hostname",
        json={"folder": "northfield", "decision": "git.northfield-logistics.com"},
        headers=WRITE,
    )
    applied = client.post(f"{api}/apply", json={"folder": "northfield"}, headers=WRITE).json()
    assert applied["wizard"] is True
    view = client.post("/api/v1/worlds/draft", json={"folder": "northfield"}, headers=WRITE).json()
    assert view["step"] == 2 and view["draft"]["imported"] is True
    assert view["company"]["domain"] == "northfield-logistics.com"  # proposed by the import
    assert [s["id"] for s in view["systems"]] == ["code", "chat", "payments-api", "eng-tools"]
    # Later answers keep the import: the systems stay while the rest changes.
    later = client.patch(
        "/api/v1/worlds/draft",
        json={
            "folder": "northfield",
            "fields": {"people": 40, "tidiness": "messy", "links": {"announce": False}, "step": 5},
        },
        headers=WRITE,
    ).json()
    assert [s["id"] for s in later["systems"]] == ["code", "chat", "payments-api", "eng-tools"]
    assert "incidents" in later["yaml"] and "announce" not in later["yaml"]
    made = worlds_svc.finish(load_project(root), "northfield")
    by_portal = (made / "mirror.yaml").read_text(encoding="utf-8")
    assert "status:" not in by_portal
    # The command the wizard shows writes the same file.
    elsewhere = tmp_path / "cli"
    elsewhere.mkdir()
    words = shlex.split(later["command"])[1:]
    assert "--import" in words and "--decide" in words
    out = CliRunner().invoke(app, [*words[:2], str(elsewhere / "northfield"), *words[3:]])
    assert out.exit_code == 0, out.output
    assert (elsewhere / "northfield" / "mirror.yaml").read_text(encoding="utf-8") == by_portal


def test_changing_the_company_in_the_wizard_keeps_it(portal: tuple[TestClient, Path]) -> None:
    client, _ = portal
    client.post("/api/v1/worlds/draft", json={"folder": "northfield"}, headers=WRITE)
    api = "/api/v1/world/import"
    client.post(api, json={"folder": "northfield", "paths": _fixture_paths()}, headers=WRITE)
    client.patch(
        f"{api}/findings/gitea.hostname",
        json={"folder": "northfield", "decision": "git.northfield-logistics.com"},
        headers=WRITE,
    )
    client.post(f"{api}/apply", json={"folder": "northfield"}, headers=WRITE)
    view = client.patch(
        "/api/v1/worlds/draft",
        json={"folder": "northfield", "fields": {"company_name": "Halvorsen Freight", "step": 3}},
        headers=WRITE,
    ).json()
    assert view["company"]["domain"] == "halvorsen-freight.com"
    assert "domain: halvorsen-freight.com" in view["yaml"]  # not put back by the import
    # The systems keep their hostnames.
    assert "hostname: git.northfield-logistics.com" in [
        ln.strip() for ln in view["yaml"].splitlines()
    ]


def test_an_internal_service_s_specification_becomes_a_described_system(project: Project) -> None:
    from mirrordimensions.network.sandbox import plan_from, profile_for

    review = _all(project)
    found = next(f for f in review.findings if f.id == "payments-api")
    # Offered first, and proposed: its own file was given so that it could be built.
    assert found.options[0] == "describe" and found.decision == "describe" and found.proposed
    assert "built from its specification, simulated" in found.understood
    # A product with a twin is not offered it: real software runs for that.
    code = next(f for f in review.findings if f.twin == "gitea")
    assert "describe" not in code.options
    imports.decide(project, "gitea.hostname", "git.northfield-logistics.com")
    imports.decide(project, "queue:shipment-events", "leave-out")
    changes = imports.apply_import(project)
    assert any("built from its specification (simulated)" in c.what for c in changes)
    manifest, problems = load_model(project.manifest_path, Manifest)
    assert manifest is not None, problems
    made = next(a for a in manifest.apps if a.id == "payments-api")
    assert made.kind == "described-service" and made.build is None and made.visibility == "granted"
    assert made.described is not None and made.described.spec == "specs/payments-api.yaml"
    kept = (project.root / "specs" / "payments-api.yaml").read_text(encoding="utf-8")
    # Its shapes are kept; the person the file named, like every person, is not.
    assert "listCharges" in kept and "/charges/{id}" in kept
    assert "Priya" not in kept and "priya.raman" not in kept and "contact:" not in kept
    plan = plan_from(manifest, project.root)
    planned = next(a for a in plan.apps if a.id == "payments-api")  # created, not left out
    assert planned.described is not None and profile_for(planned).surfaces
    # Applying again changes nothing more.
    imports.apply_import(project)
    again, _ = load_model(project.manifest_path, Manifest)
    assert again is not None and [a.id for a in again.apps].count("payments-api") == 1


# -- reading several files, and text pasted into the portal ---------------------------------


def test_one_unreadable_file_does_not_stop_the_others(project: Project, tmp_path: Path) -> None:
    notes = tmp_path / "notes.json"
    notes.write_text('{"shopping": ["bread"]}', encoding="utf-8")
    broken = tmp_path / "broken.yaml"
    broken.write_text("openapi: [3.1\npaths: {", encoding="utf-8")
    missing = tmp_path / "gone.json"
    good = FIXTURES / "payments-api.yaml"
    # As the command line reads them: the first that cannot be read stops everything.
    with pytest.raises(MirrorError):
        imports.import_sources(project, [good, missing])
    assert imports.peek_import(project) is None
    # As the portal reads them: each on its own.
    found = imports.import_sources(project, [notes, good, missing, broken], each=True)
    assert [s.file for s in found.sources] == ["payments-api.yaml"]
    said = {Path(p.file).name: p for p in found.problems}
    assert set(said) == {"notes.json", "gone.json", "broken.yaml"}
    assert "not a kind of file import reads" in said["notes.json"].what
    assert "does not exist" in said["gone.json"].what
    assert all(p.fix for p in found.problems)
    # What was read is kept; a later reading of the draft has no problems of its own.
    again = imports.get_import(project)
    assert [s.file for s in again.sources] == ["payments-api.yaml"]
    assert again.problems == []


def test_nothing_readable_leaves_no_draft(project: Project, tmp_path: Path) -> None:
    found = imports.import_sources(project, [tmp_path / "gone.json"], each=True)
    assert found.sources == []
    assert len(found.problems) == 1
    assert imports.peek_import(project) is None


def test_pasted_text_is_kept_as_a_file_without_its_credentials(project: Project) -> None:
    text = (FIXTURES / "mcp.json").read_text(encoding="utf-8")
    assert any(secret in text for secret in SECRETS)
    path, left_out = imports.keep_pasted(project, "team-tools", text)
    assert path == project.root / "imports" / "team-tools.json"
    kept = path.read_text(encoding="utf-8")
    assert left_out > 0
    assert not any(secret in kept for secret in SECRETS)
    assert json.loads(kept)["mcpServers"].keys() == json.loads(text)["mcpServers"].keys()
    # It is read like any other file.
    found = imports.import_sources(project, [path], each=True)
    assert found.problems == []
    assert found.found > 0


@pytest.mark.parametrize(
    ("name", "text", "says"),
    [
        ("../outside", "{}", "cannot name a file"),
        ("Has Space", "{}", "cannot name a file"),
        ("tools", "   ", "Nothing was pasted"),
        ("tools", "{not: [closed", "neither JSON nor YAML"),
        ("tools", "- one\n- two", "not a description"),
    ],
)
def test_a_paste_that_cannot_be_kept_says_why(
    project: Project, name: str, text: str, says: str
) -> None:
    with pytest.raises(MirrorError, match=says):
        imports.keep_pasted(project, name, text)
    assert not (project.root / "imports").exists()


# -- a description published at a web address ------------------------------------------------


@pytest.fixture
def served(tmp_path: Path) -> Iterator[str]:
    """The import fixtures and a web page, served from this computer only."""
    import http.server
    import threading

    folder = tmp_path / "served"
    folder.mkdir()
    for name in ("payments-api.yaml", "mcp.json"):
        (folder / name).write_bytes((FIXTURES / name).read_bytes())
    (folder / "docs.html").write_text("<!doctype html><title>API</title>", encoding="utf-8")

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, directory=str(folder), **kwargs)

        def do_GET(self) -> None:
            if self.path == "/moved.json":
                self.send_response(302)
                self.send_header("Location", "/mcp.json")
                self.end_headers()
                return
            super().do_GET()

        def log_message(self, format: str, *args: Any) -> None:
            del format, args

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def test_a_description_at_an_address_is_fetched_kept_and_read(
    project: Project, served: str
) -> None:
    found = imports.import_sources(project, [f"{served}/payments-api.yaml"], each=True)
    assert found.problems == []
    kept = project.root / "imports" / "127.0.0.1-payments-api.json"
    assert kept.is_file()
    assert [s.path for s in found.sources] == [str(kept.resolve())]
    assert found.found > 0
    # What is fetched is kept as pasted text is: with its credentials left out.
    imports.import_sources(project, [f"{served}/mcp.json"], each=True)
    text = (project.root / "imports" / "127.0.0.1-mcp.json").read_text(encoding="utf-8")
    assert not any(secret in text for secret in SECRETS)


def test_an_address_that_cannot_be_used_says_why(project: Project, served: str) -> None:
    cases = {
        f"{served}/docs.html": "is a web page, not a description",
        f"{served}/nothing-here.json": "The server answered 404",
        "http://specs.northfield-logistics.com/api.json": "Only https addresses are fetched",
        "https://ada:secret@specs.northfield-logistics.com/api.json": "holds a sign-in",
        # Only the address given is asked: it is not followed elsewhere.
        f"{served}/moved.json": "only the address given is asked",
        # Addresses a computer keeps for itself are not where a description is published.
        "https://127.0.0.1/openapi.json": "an address a computer keeps for itself",
        "https://169.254.169.254/latest/meta-data": "an address a computer keeps for itself",
        "https://[::1]/openapi.json": "an address a computer keeps for itself",
    }
    found = imports.import_sources(project, list(cases), each=True)
    assert found.sources == []
    said = {p.file: f"{p.what} {p.why}" for p in found.problems}
    assert set(said) == set(cases)
    for address, words in cases.items():
        assert words in said[address], (address, said[address])
        assert next(p.fix for p in found.problems if p.file == address)
    assert not (project.root / "imports").exists()
    assert imports.peek_import(project) is None
    with pytest.raises(MirrorError, match="could not be fetched"):
        imports.import_sources(project, [f"{served}/nothing-here.json"])


def test_what_an_address_serves_is_named_after_it() -> None:
    name = imports._address_name  # pyright: ignore[reportPrivateUsage]
    assert name("https://api.northfield-logistics.com/v2/openapi.json") == (
        "api.northfield-logistics.com-openapi"
    )
    assert name("https://specs.northfield-logistics.com/") == "specs.northfield-logistics.com"
    assert imports.is_address(" HTTPS://x.test/a.json")
    assert not imports.is_address("/Users/ada/https/api.json")


def test_a_system_no_file_names_can_be_given_a_hostname(project: Project, tmp_path: Path) -> None:
    """A description whose server address is a placeholder names no host: the review
    suggests one under the company's domain, and the admin's own is taken."""
    spec = _yaml(FIXTURES / "payments-api.yaml")
    spec["servers"] = [{"url": "https://{your-domain}/payments"}]
    spec["info"]["title"] = "The Ledger Cloud REST API"
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    found = imports.import_sources(project, [path])
    (finding,) = [f for f in found.findings if f.kind == "internal-service"]
    domain = load_model(project.manifest_path, Manifest)[0].company.domain  # pyright: ignore[reportOptionalMemberAccess]
    assert finding.hostname is None
    assert finding.suggested_hostname == f"ledger.{domain}"
    with pytest.raises(MirrorError, match=r"Give it one: .*\.hostname <hostname>"):
        imports.ready(project)
    subject = f"{finding.id}.hostname"
    with pytest.raises(MirrorError, match="is not a hostname"):
        imports.decide(project, subject, "not a host")
    after = imports.decide(project, subject, f"Ledger.{domain}.")
    (given,) = [f for f in after.findings if f.id == finding.id]
    assert given.hostname == f"ledger.{domain}"
    assert given.suggested_hostname is None
    assert "the one you gave" in given.understood
    imports.ready(project)  # nothing is left to settle


def test_a_stand_in_address_is_not_taken_as_the_systems_hostname(
    project: Project, tmp_path: Path
) -> None:
    """A description published for many customers gives a stand-in for the reader's own
    address. It names another organization's domain, and is not the world's hostname."""
    from mirrordimensions.importers.openapi import placeholder

    for host in (
        "your-domain.atlassian.net",
        "yourcompany.zendesk.com",
        "api.example.com",
        "my_instance.service-now.com",
        "tenant.example",
        "localhost",
    ):
        assert placeholder(host), host
    for host in ("git.northfield-logistics.com", "api.stripe.com", "myriad.health", "yours.io"):
        assert not placeholder(host), host
    spec = _yaml(FIXTURES / "payments-api.yaml")
    spec["servers"] = [{"url": "https://your-domain.atlassian.net/rest"}]
    spec["info"]["title"] = "The Ledger Cloud REST API"
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    found = imports.import_sources(project, [path])
    (finding,) = [f for f in found.findings if f.kind == "internal-service"]
    assert finding.hostname is None
    assert finding.suggested_hostname is not None
    assert "atlassian" not in finding.suggested_hostname


def test_an_import_under_way_goes_to_a_new_world_with_what_was_decided(
    portal: tuple[TestClient, Path],
) -> None:
    client, root = portal
    api = "/api/v1/world/import"
    # Read into the world served, with one pasted file and one decision made.
    assert client.post(api, json={"paths": _fixture_paths()}, headers=WRITE).status_code == 200
    pasted = client.post(
        f"{api}/paste",
        json={"name": "desk-api", "text": (FIXTURES / "payments-api.yaml").read_text("utf-8")},
        headers=WRITE,
    )
    assert pasted.status_code == 200, pasted.text
    here = client.get(api, headers=WRITE).json()
    client.patch(
        f"{api}/findings/gitea.hostname",
        json={"decision": "git.northfield-logistics.com"},
        headers=WRITE,
    )
    moved = client.post(f"{api}/move", json={"to": "northfield", "new": True}, headers=WRITE)
    assert moved.status_code == 200, moved.text
    there = Path(moved.json()["folder"])
    assert there.name == "northfield" and moved.json()["wizard"] is True
    # Nothing is left under way in the first world; the new one holds all of it.
    assert client.get(api, headers=WRITE).json() is None
    review = client.get(f"{api}?folder=northfield", headers=WRITE).json()
    assert len(review["sources"]) == len(here["sources"])
    assert (there / "imports" / "desk-api.json").is_file()  # the pasted file went with it
    assert not any(str(root) in s["path"] for s in review["sources"])
    from mirrordimensions.service import imports as imports_svc

    kept = imports_svc.load_draft(load_project(there))
    assert kept is not None
    assert {**kept.decisions, **kept.settled}.get("gitea.hostname") == (
        "git.northfield-logistics.com"
    )
    # And back, to the world served: an existing world is a target too.
    back = client.post(f"{api}/move", json={"folder": "northfield", "to": None}, headers=WRITE)
    assert back.status_code == 200 and back.json() == {"folder": "", "wizard": False}
    assert len(client.get(api, headers=WRITE).json()["sources"]) == len(here["sources"])
    # With nothing read, there is nothing to take anywhere.
    client.delete(api, headers=WRITE)
    assert client.post(f"{api}/move", json={"to": "northfield"}, headers=WRITE).status_code == 400
    client.post(api, json={"paths": _fixture_paths()}, headers=WRITE)
    missing = client.post(f"{api}/move", json={"to": "nowhere"}, headers=WRITE)
    assert missing.status_code == 404  # there is no such world


def test_a_system_with_no_twin_is_given_a_description(portal: tuple[TestClient, Path]) -> None:
    from mirrordimensions.service import worlddef

    client, root = portal
    worlddef.add_systems(load_project(root), ["jira"])
    api = "/api/v1/environment/graph"

    def node() -> dict[str, Any]:
        graph = client.get(api, headers=WRITE).json()
        return next(n for n in graph["nodes"] if n.get("product") == "jira" or n["id"] == made)

    made = ""
    before = node()
    assert before["built_as"] == "unavailable" and before["group"] == "unbuilt"
    made = before["id"]
    system = made.removeprefix("system:")
    url = f"/api/v1/systems/{system}/description"
    assert client.post(url, json={}, headers=WRITE).status_code == 400
    spec = str(FIXTURES / "payments-api.yaml")
    done = client.post(url, json={"source": spec}, headers=WRITE)
    assert done.status_code == 200, done.text
    told = done.json()
    # It keeps its id and hostname, and is simulated from the file kept in the world.
    assert told["hostname"] == before["hostname"] and told["operations"] > 0
    assert (root / told["spec"]).is_file()
    after = node()
    assert after["built_as"] != "unavailable" and after["hostname"] == before["hostname"]
    assert after["group"] == "described"
    text = (root / "mirror.yaml").read_text(encoding="utf-8")
    assert f"spec: {told['spec']}" in text and "product: jira" not in text
    # A system that runs is not given one.
    assert client.post(url, json={"source": spec}, headers=WRITE).status_code == 400
    # Its text, pasted, is kept in the world and used the same way.
    worlddef.add_systems(load_project(root), ["okta"])
    graph = client.get(api, headers=WRITE).json()
    okta = next(n for n in graph["nodes"] if n.get("product") == "okta")
    pasted = client.post(
        f"/api/v1/systems/{okta['id'].removeprefix('system:')}/description",
        json={"text": (FIXTURES / "payments-api.yaml").read_text("utf-8")},
        headers=WRITE,
    )
    assert pasted.status_code == 200, pasted.text
    assert pasted.json()["hostname"] == okta["hostname"]
    assert any((root / "imports").iterdir())


def test_systems_are_added_to_a_file_the_portal_has_saved(portal: tuple[TestClient, Path]) -> None:
    """The portal writes the list of systems at the margin; the command line wrote it
    indented. Adding a system reads either, and writes as the file is written."""
    from mirrordimensions.config.loader import load_model
    from mirrordimensions.config.manifest import Manifest
    from mirrordimensions.service import worlddef
    from mirrordimensions.service.systems import edit_manifest

    _, root = portal
    project = load_project(root)
    for round_, name in enumerate(["jira", "okta", "zendesk"]):
        worlddef.add_systems(project, [name])
        manifest, problems = load_model(project.manifest_path, Manifest)
        assert manifest is not None, problems
        assert name in {a.product for a in manifest.apps}
        if round_ == 0:  # a save by the portal rewrites the file in its own layout
            edit_manifest(project, lambda data: None)
    text = project.manifest_path.read_text(encoding="utf-8")
    assert text.count("build: unavailable") >= 3


def test_an_address_is_asked_at_the_address_that_was_checked(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The name is looked up once. A second lookup could be answered differently, with an
    address that would have been refused, so the request goes to the one that was checked."""
    import socket
    import urllib.request

    answers = [["203.0.113.9"], ["127.0.0.1"], ["127.0.0.1"]]
    asked: list[str] = []
    reached: list[tuple[str, int]] = []

    def lookup(host: str, port: int, *args: Any, **kwargs: Any) -> list[Any]:
        asked.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in answers.pop(0)]

    def connect(address: tuple[str, int], *args: Any, **kwargs: Any) -> socket.socket:
        reached.append(address)
        raise OSError("refused, for the test")

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setattr(urllib.request, "getproxies", dict)
    with pytest.raises(MirrorError, match="could not be fetched"):
        imports.fetch_description(project, "https://specs.northfield-logistics.com/api.json")
    assert reached == [("203.0.113.9", 443)]
    assert asked == ["specs.northfield-logistics.com"]


# -- CloudFormation, and AWS CDK's output ----------------------------------------------------

CLOUDFORMATION = f"""\
AWSTemplateFormatVersion: "2010-09-09"
Description: Northfield Logistics shipping platform
Parameters:
  Stage:
    Type: String
    Default: prod
  DatabasePassword:
    Type: String
    NoEcho: true
Resources:
  OrdersDatabase:
    Type: AWS::RDS::DBInstance
    Properties:
      DBInstanceIdentifier: orders-db
      Engine: postgres
      MasterUsername: orders_admin
      MasterUserPassword: !Ref DatabasePassword
      Tags:
        - Key: owner_email
          Value: priya.raman@northfield-logistics.com
  ReportingDatabase:
    Type: AWS::RDS::DBCluster
    Properties:
      Engine: aurora-postgresql
      MasterUserPassword: "{{{{resolve:secretsmanager:prod/reporting:SecretString:password}}}}"
  ShipmentEvents:
    Type: AWS::SQS::Queue
    Properties:
      QueueName: !Sub "shipment-events-${{Stage}}"
  LabelsBucket:
    Type: AWS::S3::Bucket
    Properties:
      BucketName: northfield-shipping-labels
  CodeHostRecord:
    Type: AWS::Route53::RecordSet
    Properties:
      HostedZoneName: northfield-logistics.com.
      Name: git.northfield-logistics.com.
      Type: CNAME
      ResourceRecords: [!GetAtt LoadBalancer.DNSName]
  ZoneRecords:
    Type: AWS::Route53::RecordSetGroup
    Properties:
      RecordSets:
        - Name: chat.northfield-logistics.com.
          Type: A
        - Name: !Join ["", [!Ref Stage, ".northfield-logistics.com."]]
          Type: A
  DeployUser:
    Type: AWS::IAM::User
    Properties:
      UserName: deploy-bot
      LoginProfile:
        Password: {SECRETS[5]}
  DeployKey:
    Type: AWS::IAM::AccessKey
    Properties:
      UserName: !Ref DeployUser
  ApiToken:
    Type: AWS::SecretsManager::Secret
    Properties:
      SecretString: {SECRETS[0]}
  Worker:
    Type: AWS::Lambda::Function
    Properties:
      Handler: index.handler
      Environment:
        Variables:
          CHAT_TOKEN: {SECRETS[1]}
          AWS_KEY: {SECRETS[4]}
  LoadBalancer:
    Type: AWS::ElasticLoadBalancingV2::LoadBalancer
  Repositories:
    Type: Gitea::Repositories::Repository
    Properties:
      Name: billing-service
Outputs:
  QueueUrl:
    Value: !Ref ShipmentEvents
"""

CDK_TEMPLATE = {
    "Resources": {
        "OrdersTable4F2A9C1B": {
            "Type": "AWS::DynamoDB::Table",
            "Properties": {"KeySchema": [{"AttributeName": "id", "KeyType": "HASH"}]},
            "Metadata": {"aws:cdk:path": "ShippingStack/OrdersTable/Resource"},
        },
        "DeadLetterQueue9B1C7D3E": {
            "Type": "AWS::SQS::Queue",
            "Metadata": {"aws:cdk:path": "ShippingStack/DeadLetterQueue/Resource"},
        },
        "SessionCache8A77B0C2": {
            "Type": "AWS::ElastiCache::ReplicationGroup",
            "Properties": {"Engine": "redis", "AuthToken": SECRETS[3]},
        },
        "CDKMetadata": {"Type": "AWS::CDK::Metadata", "Properties": {"Analytics": "v2:deflate64"}},
    },
}


def _cloudformation(tmp_path: Path, name: str, text: str) -> Any:
    from mirrordimensions.importers import cloudformation

    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return _read_at(cloudformation.CloudFormation(), path)


def _read_at(importer: Any, path: Path) -> Any:
    data = load_document(path)
    assert importer.detect(path, data), f"{path.name} was not recognized"
    return importer.read(path, data)


def test_a_cloudformation_template_keeps_structure_and_drops_secrets_and_people(
    tmp_path: Path,
) -> None:
    result = _cloudformation(tmp_path, "shipping.yaml", CLOUDFORMATION)
    kept = {f.subject: f for f in result.facts}
    assert kept["database:orders-db"].value == {
        "category": "database",
        "name": "orders-db",
        "type": "AWS::RDS::DBInstance",
        "engine": "postgres",
    }
    assert kept["database:orders-db"].confidence == "stated"
    assert "bucket:northfield-shipping-labels" in kept
    # A name the template builds from a parameter is not known: the logical id names it.
    assert kept["queue:shipment-events"].confidence == "derived"
    assert kept["database:reporting-database"].value["engine"] == "aurora-postgresql"
    # Records with a full literal name are kept, from a record set and from a group.
    assert kept["dns:git.northfield-logistics.com"].value["hostname"] == (
        "git.northfield-logistics.com"
    )
    assert "dns:chat.northfield-logistics.com" in kept
    assert result.skipped["dns records without a full name"] == 1
    assert kept["gitea"].value["product"] == "gitea"  # a resource type of the product's vendor
    assert result.skipped["other resources"] == 2  # the function and the load balancer
    # The NoEcho parameter, the access key, the stored secret, the reference that resolves
    # to a secret, and the two secrets in the function's variables. The database's password
    # is a reference to the parameter, so there is no value to count; the user is a person.
    assert result.skipped_secrets == 6 and result.skipped_people == 1
    text = result.model_dump_json()
    for planted in (*SECRETS, *PEOPLE, "resolve:secretsmanager"):
        assert planted not in text
    assert str(tmp_path) not in text  # only the file's name is kept, not where it lives


def test_an_aws_cdk_template_names_resources_from_their_constructs(tmp_path: Path) -> None:
    result = _cloudformation(tmp_path, "ShippingStack.template.json", json.dumps(CDK_TEMPLATE))
    kept = {f.subject: f for f in result.facts}
    # From the construct path, and where there is none, the logical id without CDK's hash.
    assert set(kept) == {"database:orders-table", "queue:dead-letter-queue", "cache:session-cache"}
    assert kept["cache:session-cache"].value["engine"] == "redis"
    assert all(f.confidence == "derived" for f in result.facts)
    assert result.skipped_secrets == 1 and SECRETS[3] not in result.model_dump_json()
    assert "CDKMetadata" not in result.model_dump_json() and not result.skipped


def test_only_a_template_is_taken_for_a_cloudformation_template(tmp_path: Path) -> None:
    from mirrordimensions.importers import cloudformation

    importer = cloudformation.CloudFormation()
    for other in sorted(FIXTURES.iterdir()):  # no other kind of file is mistaken for one
        assert not importer.detect(other, load_document(other)), other.name
    for not_one in ({"Resources": {}}, {"Resources": {"A": {"Kind": "x"}}}, {"Resources": [1]}, []):
        assert not importer.detect(tmp_path / "x.json", not_one)
    # And a template is taken for nothing else: detection picks this importer for it.
    path = tmp_path / "stack.yaml"
    path.write_text(CLOUDFORMATION, encoding="utf-8")
    assert imports.detect_source(path).name == "cloudformation"


def test_yaml_tags_are_read_as_their_long_forms_and_run_nothing(tmp_path: Path) -> None:
    path = tmp_path / "tags.yaml"
    path.write_text(
        "a: !Ref Name\nb: !GetAtt [Thing, Arn]\nc: !Sub\n  - x\n  - {k: v}\nd: !If [C, 1, 2]\n"
        "e: !python/object/apply:os.system ['true']\n",
        encoding="utf-8",
    )
    assert load_document(path) == {
        "a": {"Ref": "Name"},
        "b": {"Fn::GetAtt": ["Thing", "Arn"]},
        "c": {"Fn::Sub": ["x", {"k": "v"}]},
        "d": {"Fn::If": ["C", 1, 2]},
        "e": {"Fn::python/object/apply:os.system": ["true"]},  # data, never called
    }


def test_a_template_s_resources_are_recorded_in_the_world_not_built(
    project: Project, tmp_path: Path
) -> None:
    path = tmp_path / "shipping.yaml"
    path.write_text(CLOUDFORMATION, encoding="utf-8")
    review = imports.import_sources(project, [path])
    found = {f.id: f for f in review.findings}
    assert "recorded under infrastructure, not built" in found["database:orders-db"].understood
    # The template names a product and no address for it, so it is left out; the rest applies.
    imports.decide(project, "gitea", "leave-out")
    imports.apply_import(project)
    written = project.manifest_path.read_text(encoding="utf-8")
    assert "orders-db" in written and "northfield-shipping-labels" in written
    for planted in (*SECRETS, *PEOPLE):
        assert planted not in written
