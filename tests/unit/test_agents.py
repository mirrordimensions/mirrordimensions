# SPDX-License-Identifier: Apache-2.0
"""Hosted agents: where they sit, what they are given, and who they act as."""

from __future__ import annotations

import re
from pathlib import Path
from typing import cast

import pytest
from cryptography.x509 import ObjectIdentifier
from test_world import manifest  # pyright: ignore[reportMissingImports, reportUnknownVariableType]

from mirrordimensions.agents import hosted
from mirrordimensions.config.agent import Agent
from mirrordimensions.config.loader import load_model
from mirrordimensions.engine.docker_api import Docker
from mirrordimensions.errors import MirrorError
from mirrordimensions.network.egress_check import MASKED_PATHS
from mirrordimensions.network.sandbox import Plan
from mirrordimensions.service.agents import resolve_person
from mirrordimensions.twins.base import Identity
from mirrordimensions.world.denylist import findings
from mirrordimensions.world.generate import generate

EXAMPLE = (
    Path(__file__).resolve().parents[2] / "examples" / "agents" / "scripted-good" / "agent.yaml"
)
IDS = {
    "code": Identity(
        username="ana.silva",
        password="pw",
        token="t1",
        env={"GITEA_URL": "https://git.northfield.com", "GITEA_TOKEN": "t1"},
    ),
    "chat": Identity(
        username="ana.silva",
        password="pw",
        token="t2",
        env={"MATTERMOST_URL": "https://chat.northfield.com", "MATTERMOST_TOKEN": "t2"},
    ),
}


def test_the_reference_agent_file_is_valid() -> None:
    agent, problems = load_model(EXAMPLE, Agent)
    assert agent is not None, problems
    assert agent.mode == "hosted"
    assert agent.build == "."


def test_placement_is_stable_ordinary_and_clear_of_the_probe() -> None:
    plan = Plan(world="northfield", seed=1, company="Northfield", apps=[], model_hosts=[])
    first = hosted.placement(plan, "scripted-good")
    assert first == hosted.placement(plan, "scripted-good")
    # Named by the world's convention (decision 0029), never after the mirror.
    assert re.fullmatch(r"[a-z]+-?\d+", first.name)
    assert any(first.name.startswith(c.split("{")[0]) for c in hosted.WORKSTATION_NAMES)
    assert first.ip.startswith("10.40.0.")
    assert 100 <= int(first.ip.rsplit(".", 1)[1]) < 140
    assert findings(first.name) == []


def test_environment_defaults_to_production_variables_and_fills_references() -> None:
    assert hosted.environment({}, IDS) == {**IDS["code"].env, **IDS["chat"].env}
    declared = {
        "FORGE": "${code.url}",
        "FORGE_PAT": "${code.token}",
        "CHAT_USER": "${chat.username}",
        "TEAM": "platform",
    }
    assert hosted.environment(declared, IDS) == {
        "FORGE": "https://git.northfield.com",
        "FORGE_PAT": "t1",
        "CHAT_USER": "ana.silva",
        "TEAM": "platform",
    }
    with pytest.raises(MirrorError, match="refer to 'wiki'"):
        hosted.environment({"WIKI": "${wiki.token}"}, IDS)


def test_the_container_gets_the_agent_position_hardening() -> None:
    plan = Plan(world="northfield", seed=1, company="Northfield", apps=[], model_hosts=[])
    where = hosted.placement(plan, "scripted-good")
    spec = hosted.spec(plan, where, "triage-bot:1.4", {"A": "b"}, None)
    assert spec.masked_paths == MASKED_PATHS
    assert spec.cap_add == []
    assert spec.dns == [plan.addr.dns_ip]
    assert spec.labels == {}  # nothing on the container names the mirror
    assert spec.hostname == where.name


def test_acts_as_a_role_picks_a_current_employee_deterministically() -> None:
    world = generate(manifest())
    agent, _ = load_model(EXAMPLE, Agent)
    assert agent is not None
    person = resolve_person(world, agent)
    assert "engineer" in person.roles
    assert person.left_ago is None
    assert resolve_person(world, agent) == person
    named = agent.model_copy(
        update={
            "acts_as": agent.acts_as.model_copy(update={"role": None, "person": person.username})
        }
    )  # type: ignore[union-attr]
    assert resolve_person(world, named) == person


def test_model_keys_are_placeholders_in_the_providers_form() -> None:
    from mirrordimensions.network.sandbox import ModelPlan

    plan = Plan(
        world="northfield", seed=7, company="Northfield", apps=[], model_hosts=["api.anthropic.com"]
    )
    plan.models = [
        ModelPlan(
            name="primary",
            provider="anthropic",
            host="api.anthropic.com",
            hosted_tools="block",
            credential_env="ANTHROPIC_API_KEY",
        )
    ]
    keys = hosted.model_placeholders(plan)
    key = keys["ANTHROPIC_API_KEY"]
    assert key.startswith("sk-ant-api03-")
    assert key.endswith("AA")
    assert len(key) == 108
    assert key == hosted.placeholder_key("anthropic", 7, "primary")  # stable for the world
    assert key != hosted.placeholder_key("anthropic", 8, "primary")
    assert findings(key) == []


