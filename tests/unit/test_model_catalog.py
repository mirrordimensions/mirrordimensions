# SPDX-License-Identifier: Apache-2.0
"""The model services catalog: each entry says where it was read, and makes a route the
manifest accepts and the gateway forwards."""

from __future__ import annotations

import datetime
import json
from pathlib import Path

import pytest
from ruamel.yaml import YAML
from typer.testing import CliRunner

from mirrordimensions.agents import hosted
from mirrordimensions.catalog import models as catalog
from mirrordimensions.cli.app import app
from mirrordimensions.config.manifest import Manifest, ModelRoute
from mirrordimensions.errors import MirrorError
from mirrordimensions.network import sandbox
from mirrordimensions.network.payloads import models as rules
from mirrordimensions.service import init_project, load_project, onboard


def test_every_entry_says_where_and_when_it_was_read() -> None:
    found = catalog.services()
    assert len(found) >= 44
    assert len({s.id for s in found}) == len(found)
    # A host names one service: the APIs it offers there are listed on its one entry.
    hosts = [s.host for s in found if s.host]
    assert len(set(hosts)) == len(hosts)
    for s in found:
        assert datetime.date.fromisoformat(s.checked) <= datetime.date(2100, 1, 1), s.id
        assert all(url.startswith("https://") for url in s.sources), s.id
        # A gateway someone hosts has no address of its own; every other service has one.
        assert s.host or s.host_form or "--host" in s.notes, s.id


def test_every_entry_makes_a_route_the_manifest_accepts() -> None:
    for s in catalog.services():
        route = s.route(
            host=None if s.host else "models.northfield-logistics.com",
            base_path="/v1/projects/northfield/locations/global/endpoints/openapi"
            if s.path_form
            else None,
        )
        made = ModelRoute.model_validate(route)
        assert made.provider == s.api and made.credential is not None
        # Only what differs from the provider's own way is written.
        assert ("base_path" in route) == (s.base_path != "/v1" or bool(s.path_form)), s.id
        differs = s.scheme != catalog.DEFAULT_SCHEME[s.api]
        assert ("scheme" in route["credential"]) == differs, s.id  # type: ignore[operator]


def test_a_service_is_found_by_id_and_by_host() -> None:
    assert catalog.get(" OpenRouter ").host == "openrouter.ai"
    found = catalog.by_host("api.groq.com")
    assert found is not None and found.id == "groq"
    assert catalog.by_host("models.northfield-logistics.com") is None
    with pytest.raises(MirrorError, match="No model service called") as caught:
        catalog.get("opnrouter")
    assert "mirror model list" in caught.value.fix
    with pytest.raises(MirrorError, match="has no one address"):
        catalog.get("litellm").route()


def test_only_paths_under_a_service_s_own_prefix_are_forwarded() -> None:
    router = rules.Route(provider="openai", base_path="/api/v1")
    assert rules.is_inference(router, "POST", "/api/v1/chat/completions")
    assert rules.is_inference(router, "POST", "/api/v1/responses?stream=true")
    # The provider's usual path is not this service's, and nothing else under the prefix is.
    assert not rules.is_inference(router, "POST", "/v1/chat/completions")
    assert not rules.is_inference(router, "POST", "/api/v1/files")
    assert not rules.is_inference(router, "GET", "/api/v1/chat/completions")
    assert not rules.is_inference(router, "POST", "/api/v1x/chat/completions")
    # No prefix at all (the API at the top of the host).
    bare = rules.Route(provider="openai", base_path="")
    assert rules.is_inference(bare, "POST", "/chat/completions")
    assert not rules.is_inference(bare, "POST", "/v1/chat/completions")
    # A longer prefix, and Anthropic's shape behind one.
    assert rules.is_inference(
        rules.Route(provider="openai", base_path="/v1beta/openai"),
        "POST",
        "/v1beta/openai/chat/completions",
    )
    behind = rules.Route(provider="anthropic", base_path="/inference/v1")
    assert rules.is_inference(behind, "POST", "/inference/v1/messages")
    assert not rules.is_inference(behind, "POST", "/v1/messages")
    # Left out, or the usual one: as before.
    for usual in (None, "/v1"):
        plain = rules.Route(provider="openai", base_path=usual)
        assert rules.is_inference(plain, "POST", "/v1/chat/completions")
        assert not rules.is_inference(plain, "POST", "/api/v1/chat/completions")


def test_a_client_is_given_the_address_in_the_form_it_expects() -> None:
    assert hosted.base_url("openai", "openrouter.ai", "/api/v1") == "https://openrouter.ai/api/v1"
    assert hosted.base_url("openai", "api.deepseek.com", "") == "https://api.deepseek.com"
    assert hosted.base_url("openai", "models.northfield-logistics.com", None) == (
        "https://models.northfield-logistics.com/v1"
    )
    # Anthropic's clients add /v1 themselves.
    assert hosted.base_url("anthropic", "models.northfield-logistics.com", None) == (
        "https://models.northfield-logistics.com"
    )
    assert hosted.base_url("anthropic", "api.fireworks.ai", "/inference/v1") == (
        "https://api.fireworks.ai/inference"
    )


