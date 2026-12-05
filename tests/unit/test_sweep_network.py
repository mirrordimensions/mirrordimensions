# SPDX-License-Identifier: Apache-2.0
"""Fixes from the network and engine sweep: gateway body checks, manifest limits, leaf
renewal, refreshed broker visibility, image pulls, teardown by label, the host driver."""

from __future__ import annotations

import gzip
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from pydantic import ValidationError

from mirrordimensions.config.manifest import MAX_APPS, Manifest
from mirrordimensions.devices.world import mqttwire
from mirrordimensions.engine import host as host_mod
from mirrordimensions.errors import MirrorError
from mirrordimensions.network import sandbox
from mirrordimensions.network.ca import create_root_ca
from mirrordimensions.network.certs import ensure_leaves, load_ca, mint_leaf
from mirrordimensions.network.payloads import models as m

COMPANY = {"name": "Northfield Logistics", "domain": "northfield-logistics.com", "seed": 4}


def manifest(**extra: Any) -> dict[str, Any]:
    return {"version": 1, "name": "w", "company": COMPANY, **extra}


def app(i: int, host: str | None = None, **more: Any) -> dict[str, Any]:
    return {
        "id": f"a{i}",
        "product": "gitea",
        "hostname": host or f"app{i}.northfield-logistics.com",
        **more,
    }


# -- the gateway's checks of what the agent sends ---------------------------------------


def test_a_search_model_counts_as_a_hosted_tool() -> None:
    body = json.dumps({"model": "gpt-4o-search-preview", "messages": []}).encode()
    assert m.hosted_tools_in("openai", body) == ["model:gpt-4o-search-preview"]
    assert m.hosted_tools_in("openai", b'{"model":"gpt-4o"}') == []
    assert m.hosted_tools_in("anthropic", body) == []


def test_the_tools_are_found_once_the_body_is_decoded() -> None:
    body = json.dumps({"tools": [{"type": "web_search_20250305"}]}).encode()
    assert m.hosted_tools_in("anthropic", body)
    # What the gateway used to be given: the bytes as sent, which hid them.
    assert m.hosted_tools_in("anthropic", gzip.compress(body)) == []


def test_a_body_that_cannot_be_read_is_refused_in_the_providers_shape() -> None:
    status, _, raw = m.undecodable("anthropic")
    assert status == 400 and json.loads(raw)["type"] == "error"
    assert json.loads(m.undecodable("openai")[2])["error"]["type"] == "invalid_request_error"