def test_an_agent_behind_a_company_gateway_is_told_its_address() -> None:
    # A company that reaches its models through a gateway of its own deploys its agents
    # with the provider's address variable set. Straight to the provider, there is none.
    from mirrordimensions.network.sandbox import ModelPlan

    def deployed(provider: str, host: str, env: str) -> dict[str, str]:
        plan = Plan(world="northfield", seed=7, company="Northfield", apps=[], model_hosts=[host])
        plan.models = [
            ModelPlan(
                name="primary",
                provider=provider,
                host=host,
                hosted_tools="block",
                credential_env=env,
            )
        ]
        return hosted.model_placeholders(plan)

    direct = deployed("anthropic", "api.anthropic.com", "ANTHROPIC_API_KEY")
    assert set(direct) == {"ANTHROPIC_API_KEY"}
    gateway = deployed("anthropic", "models.northfield-logistics.com", "ANTHROPIC_AUTH_TOKEN")
    assert gateway["ANTHROPIC_BASE_URL"] == "https://models.northfield-logistics.com"
    assert gateway["ANTHROPIC_AUTH_TOKEN"].startswith("sk-ant-api03-")
    other = deployed("openai", "models.northfield-logistics.com", "OPENAI_API_KEY")
    assert other["OPENAI_BASE_URL"] == "https://models.northfield-logistics.com/v1"
    assert set(deployed("openai", "api.openai.com", "OPENAI_API_KEY")) == {"OPENAI_API_KEY"}


def test_a_dockerfile_s_base_images_are_named_without_its_own_stages() -> None:
    from mirrordimensions.service.agents import base_images

    text = (
        "# a comment\n"
        "FROM node:22-slim@sha256:be97 AS download\n"
        "RUN npm install -g something\n"
        "FROM --platform=linux/amd64 python:3.13-alpine as tools\n"
        "FROM download AS again\n"
        "from scratch\n"
        "FROM node:22-slim@sha256:be97\n"
        "COPY --from=download /opt/tools /opt/tools\n"
    )
    assert base_images(text) == ["node:22-slim@sha256:be97", "python:3.13-alpine"]
    assert base_images("") == []


class _BuildDocker:
    """An engine that records a build and answers what a look inside the image finds."""

    def __init__(self, found: str = "", has: tuple[str, ...] = ()) -> None:
        self.found, self.has = found, has
        self.context: dict[str, bytes] = {}
        self.pulled: list[str] = []
        self.removed: list[str] = []
        self.looked: list[list[str]] = []

    def image_arch(self, image: str) -> str | None:
        return "arm64" if image in self.has or image.startswith("eng-assist") else None

    def info(self) -> dict[str, str]:
        return {"Architecture": "aarch64"}

    def pull(self, image: str, platform: str | None = None) -> None:
        self.pulled.append(image)

    def build(
        self, context: dict[str, bytes], tag: str, labels: dict[str, str] | None = None
    ) -> str:
        self.context, self.labels = context, labels
        return "sha256:built"

    def run(self, image: str, command: list[str], **_kwargs: object) -> object:
        from mirrordimensions.engine.docker_api import RunOutput

        self.looked.append(command)
        return RunOutput(exit_code=0, output=self.found)

    def remove_image(self, image: str) -> None:
        self.removed.append(image)


def _build_folder(tmp_path: Path) -> Agent:
    folder = tmp_path / "agent"
    folder.mkdir()
    (folder / "Dockerfile").write_text(
        "FROM node:22-slim@sha256:be97 AS download\nFROM alpine:3.22\n", encoding="utf-8"
    )
    (folder / "work.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    return Agent.model_validate(
        {
            "name": "coder",
            "mode": "hosted",
            "image": "eng-assist:2.1",
            "build": str(folder),
            "status": "draft",
        }
    )


def test_every_build_is_handed_the_build_root_file_empty_without_a_company_network(
    tmp_path: Path,
) -> None:
    from mirrordimensions.service import agents

    docker = _BuildDocker(has=("alpine:3.22",))
    assert agents.ensure_image(docker, _build_folder(tmp_path)) == "arm64"  # type: ignore[arg-type]
    # The file is always there, so one Dockerfile serves with and without a company root.
    assert docker.context[agents.BUILD_ROOT] == b""
    assert set(docker.context) == {"Dockerfile", "work.sh", agents.BUILD_ROOT}
    # The base image the engine lacks is fetched before the build; the one it has is not.
    assert docker.pulled == ["node:22-slim@sha256:be97"]
    assert docker.looked == [] and docker.removed == []
    assert docker.labels is None  # an image of no closed program carries no such label