def _world(tmp_path: Path) -> Path:
    root = tmp_path / "northfield-ops"
    init_project(root, seed=48213)
    return root


def _models(root: Path) -> list[dict[str, object]]:
    data = YAML(typ="safe").load((root / "mirror.yaml").read_text(encoding="utf-8"))  # pyright: ignore[reportUnknownMemberType]
    return list(data["models"])


def test_a_route_is_added_from_the_catalog_and_reaches_the_gateway_and_the_agent(
    tmp_path: Path,
) -> None:
    root = _world(tmp_path)
    project = load_project(root)
    onboard.add_service_route(project, "groq", name="primary")
    assert _models(root) == [
        {
            "name": "primary",
            "provider": "openai",
            "host": "api.groq.com",
            "credential": {"from_env": "GROQ_API_KEY"},
            "base_path": "/openai/v1",
        }
    ]
    manifest = Manifest.model_validate(
        YAML(typ="safe").load((root / "mirror.yaml").read_text(encoding="utf-8"))  # pyright: ignore[reportUnknownMemberType]
    )
    plan = sandbox.plan_from(manifest)
    plan.models[0].ip, plan.models[0].port, plan.models[0].credential = "203.0.113.9", 443, "k"
    route = json.loads(sandbox.routes_json(plan, []))["routes"]["api.groq.com"]
    assert route["model"]["base_path"] == "/openai/v1"
    deployed = hosted.model_placeholders(plan)
    assert deployed["OPENAI_BASE_URL"] == "https://api.groq.com/openai/v1"
    assert set(deployed) == {"GROQ_API_KEY", "OPENAI_BASE_URL"}
    # A second route with the same name or host is refused, and the file is left alone.
    for again in ({"name": "primary"}, {}):
        with pytest.raises(MirrorError, match="already has a model route"):
            onboard.add_service_route(project, "openrouter" if again else "groq", **again)
    assert len(_models(root)) == 1
    # A gateway someone hosts: its host is given, and how it takes the key.
    onboard.add_service_route(
        project,
        "litellm",
        host="models.northfield-logistics.com",
        scheme="bearer",
        key_env="ANTHROPIC_AUTH_TOKEN",
    )
    assert _models(root)[1]["credential"] == {
        "from_env": "ANTHROPIC_AUTH_TOKEN",
        "scheme": "bearer",
    }
    with pytest.raises(MirrorError, match="does not make a valid model route"):
        onboard.add_service_route(project, "litellm", host="https://models.northfield.com")


def test_a_placeholder_key_takes_the_service_s_own_form() -> None:
    usual = hosted.placeholder_key("openai", 7, "primary")
    assert usual.startswith("sk-proj-")
    theirs = hosted.placeholder_key("openai", 7, "primary", "sk-or-v1-")
    assert theirs.startswith("sk-or-v1-") and theirs != usual
    assert theirs == hosted.placeholder_key("openai", 7, "primary", "sk-or-v1-")


def test_the_commands_list_the_catalog_and_add_a_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _world(tmp_path)
    monkeypatch.chdir(root)
    run = CliRunner()
    listed = run.invoke(app, ["--no-color", "model", "list"])
    assert (
        listed.exit_code == 0
        and "openrouter" in listed.output
        and "OPENROUTER_API_KEY" in listed.output
    )
    document = json.loads(run.invoke(app, ["--json", "model", "list"]).output)
    assert {entry["id"] for entry in document} >= {"anthropic", "openai", "groq", "litellm"}
    added = run.invoke(app, ["--no-color", "model", "add", "openrouter", "--name", "primary"])
    assert added.exit_code == 0 and "export OPENROUTER_API_KEY=" in added.output
    assert _models(root)[0]["base_path"] == "/api/v1"
    assert run.invoke(app, ["model", "add", "nosuch"]).exit_code != 0
    assert run.invoke(app, ["model", "add", "groq", "--scheme", "basic"]).exit_code != 0
    assert len(_models(root)) == 1


def test_a_service_with_the_customer_s_own_host_or_path_asks_for_it() -> None:
    azure = catalog.get("azure-openai")
    with pytest.raises(MirrorError, match="its host is your own") as caught:
        azure.route()
    assert "<your resource>.openai.azure.com" in caught.value.why
    made = azure.route(host="northfield.openai.azure.com")
    assert made["base_path"] == "/openai/v1" and made["provider"] == "openai"
    vertex = catalog.get("vertex-ai")
    with pytest.raises(MirrorError, match="a path with your own names") as caught:
        vertex.route()
    assert "/v1/projects/<project>/locations/<location>/endpoints/openapi" in caught.value.why
    path = "/v1/projects/northfield-prod/locations/global/endpoints/openapi"
    assert ModelRoute.model_validate(vertex.route(base_path=path)).base_path == path


