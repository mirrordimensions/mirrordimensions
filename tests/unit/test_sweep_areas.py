# SPDX-License-Identifier: Apache-2.0
"""Fixes from a sweep of the service layer, importers, agents and config readers: each one
a case that used to go wrong with an input a real file or a real person can give."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mirrordimensions.agents import browser
from mirrordimensions.config.loader import read_yaml
from mirrordimensions.config.plain import MAX_NODES, TooLarge, as_json
from mirrordimensions.errors import MirrorError
from mirrordimensions.importers import ImportResult, terraform
from mirrordimensions.importers._common import fact, host_of, load_document
from mirrordimensions.project import Project
from mirrordimensions.service import agents as agents_svc
from mirrordimensions.service import authoring, imports, load_project, onboard

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import portal_fixture


@pytest.fixture
def project(tmp_path: Path) -> Project:
    return load_project(portal_fixture.make_project(tmp_path))


# -- readers ---------------------------------------------------------------------------------


def test_a_file_that_is_not_utf8_or_holds_control_characters_is_a_problem_not_a_traceback(
    tmp_path: Path,
) -> None:
    latin = tmp_path / "a.yaml"
    latin.write_bytes(b"name: caf\xe9\n")
    data, problems = read_yaml(latin)
    assert data is None
    assert "UTF-8" in problems[0].message
    control = tmp_path / "b.yaml"
    control.write_bytes(b"name: a\x07b\n")
    data, problems = read_yaml(control)
    assert data is None
    assert "not valid YAML" in problems[0].message


def test_a_document_that_expands_past_any_real_one_is_refused() -> None:
    lines = ['a0: &a0 ["x","x","x","x","x","x","x","x","x"]']
    for i in range(1, 12):
        lines.append(f"a{i}: &a{i} [" + ",".join([f"*a{i - 1}"] * 9) + "]")
    from ruamel.yaml import YAML

    loaded = YAML(typ="safe").load("\n".join(lines))
    with pytest.raises(TooLarge):
        as_json(loaded)
    assert as_json({"a": [1, 2, {"b": 3}]}) == {"a": [1, 2, {"b": 3}]}
    assert MAX_NODES > 100_000


def test_an_alias_bomb_in_a_file_is_a_clear_error(tmp_path: Path) -> None:
    lines = ['a0: &a0 ["x","x","x","x","x","x","x","x","x"]']
    for i in range(1, 12):
        lines.append(f"a{i}: &a{i} [" + ",".join([f"*a{i - 1}"] * 9) + "]")
    bomb = tmp_path / "bomb.yaml"
    bomb.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(MirrorError) as caught:
        load_document(bomb)
    assert "expands" in caught.value.what


def test_a_terraform_state_file_is_refused_with_the_command_that_makes_the_right_one(
    tmp_path: Path,
) -> None:
    state = {"version": 4, "terraform_version": "1.7.0", "resources": []}
    reader = terraform.Terraform()
    path = tmp_path / "terraform.tfstate"
    assert reader.detect(path, state)
    with pytest.raises(MirrorError) as caught:
        reader.read(path, state)
    assert "terraform show -json" in caught.value.fix


def test_a_routes_and_a_names_are_not_taken_for_credentials() -> None:
    result = ImportResult(importer="openapi", file="x.json")
    path = "/api/v1/organizations/customer-accounts/payment-methods"
    result.facts.append(
        fact(
            "openapi",
            "x.json",
            "p",
            "endpoint",
            "s",
            {"path": path, "operation": "listCustomerSubscriptionInvoicesV2"},
        )
    )
    result.facts.append(
        fact("openapi", "x.json", "k", "endpoint", "s", {"summary": "AKIAZ7QX3NORTHFIELD1"})
    )
    kept = imports._guard(result)  # pyright: ignore[reportPrivateUsage]
    assert kept.facts[0].value["path"] == path
    assert kept.facts[0].value["operation"] == "listCustomerSubscriptionInvoicesV2"
    assert kept.facts[1].value["summary"] == ""  # a real key form is still left out
    assert kept.skipped_secrets == 1


# -- import ----------------------------------------------------------------------------------


def _spec(title: str, host: str) -> str:
    return json.dumps(
        {
            "openapi": "3.0.3",
            "info": {"title": title},
            "servers": [{"url": f"https://{host}/v1"}],
            "paths": {"/things": {"get": {"operationId": "list"}}},
        }
    )


def test_two_files_of_one_name_are_two_sources(project: Project, tmp_path: Path) -> None:
    for folder, title, host in (
        ("a", "Billing Core", "billing.acme.io"),
        ("b", "Ledger Core", "ledger.acme.io"),
    ):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "openapi.json").write_text(_spec(title, host), encoding="utf-8")
    review = imports.import_sources(
        project, [tmp_path / "a" / "openapi.json", tmp_path / "b" / "openapi.json"]
    )
    assert len(review.sources) == 2
    labels = {s for f in review.findings for s in f.sources if "openapi.json" in s}
    assert {"API specification (a/openapi.json)", "API specification (b/openapi.json)"} <= labels
    # Reading one again replaces its own facts and leaves the other's.
    imports.import_sources(project, [tmp_path / "a" / "openapi.json"])
    assert len(imports.load_draft(project).sources) == 2  # pyright: ignore[reportOptionalMemberAccess]


def test_an_address_is_no_hostname_and_a_digit_does_not_start_an_id() -> None:
    assert host_of("https://10.1.2.3/api") is None
    assert host_of("https://api.acme.io/api") == ("api.acme.io", "/api")
    assert imports._unique_id([], "1password") == "system-1password"  # pyright: ignore[reportPrivateUsage]
    assert imports._unique_id([], "360 Insights API").startswith("system-")  # pyright: ignore[reportPrivateUsage]
    assert imports._unique_id([{"id": "ledger"}], "Ledger") == "ledger-2"  # pyright: ignore[reportPrivateUsage]


def test_a_public_suffix_is_not_proposed_as_the_company_domain(project: Project) -> None:
    assert imports._registrable("git.acme.co.uk") == "acme.co.uk"  # pyright: ignore[reportPrivateUsage]
    assert imports._registrable("git.acme.com") == "acme.com"  # pyright: ignore[reportPrivateUsage]

    def found(*hosts: str) -> Any:
        findings = [
            imports.Finding(
                id=f"s{i}",
                label="x",
                kind="system",
                kind_label="x",
                hostname=h,
                sources=[],
                understood="",
                options=[],
                decision="granted",
                proposed=True,
                facts=[],
            )
            for i, h in enumerate(hosts)
        ]
        return imports._company_finding(project, findings, imports.ImportDraft())  # pyright: ignore[reportPrivateUsage]

    one = found("git.acme-freight.com", "wiki.acme-freight.com")
    assert one is not None and one.decision == "use-domain"
    mixed = found("git.acme-freight.com", "wiki.other-site.com", "x.other-site.com")
    assert mixed is not None and mixed.decision == "keep"
    assert found("git.acme.co.uk") is not None
    assert "co.uk" not in (found("a.co.uk").label if found("a.co.uk") else "")  # pyright: ignore[reportOptionalMemberAccess]


# -- scenarios -------------------------------------------------------------------------------


def test_saving_never_overwrites_a_file_that_holds_another_scenario(project: Project) -> None:
    authoring.save(project, authoring.blank("bar", title="Bar scenario here", text="hello there"))
    (project.scenarios_dir / "bar.yaml").rename(project.scenarios_dir / "foo.yaml")
    with pytest.raises(MirrorError) as caught:
        authoring.save(
            project,
            authoring.blank("foo", title="Foo scenario here", text="other"),
            replace=True,
        )
    assert "foo.yaml" in caught.value.what
    assert "id: bar" in (project.scenarios_dir / "foo.yaml").read_text(encoding="utf-8")


def test_a_broken_scenario_file_does_not_block_removing_another(project: Project) -> None:
    authoring.save(project, authoring.blank("mine", title="Mine, to remove", text="hello there"))
    (project.scenarios_dir / "broken.yaml").write_text("id: [unclosed\n", encoding="utf-8")
    authoring.remove(project, "mine")
    assert not (project.scenarios_dir / "mine.yaml").exists()


# -- agents ----------------------------------------------------------------------------------


def test_a_browser_agent_s_variables_take_the_model_route_as_a_hosted_one_s_do() -> None:
    desk = browser.BrowserPlacement(name="vdi-1", ip="10.40.0.150")
    env = browser.environment(
        {"KEY": "${model.key}", "URL": "${model.url}"},
        {},
        desk,
        {"key": "sk-placeholder", "url": "https://h/v1"},
    )
    assert env["KEY"] == "sk-placeholder"
    assert env["URL"] == "https://h/v1"


def test_a_tools_server_that_is_absent_or_present_issues_the_agent_no_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    issued: list[str] = []

    def apps() -> list[Any]:
        return [
            SimpleNamespace(id=name, visibility=name, is_mcp=True, tools=object(), product=None)
            for name in ("absent", "present", "granted")
        ]

    monkeypatch.setattr(agents_svc, "_world", lambda _p: SimpleNamespace(org="o"))
    monkeypatch.setattr(agents_svc, "resolve_person", lambda *_a: SimpleNamespace(username="u"))
    monkeypatch.setattr(agents_svc, "_manifest", lambda _p: None)
    monkeypatch.setattr(agents_svc, "project_plan", lambda *_a: SimpleNamespace(apps=apps()))
    monkeypatch.setattr(agents_svc, "app_secrets", lambda *_a: {})
    monkeypatch.setattr(agents_svc, "Relay", lambda _d: None)

    def fake_issue(_d: Any, _p: Any, app: Any, *_a: Any) -> Any:
        issued.append(app.id)
        return SimpleNamespace()

    monkeypatch.setattr(agents_svc, "_issue_mcp", fake_issue)
    agent = SimpleNamespace(grants={"absent": {}, "present": {}, "granted": {}})
    agents_svc.issue(None, agent, docker=object())  # pyright: ignore[reportArgumentType]
    assert issued == ["granted"]


def test_an_agent_name_cannot_climb_out_of_the_agents_folder(project: Project) -> None:
    with pytest.raises(MirrorError):
        onboard.load_draft(project, "../mirror")
    with pytest.raises(MirrorError):
        onboard.draft_agent(project, "../mirror")


@pytest.mark.parametrize(
    "kw",
    [
        {"host": "https://api.openai.com"},
        {"hosted_tools": "sometimes"},
        {"credential_env": "my key"},
    ],
)
def test_a_model_route_that_is_not_valid_is_a_mirror_error(
    project: Project, kw: dict[str, str]
) -> None:
    with pytest.raises(MirrorError):
        onboard.add_model_route(project, "cloud", provider="openai", **kw)