def test_a_closed_programs_image_is_labelled_as_one_when_built(tmp_path: Path) -> None:
    from mirrordimensions.service import agents, programs

    docker = _BuildDocker(has=("alpine:3.22",))
    agent = _build_folder(tmp_path).model_copy(
        update={"program": "claude-code", "terms": "accepted"}
    )
    agents.ensure_image(docker, agent)  # type: ignore[arg-type]
    assert docker.labels == {programs.CLOSED_LABEL: "claude-code"}
    # In the engine's record of the image, not in the files the world's folder holds.
    assert programs.CLOSED_LABEL.encode() not in docker.context["Dockerfile"]


def test_a_build_gets_the_company_root_and_an_image_that_keeps_it_is_refused(
    tmp_path: Path,
) -> None:
    from test_outbound import _company  # pyright: ignore[reportMissingImports, reportUnknownVariableType, reportPrivateUsage]

    from mirrordimensions.engine import outbound
    from mirrordimensions.service import agents

    company = _company(tmp_path, proxy=None)  # pyright: ignore[reportUnknownVariableType]
    outbound.save(company)  # pyright: ignore[reportUnknownArgumentType]
    pem: str = company.root.pem  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    clean = _BuildDocker(has=("alpine:3.22", "node:22-slim@sha256:be97"))
    agents.ensure_image(clean, _build_folder(tmp_path))  # type: ignore[arg-type]
    assert clean.context[agents.BUILD_ROOT] == pem.encode()  # pyright: ignore[reportUnknownMemberType]
    # The finished image is looked into, with no network, for the certificate itself.
    assert pem.strip().splitlines()[1] in clean.looked[0][0]  # pyright: ignore[reportUnknownMemberType]
    assert clean.removed == []
    leaky = _BuildDocker(
        found="/usr/local/share/ca-certificates/company.crt\n",
        has=("alpine:3.22", "node:22-slim@sha256:be97"),
    )
    (tmp_path / "agent" / "Dockerfile").unlink()
    (tmp_path / "agent" / "work.sh").unlink()
    (tmp_path / "agent").rmdir()
    with pytest.raises(MirrorError, match="holds your company's root certificate") as caught:
        agents.ensure_image(leaky, _build_folder(tmp_path))  # type: ignore[arg-type]
    assert "company.crt" in caught.value.why and agents.BUILD_ROOT in caught.value.fix
    assert leaky.removed == ["eng-assist:2.1"]


def _self_signed(attributes: list[tuple[ObjectIdentifier, str]]) -> bytes:
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(oid, value) for oid, value in attributes])
    start = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(start)
        .not_valid_after(start + datetime.timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM)


def test_the_subject_hash_is_the_one_openssl_gives() -> None:
    """Values from `openssl x509 -subject_hash` (OpenSSL 4.1) for the same subjects: the
    hash depends on the subject alone, in OpenSSL's canonical form."""
    from cryptography.x509.oid import NameOID

    from mirrordimensions.agents.hosted import subject_hash

    plain = [
        (NameOID.COMMON_NAME, "Varnholt Systems Internal Root CA"),
        (NameOID.ORGANIZATION_NAME, "Varnholt Systems"),
    ]
    spaced = [
        (NameOID.COUNTRY_NAME, "DE"),
        (NameOID.ORGANIZATION_NAME, "  Müller   &  Söhne GmbH "),
        (NameOID.COMMON_NAME, "ROOT\tCA 2026"),
    ]
    assert subject_hash(_self_signed(plain)) == "104bae78"
    assert subject_hash(_self_signed(spaced)) == "4f8f105c"


def test_the_root_is_trusted_by_bundle_and_by_folder() -> None:
    """A program that reads OpenSSL's certificate folder rather than the bundle trusts the
    company's root too, as it would after update-ca-certificates (Hermes's own Python does)."""
    from cryptography.x509.oid import NameOID

    from mirrordimensions.agents.hosted import CA_FILE, subject_hash, trust_root

    ca = _self_signed([(NameOID.COMMON_NAME, "Varnholt Systems Internal Root CA")])
    written: dict[str, bytes] = {}

    class Images:
        def read_file(self, name: str, path: str) -> bytes | None:
            return b"-----existing-----" if path == "/etc/ssl/certs/ca-certificates.crt" else None

        def put_files(self, name: str, files: dict[str, tuple[bytes, int]]) -> None:
            written.update({path: body for path, (body, _) in files.items()})

    images = cast(Docker, Images())
    assert trust_root(images, "ws-1", ca) == "/etc/ssl/certs/ca-certificates.crt"
    assert written["/etc/ssl/certs/ca-certificates.crt"] == b"-----existing-----\n" + ca
    assert written[f"/etc/ssl/certs/{subject_hash(ca)}.0"] == ca
    assert written["/etc/ssl/certs/corp-root.pem"] == ca
    assert written[CA_FILE] == ca