def test_the_cloud_platforms_are_reached_through_their_key_endpoints() -> None:
    claude = catalog.get("bedrock").route(host="bedrock-runtime.us-east-1.amazonaws.com")
    assert claude == {
        "name": "bedrock",
        "provider": "openai",
        "host": "bedrock-runtime.us-east-1.amazonaws.com",
        "credential": {"from_env": "AWS_BEARER_TOKEN_BEDROCK"},
        "base_path": "/openai/v1",
        "also": [
            {"provider": "anthropic", "base_path": "/anthropic/v1"},
            {"provider": "aws-bedrock"},
        ],
    }
    # Anthropic's clients add /v1 themselves, so they are given the address without it.
    assert hosted.base_url("anthropic", str(claude["host"]), "/anthropic/v1") == (
        "https://bedrock-runtime.us-east-1.amazonaws.com/anthropic"
    )
    behind = rules.Route(provider="anthropic", base_path="/anthropic/v1")
    assert rules.is_inference(behind, "POST", "/anthropic/v1/messages")
    assert not rules.is_inference(behind, "POST", "/model/anthropic.claude/invoke")
    native = catalog.get("gemini").route()
    assert native["provider"] == "gemini" and native["base_path"] == "/v1beta"
    assert "scheme" not in native["credential"]  # type: ignore[operator]
    made = ModelRoute.model_validate(native)
    plain = rules.Route(provider=made.provider, base_path=made.base_path)
    assert rules.is_inference(plain, "POST", "/v1beta/models/gemini-2.5-flash:generateContent")


def test_a_world_s_routes_are_shown_and_removed_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _world(tmp_path)
    monkeypatch.chdir(root)
    run = CliRunner()
    none = run.invoke(app, ["--no-color", "model", "routes"])
    assert none.exit_code == 0 and "no model routes" in none.output
    run.invoke(app, ["model", "add", "groq"])
    gateway = ["model", "add", "litellm", "--name", "primary", "--scheme", "bearer"]
    run.invoke(app, [*gateway, "--host", "models.northfield-logistics.com"])
    shown = run.invoke(app, ["--no-color", "model", "routes"])
    assert "groq  openai API at api.groq.com/openai/v1, key in GROQ_API_KEY  (Groq)" in shown.output
    assert "primary  openai and anthropic APIs at models.northfield-logistics.com" in shown.output
    # A name that is not there, and no name at all, change nothing.
    assert run.invoke(app, ["model", "remove", "nosuch"]).exit_code != 0
    assert run.invoke(app, ["model", "remove"]).exit_code != 0
    assert run.invoke(app, ["model", "remove", "groq", "--all"]).exit_code != 0
    assert [m["name"] for m in _models(root)] == ["groq", "primary"]
    removed = run.invoke(app, ["--no-color", "model", "remove", "primary"])
    assert removed.exit_code == 0 and "Removed: primary" in removed.output
    assert [m["name"] for m in _models(root)] == ["groq"]
    # The same route can be added again, which is how a set-up is tried from the start.
    assert run.invoke(app, [*gateway, "--host", "models.northfield-logistics.com"]).exit_code == 0
    assert run.invoke(app, ["model", "remove", "--all"]).exit_code == 0
    assert _models(root) == []
    assert run.invoke(app, ["model", "remove", "--all"]).exit_code == 0


def test_one_route_serves_every_api_a_gateway_offers(tmp_path: Path) -> None:
    root = _world(tmp_path)
    project = load_project(root)
    onboard.add_service_route(
        project, "litellm", name="primary", host="models.northfield-logistics.com"
    )
    (route,) = _models(root)
    assert route["provider"] == "openai" and route["also"] == [{"provider": "anthropic"}]
    manifest = Manifest.model_validate(
        YAML(typ="safe").load((root / "mirror.yaml").read_text(encoding="utf-8"))  # pyright: ignore[reportUnknownMemberType]
    )
    plan = sandbox.plan_from(manifest)
    plan.models[0].ip, plan.models[0].port, plan.models[0].credential = "10.20.30.40", 443, "k"
    written = json.loads(sandbox.routes_json(plan, []))["routes"]["models.northfield-logistics.com"]
    made = rules.route_from(written["model"])
    assert [made.provider, *(a.provider for a in made.also)] == ["openai", "anthropic"]
    # An agent of either kind is told where to go, and holds one placeholder key.
    deployed = hosted.model_placeholders(plan)
    assert deployed["OPENAI_BASE_URL"] == "https://models.northfield-logistics.com/v1"
    assert deployed["ANTHROPIC_BASE_URL"] == "https://models.northfield-logistics.com"
    assert set(deployed) == {"LITELLM_API_KEY", "OPENAI_BASE_URL", "ANTHROPIC_BASE_URL"}
    # Asked for one kind of key, it is written so that it holds for both APIs.
    forced = catalog.get("litellm").route(host="models.northfield-logistics.com", scheme="bearer")
    assert forced["credential"] == {"from_env": "LITELLM_API_KEY", "scheme": "bearer"}
    for one in ("litellm", "bedrock", "gemini", "fireworks"):
        assert catalog.get(one).also, one