# -- the manifest ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (
            {
                "models": [
                    {"name": "a", "provider": "anthropic", "host": "api.x.com"},
                    {"name": "b", "provider": "anthropic", "host": "API.x.com"},
                ]
            },
            "model hosts must be unique",
        ),
        (
            {
                "apps": [app(1, "git.x.com")],
                "models": [{"name": "a", "provider": "anthropic", "host": "Git.x.com"}],
            },
            "must differ from every app hostname",
        ),
        (
            {"models": [{"name": "a", "provider": "azure-openai", "host": "x.openai.com"}]},
            "azure-openai is not supported",
        ),
        ({"apps": [app(i) for i in range(MAX_APPS + 1)]}, f"at most {MAX_APPS} apps"),
    ],
)
def test_the_manifest_refuses_routes_that_would_replace_each_other(
    extra: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        Manifest.model_validate(manifest(**extra))


def test_a_full_address_plan_is_accepted() -> None:
    Manifest.model_validate(manifest(apps=[app(i) for i in range(MAX_APPS)]))
    plan = sandbox.plan_from(
        Manifest.model_validate(manifest(apps=[app(i) for i in range(MAX_APPS)]))
    )
    ips = [a.ip for a in plan.apps] + [a.db_ip for a in plan.apps]
    assert len(set(ips)) == len(ips)


# -- leaves --------------------------------------------------------------------------------


def _ca(tmp_path: Path) -> Path:
    ca_dir = tmp_path / "ca"
    create_root_ca(ca_dir, "Northfield Logistics", 4)
    return ca_dir


def test_a_leaf_near_its_end_or_from_another_ca_is_minted_again(tmp_path: Path) -> None:
    ca_dir, leaves = _ca(tmp_path), tmp_path / "certs"
    first = ensure_leaves(ca_dir, leaves, ["git.x.com"], 4)[0]
    assert ensure_leaves(ca_dir, leaves, ["git.x.com"], 4)[0].pem == first.pem  # kept
    cert = x509.load_pem_x509_certificate(first.pem)
    later = cert.not_valid_after_utc - timedelta(days=10)
    renewed = ensure_leaves(ca_dir, leaves, ["git.x.com"], 4, now=later)[0]
    assert renewed.pem != first.pem
    assert (leaves / "git.x.com.pem").read_bytes() == renewed.pem
    # A new CA (a project made again over the old folder): the old leaf is not its own.
    other = tmp_path / "other"
    create_root_ca(other, "Northfield Logistics", 4)
    assert ensure_leaves(other, leaves, ["git.x.com"], 4)[0].pem != renewed.pem


def test_a_long_hostname_gets_a_leaf_named_by_its_san_alone(tmp_path: Path) -> None:
    cert_ca, key = load_ca(_ca(tmp_path))
    host = "a" * 50 + "." + "b" * 30 + ".example.com"
    leaf = mint_leaf(cert_ca, key, host, 4, datetime.now(UTC))
    cert = x509.load_pem_x509_certificate(leaf.pem)
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
    assert san.critical and san.value.get_values_for_type(x509.DNSName) == [host]
    short = x509.load_pem_x509_certificate(mint_leaf(cert_ca, key, "git.x.com", 4).pem)
    assert short.subject.rfc4514_string() == "CN=git.x.com"


# -- routes ----------------------------------------------------------------------------------


def test_a_brokers_visibility_is_refreshed_with_the_routes() -> None:
    def plan(visibility: str) -> sandbox.Plan:
        return sandbox.plan_from(
            Manifest.model_validate(
                manifest(
                    apps=[
                        {
                            "id": "bus",
                            "kind": "message-broker",
                            "hostname": "mqtt.northfield-logistics.com",
                            "visibility": visibility,
                        }
                    ]
                )
            )
        )

    current = sandbox.routes_json(plan("granted"), [])
    assert json.loads(current)["mqtt"]["mqtt.northfield-logistics.com"]["visibility"] == "granted"
    fresh = json.loads(sandbox.refreshed_routes(current, plan("denied")))
    assert fresh["mqtt"]["mqtt.northfield-logistics.com"]["visibility"] == "denied"


def test_the_brokers_listener_notices_two_rewrites_in_one_second(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sys.path.insert(0, str(Path(mqttwire.__file__).parent))
    from mirrordimensions.network.payloads import mqttcap

    routes_file = tmp_path / "routes.json"
    monkeypatch.setattr(mqttcap, "ROUTES", str(routes_file))
    seen = mqttcap.Routes()
    for visibility in ("granted", "denied"):
        routes_file.write_text(json.dumps({"mqtt": {"b.x.com": {"visibility": visibility}}}))
        os.utime(routes_file, ns=(10**18, 10**18))  # the same modification time, as a copy in
        seen.reload()
        assert seen.brokers["b.x.com"]["visibility"] == visibility


# -- the engine ---------------------------------------------------------------------------


class FakeDocker:
    def __init__(self, held: str | None = None, fail: bool = False) -> None:
        self.held, self.fail = held, fail
        self.pulled: list[str] = []
        self.removed: list[str] = []
        self.labeled = ["app-03", "db-03"]

    def image_arch(self, image: str) -> str | None:
        return self.held

    def pull(self, image: str, platform: str | None = None) -> None:
        from docker.errors import APIError

        if self.fail:
            raise APIError("no route to registry-1.docker.io")
        self.pulled.append(image)

    def remove(self, name: str) -> None:
        self.removed.append(name)

    def remove_network(self, name: str) -> None:
        pass

    def containers_labeled(self, key: str, value: str) -> list[str]:
        assert (key, value) == (sandbox.LABEL, "w")
        return self.labeled


def test_an_image_the_engine_holds_by_digest_is_not_pulled() -> None:
    image = "alpine:3.22@sha256:" + "0" * 64
    docker = FakeDocker(held="arm64")
    sandbox._ensure_image(docker, image, None)  # type: ignore[arg-type]
    sandbox._ensure_image(docker, image, "linux/arm64")  # type: ignore[arg-type]
    assert docker.pulled == []
    sandbox._ensure_image(docker, image, "linux/amd64")  # type: ignore[arg-type]
    sandbox._ensure_image(FakeDocker(), "nginx:1", None)  # type: ignore[arg-type]
    assert docker.pulled == [image]


def test_a_failed_pull_says_what_to_do() -> None:
    with pytest.raises(MirrorError) as caught:
        sandbox._ensure_image(FakeDocker(fail=True), "alpine:3.22", None)  # type: ignore[arg-type]
    assert "mirror engine fetch" in caught.value.fix


def test_down_removes_every_container_the_world_labelled() -> None:
    plan = sandbox.plan_from(Manifest.model_validate(manifest(apps=[app(1)])))
    docker = FakeDocker()
    sandbox.down(docker, plan)  # type: ignore[arg-type]
    assert {"app-03", "db-03", "app-01", sandbox.GATEWAY_NAME} <= set(docker.removed)


def test_the_host_driver_refuses_until_it_can_seal_a_world(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = host_mod.HostEngine()
    for call in (lambda: engine.setup(None), engine.start):  # type: ignore[arg-type]
        with pytest.raises(MirrorError) as caught:
            call()
        assert "mirror engine setup" in caught.value.fix and "firewall" in caught.value.what

    def missing(*_a: Any, **_k: Any) -> None:
        raise FileNotFoundError("docker")

    monkeypatch.setattr(host_mod.subprocess, "run", missing)
    assert engine.status().state == "absent"


# -- provisioning ---------------------------------------------------------------------------

SCRIPT = files("mirrordimensions.engine.provision").joinpath("provision.sh").read_text("utf-8")


def _only_key(colons: str, fingerprint: str) -> bool:
    start = SCRIPT.index("only_key() {")
    function = SCRIPT[start : SCRIPT.index("\n}\n", start) + 3]
    program = f"gpg() {{ printf '%s\\n' \"$FAKE\"; }}\n{function}\nonly_key file {fingerprint}"
    done = subprocess.run(["bash", "-c", program], env={**os.environ, "FAKE": colons}, check=False)
    return done.returncode == 0


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="the script runs in the engine's Linux; Windows' own bash starts WSL",
)
def test_a_signing_key_file_must_hold_exactly_the_pinned_key() -> None:
    one = "pub:-:4096:1:AAAA:1:::::\nfpr:::::::::GOOD:\nsub:-:4096:1:BBBB:1:::::\nfpr:::::::::SUB:"
    assert _only_key(one, "GOOD")
    assert not _only_key(one, "SUB")  # a subkey is not the key
    assert not _only_key(one + "\npub:-:4096:1:CCCC:1:::::\nfpr:::::::::EVIL:", "GOOD")
    assert not _only_key("", "GOOD")


def test_forwarded_ipv6_is_logged_under_a_prefix_the_parser_reads() -> None:
    assert "edge-drop ipv6" not in SCRIPT


def test_a_failed_check_does_not_leave_the_test_address_allowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mirrordimensions.engine import checks

    class Docker:
        def remove_network(self, name: str) -> None:
            pass

        def create_network(self, name: str) -> dict[str, Any]:
            return {"IPAM": {"Config": [{"Subnet": "172.30.0.0/16"}]}}

    class Engine:
        def __init__(self) -> None:
            self.commands: list[tuple[str, ...]] = []

        def shell(self, *command: str) -> Any:
            self.commands.append(command)
            return type("Done", (), {"stdout": "", "returncode": 0})()

    calls = {"n": 0}

    def nc(*_a: Any, **_k: Any) -> bool:
        calls["n"] += 1
        if calls["n"] == 4:  # the probe after the address was allowed
            raise RuntimeError("the engine went away")
        return False

    monkeypatch.setattr(checks, "_nc", nc)
    engine = Engine()
    with pytest.raises(RuntimeError):
        checks._egress_checks(engine, Docker())  # type: ignore[arg-type]
    verbs = [c[2] for c in engine.commands if c[:2] == ("sudo", "nft")]
    assert verbs == ["add", "delete"]
