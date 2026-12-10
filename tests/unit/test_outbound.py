# SPDX-License-Identifier: Apache-2.0
"""A company network between the gateway and the model (decision 0032): the root is used
only if this computer trusts it, the proxy stands in for the model's one address, and both
reach the gateway and nothing else."""

from __future__ import annotations

import base64
import datetime
import json
import shutil
import subprocess
import sys
from importlib.resources import files
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from typer.testing import CliRunner

from mirrordimensions.cli.app import app
from mirrordimensions.config.manifest import Manifest
from mirrordimensions.config.result import Platform
from mirrordimensions.engine import findroot, lima, netcheck, outbound, wsl
from mirrordimensions.engine.base import Resources
from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos import trust
from mirrordimensions.network import sandbox
from mirrordimensions.network.ca import create_root_ca
from mirrordimensions.network.certs import ensure_leaves
from mirrordimensions.service.sandbox import SECRET_KEYS, open_model_routes

NOW = datetime.datetime(2026, 11, 30, tzinfo=datetime.UTC)
MODEL_HOST = "api.anthropic.com"
MANIFEST = Manifest.model_validate(
    {
        "version": 1,
        "name": "northfield-ops",
        "company": {
            "name": "Northfield Logistics",
            "domain": "northfield-logistics.com",
            "seed": 48213,
        },
        "apps": [{"id": "code", "product": "gitea", "hostname": "git.northfield-logistics.com"}],
        "models": [
            {
                "name": "primary",
                "provider": "anthropic",
                "host": MODEL_HOST,
                "credential": {"from_env": "ANTHROPIC_API_KEY"},
            },
            {
                "name": "own",
                "provider": "self-hosted",
                "host": "llm.northfield-logistics.com",
                "upstream": "10.20.30.40:8000",
            },
        ],
    }
)
ENV = {"ANTHROPIC_API_KEY": "sk-ant-real-0000"}


def _certificate(
    name: str = "Northfield Network Security",
    authority: bool = True,
    days: int = 3650,
    constraints: bool = True,
) -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    start = NOW - datetime.timedelta(days=30)
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(start + datetime.timedelta(days=days))
    )
    if constraints:
        builder = builder.add_extension(
            x509.BasicConstraints(ca=authority, path_length=None), critical=True
        )
    cert = builder.sign(key, hashes.SHA256())
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def _file(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "root.pem"
    path.write_text(text, encoding="utf-8")
    return path


def _refused(file: Path, trusts: outbound.Trusts) -> MirrorError:
    with pytest.raises(MirrorError) as caught:
        outbound.read_root(file, trusts, NOW)
    return caught.value


def test_a_root_this_computer_trusts_is_read_with_what_to_check_it_by(tmp_path: Path) -> None:
    pem = _certificate()
    asked: list[str] = []

    def trusts(text: str) -> bool:
        asked.append(text)
        return True

    root = outbound.read_root(_file(tmp_path, "notes above\n" + pem), trusts, NOW)
    assert root.subject == "CN=Northfield Network Security"
    assert len(root.fingerprint.split(":")) == 32 and root.fingerprint == root.fingerprint.upper()
    assert root.expires == "2036-10-28"
    # The computer is asked about the certificate itself, and that same one is kept.
    assert trust.certificates_in(asked[0]) == trust.certificates_in(pem)
    assert trust.certificates_in(root.pem) == trust.certificates_in(pem)


def test_a_root_this_computer_does_not_trust_is_refused(tmp_path: Path) -> None:
    said = _refused(_file(tmp_path, _certificate()), lambda _pem: False)
    assert said.what.startswith("This computer does not trust")
    assert "do not use it" in said.fix
    unknown = _refused(_file(tmp_path, _certificate()), lambda _pem: None)
    assert unknown.what.startswith("Cannot ask this computer")


def test_only_one_current_authority_certificate_is_accepted(tmp_path: Path) -> None:
    def yes(_pem: str) -> bool:
        return True

    two = _refused(_file(tmp_path, _certificate() + _certificate("Another")), yes)
    assert "holds 2 certificates" in two.what
    none = _refused(_file(tmp_path, "not a certificate"), yes)
    assert "holds 0 certificates" in none.what
    server = _refused(_file(tmp_path, _certificate("proxy.internal", authority=False)), yes)
    assert "not a certificate authority's" in server.what
    old = _refused(_file(tmp_path, _certificate(days=10)), yes)
    assert "expired on" in old.what
    with pytest.raises(MirrorError, match="Cannot read"):
        outbound.read_root(tmp_path / "missing.pem", yes, NOW)
    # A root from before the extension existed has none; it signs itself.
    assert outbound.read_root(_file(tmp_path, _certificate(constraints=False)), yes, NOW)


def test_a_proxy_is_stored_as_host_and_port_and_never_with_a_sign_in() -> None:
    assert outbound.read_proxy("proxy.northfield.internal:8080") == "proxy.northfield.internal:8080"
    assert outbound.read_proxy("http://10.1.2.3:3128/") == "10.1.2.3:3128"
    with pytest.raises(MirrorError, match="name or password") as caught:
        outbound.read_proxy("http://dana:pw@proxy.northfield.internal:8080")
    assert outbound.SIGN_IN_ENV in caught.value.fix
    for wrong in ("proxy.northfield.internal", "https://proxy.northfield.internal:8443", ":8080"):
        with pytest.raises(MirrorError):
            outbound.read_proxy(wrong)
    assert outbound.sign_in({}) is None
    assert (
        outbound.sign_in({outbound.SIGN_IN_ENV: " dana.okafor:pw-9431 "}) == "dana.okafor:pw-9431"
    )
    with pytest.raises(MirrorError, match="name:password"):
        outbound.sign_in({outbound.SIGN_IN_ENV: "dana.okafor"})


def test_the_setting_is_kept_for_this_computer_and_can_be_removed(tmp_path: Path) -> None:
    file = tmp_path / "kept" / outbound.FILE
    assert outbound.load(file) == outbound.Outbound() and outbound.load(file).summary == []
    root = outbound.read_root(_file(tmp_path, _certificate()), lambda _pem: True, NOW)
    outbound.save(outbound.Outbound(root=root, proxy="10.1.2.3:3128"), file)
    again = outbound.load(file)
    assert again.root == root and again.proxy == "10.1.2.3:3128"
    assert again.summary == ["certificate", "proxy"]
    if sys.platform != "win32":
        assert file.stat().st_mode & 0o077 == 0
    assert outbound.clear(file) and not outbound.clear(file)
    file.write_text("{not json", encoding="utf-8")
    with pytest.raises(MirrorError, match="cannot be read"):
        outbound.load(file)


def _company(
    tmp_path: Path, proxy: str | None = "proxy.northfield.internal:8080"
) -> outbound.Outbound:
    root = outbound.read_root(_file(tmp_path, _certificate()), lambda _pem: True, NOW)
    return outbound.Outbound(root=root, proxy=proxy)


def _resolver(known: dict[str, str]) -> tuple[Any, list[str]]:
    asked: list[str] = []

    def resolve(host: str, _port: int) -> str:
        asked.append(host)
        if host not in known:
            raise MirrorError(f"Cannot look up {host}.", "no such name", "Check the name.")
        return known[host]

    return resolve, asked


def test_through_a_proxy_the_firewall_holds_the_proxy_s_one_address(tmp_path: Path) -> None:
    plan = sandbox.plan_from(MANIFEST)
    resolve, asked = _resolver({"proxy.northfield.internal": "10.9.8.7"})
    env = ENV | {outbound.SIGN_IN_ENV: "dana.okafor:pw-9431"}
    entries = open_model_routes(plan, env, resolve, _company(tmp_path))
    # The model's host is never looked up here: on such a network this computer often
    # cannot, and the proxy does it. The company's own model server is reached directly.
    assert asked == ["proxy.northfield.internal"]
    assert sorted(entries) == [
        (plan.addr.gw_uplink, "10.20.30.40", 8000),
        (plan.addr.gw_uplink, "10.9.8.7", 8080),
    ]
    config = json.loads(sandbox.routes_json(plan, []))
    cloud, own = config["routes"][MODEL_HOST], config["routes"]["llm.northfield-logistics.com"]
    assert cloud["upstream"] == f"https://{MODEL_HOST}:443" and cloud["via"] == "10.9.8.7:8080"
    assert own["upstream"] == "http://10.20.30.40:8000" and "via" not in own
    assert config["outbound"] == {
        "root": sandbox.OUTBOUND_ROOT_PATH,
        "proxy_sign_in": "dana.okafor:pw-9431",
    }
    # The sign-in is redacted from captures in every form it travels in.
    sent = base64.b64encode(b"dana.okafor:pw-9431").decode()
    assert {"dana.okafor:pw-9431", "pw-9431", sent, "sk-ant-real-0000"} <= set(config["secrets"])


def test_with_only_a_root_each_route_keeps_its_one_looked_up_address(tmp_path: Path) -> None:
    plan = sandbox.plan_from(MANIFEST)
    resolve, asked = _resolver({MODEL_HOST: "203.0.113.20"})
    env = ENV | {outbound.SIGN_IN_ENV: "dana.okafor:pw-9431"}
    entries = open_model_routes(plan, env, resolve, _company(tmp_path, proxy=None))
    assert asked == [MODEL_HOST]
    assert (plan.addr.gw_uplink, "203.0.113.20", 443) in entries
    config = json.loads(sandbox.routes_json(plan, []))
    assert config["routes"][MODEL_HOST]["upstream"] == "https://203.0.113.20:443"
    # No proxy, so no sign-in is read or handed over.
    assert config["outbound"] == {"root": sandbox.OUTBOUND_ROOT_PATH}


def test_without_a_company_network_nothing_changes(tmp_path: Path) -> None:
    plan = sandbox.plan_from(MANIFEST)
    resolve, _asked = _resolver({MODEL_HOST: "203.0.113.20"})
    open_model_routes(plan, ENV, resolve)  # reads the (empty) setting of this test
    config = json.loads(sandbox.routes_json(plan, []))
    assert "outbound" not in config and "via" not in config["routes"][MODEL_HOST]
    assert plan.outbound_root == b"" and plan.proxy_sign_in is None
    # Setting one and removing it again leaves a plan as it was.
    open_model_routes(
        plan, ENV, _resolver({"proxy.northfield.internal": "10.9.8.7"})[0], _company(tmp_path)
    )
    open_model_routes(plan, ENV, resolve, outbound.Outbound())
    assert json.loads(sandbox.routes_json(plan, [])) == config


def test_a_proxy_on_this_computer_is_refused(tmp_path: Path) -> None:
    # Nothing in the sandbox has a route to the host, so such a proxy could never answer.
    for address in ("127.0.0.1", "192.168.5.2", "169.254.10.10"):
        plan = sandbox.plan_from(MANIFEST)
        with pytest.raises(MirrorError, match="where the gateway cannot go"):
            open_model_routes(plan, ENV, _resolver({})[0], _company(tmp_path, f"{address}:9000"))
    plan = sandbox.plan_from(MANIFEST)
    with pytest.raises(MirrorError, match="Cannot look up the company proxy") as caught:
        open_model_routes(plan, ENV, _resolver({})[0], _company(tmp_path))
    assert "--off" in caught.value.fix
    assert outbound.reachable_from_gateway("10.9.8.7")


def test_only_the_gateway_is_given_the_root_and_the_sign_in(tmp_path: Path) -> None:
    plan = sandbox.plan_from(MANIFEST)
    company = _company(tmp_path)
    env = ENV | {outbound.SIGN_IN_ENV: "dana.okafor:pw-9431"}
    open_model_routes(plan, env, _resolver({"proxy.northfield.internal": "10.9.8.7"})[0], company)
    create_root_ca(tmp_path / "ca", "Northfield Logistics", 48213)
    leaves = ensure_leaves(tmp_path / "ca", tmp_path / "certs", plan.tls_names, 48213)
    assert company.root is not None
    root = company.root.pem.encode()
    holders: list[str] = []
    secrets = {f"{a.id}:{key}": "generated-for-the-twin" for a in plan.apps for key in SECRET_KEYS}
    for spec in sandbox.specs(plan, leaves, [], secrets):
        held = b"\n".join(content for content, _mode in spec.files.values())
        said = " ".join([*(spec.command or []), *spec.env.values()]).encode()
        if root in held or b"pw-9431" in held + said or b"10.9.8.7" in held + said:
            holders.append(spec.name)
    assert holders == [sandbox.GATEWAY_NAME]


class _Docker:
    def __init__(self, routes: bytes | None, log: str = "") -> None:
        self.routes, self.log = routes, log

    def read_file(self, _name: str, _path: str) -> bytes | None:
        return self.routes

    def logs(self, _name: str, tail: int | None = None) -> str:
        return self.log


def test_a_result_says_what_stood_between_the_gateway_and_the_model(tmp_path: Path) -> None:
    plan = sandbox.plan_from(MANIFEST)
    resolve, _ = _resolver({"proxy.northfield.internal": "10.9.8.7", MODEL_HOST: "203.0.113.20"})
    open_model_routes(plan, ENV, resolve, _company(tmp_path))
    both: Any = _Docker(sandbox.routes_json(plan, []))
    assert sandbox.outbound_in_use(both) == ["certificate", "proxy"]
    open_model_routes(plan, ENV, resolve, outbound.Outbound())
    plain: Any = _Docker(sandbox.routes_json(plan, []))
    assert sandbox.outbound_in_use(plain) == []
    down: Any = _Docker(None)
    assert sandbox.outbound_in_use(down) == []
    platform = Platform(host_os="macos", host_os_version="26", host_arch="arm64")
    assert platform.company_network == []
    platform.company_network = ["certificate", "proxy"]
    assert Platform.model_validate(platform.model_dump()).company_network == [
        "certificate",
        "proxy",
    ]


def test_a_failed_model_call_is_explained_to_the_operator(tmp_path: Path) -> None:
    def event(host: str, error: str | None) -> str:
        data = {"host": host, "status": None if error else 200, "error": error}
        return json.dumps({"type": "http.exchange", "data": data})

    log = "\n".join(
        [
            event(MODEL_HOST, "Certificate verify failed: unable to get local issuer certificate"),
            "a line that is not an event",
            event("git.northfield-logistics.com", None),
        ]
    )
    docker: Any = _Docker(None, log)
    error = sandbox.last_model_error(docker, MODEL_HOST)
    assert error.startswith("Certificate verify failed")
    recovered: Any = _Docker(None, log + "\n" + event(MODEL_HOST, None))
    assert sandbox.last_model_error(recovered, MODEL_HOST) == ""
    why, fix = outbound.explain(error, outbound.Outbound())
    assert "replaces certificates" in why and "--detect --host" in fix
    why, fix = outbound.explain(error, _company(tmp_path))
    assert "CN=Northfield Network Security" in why and "--detect --host" in fix
    refused = "Upstream proxy 10.9.8.7:8080 refused HTTP CONNECT request: 407 Proxy Authentication Required"
    why, fix = outbound.explain(refused, _company(tmp_path))
    assert "sign-in" in why and outbound.SIGN_IN_ENV in fix
    blocked = "Upstream proxy 10.9.8.7:8080 refused HTTP CONNECT request: 403 Forbidden"
    assert "403 Forbidden" in outbound.explain(blocked, _company(tmp_path))[0]
    why, fix = outbound.explain("timed out", _company(tmp_path))
    assert why == "no answer through the company proxy proxy.northfield.internal:8080"
    assert "--off" in fix
    assert "mirror engine network" in outbound.explain("timed out", outbound.Outbound())[1]


def test_the_network_check_points_to_the_setting_when_certificates_are_replaced() -> None:
    finding = netcheck.Finding(
        host="github.com",
        what="Lima",
        where="this computer",
        outcome="inspected",
        detail="signed by Northfield Network Security",
        trusted=True,
    )
    said = netcheck.advice([finding], "")
    assert any("mirror engine company-network --detect" in line for line in said)


def test_the_command_shows_sets_and_removes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_company_network: Path
) -> None:
    run = CliRunner()
    pem = _file(tmp_path, _certificate())
    shown = run.invoke(app, ["--no-color", "engine", "company-network"])
    assert shown.exit_code == 0 and "straight to the provider" in shown.output
    monkeypatch.setattr(trust, "system_trusts", lambda _pem: False)
    refused = run.invoke(app, ["--no-color", "engine", "company-network", "--ca-file", str(pem)])
    assert refused.exit_code != 0 and not no_company_network.exists()
    monkeypatch.setattr(trust, "system_trusts", lambda _pem: True)
    declined = run.invoke(
        app, ["--no-color", "engine", "company-network", "--ca-file", str(pem)], input="n\n"
    )
    assert declined.exit_code == 1 and not no_company_network.exists()
    assert "CN=Northfield Network Security" in declined.output and "SHA-256" in declined.output
    done = run.invoke(
        app,
        [
            "--no-color",
            "engine",
            "company-network",
            "--ca-file",
            str(pem),
            "--proxy",
            "10.1.2.3:3128",
        ],
        input="y\n",
    )
    assert done.exit_code == 0 and outbound.load().proxy == "10.1.2.3:3128"
    assert outbound.SIGN_IN_ENV in done.output
    document = run.invoke(app, ["--json", "engine", "company-network"])
    told = json.loads(document.output)
    assert told["proxy"] == "10.1.2.3:3128" and "pem" not in told["roots"][0]
    both = run.invoke(app, ["engine", "company-network", "--off", "--proxy", "10.1.2.3:3128"])
    assert both.exit_code != 0 and outbound.load().proxy == "10.1.2.3:3128"
    assert run.invoke(app, ["engine", "company-network", "--off"]).exit_code == 0
    assert outbound.load() == outbound.Outbound()


def test_certificates_are_found_in_a_bundle(tmp_path: Path) -> None:
    ours, theirs = _certificate(), _certificate("Another Root")
    bundle = tmp_path / "bundle.crt"
    bundle.write_text("# roots\n" + theirs + "\nbroken\n" + ours, encoding="utf-8")
    (der,) = trust.certificates_in(ours)
    assert len(trust.certificates_in(bundle.read_text(encoding="utf-8"))) == 2
    assert trust.in_bundles(der, [tmp_path / "missing.crt", bundle]) is True
    (other,) = trust.certificates_in(_certificate("A Third"))
    assert trust.in_bundles(other, [bundle]) is False
    assert trust.in_bundles(der, [tmp_path / "missing.crt"]) is None
    assert trust.system_trusts(ours + theirs) is False  # one certificate at a time


def test_this_computer_s_own_store_is_asked() -> None:
    # A certificate made a moment ago is in no trust store.
    assert trust.system_trusts(_certificate("Made For This Test")) is False


@pytest.mark.skipif(sys.platform != "darwin", reason="reads a root from the macOS keychain")
def test_a_root_macos_ships_is_trusted() -> None:
    done = subprocess.run(
        [
            "/usr/bin/security",
            "find-certificate",
            "-c",
            "ISRG Root X1",
            "-p",
            "/System/Library/Keychains/SystemRootCertificates.keychain",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert trust.system_trusts(done.stdout) is True


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads the Linux bundle")
def test_a_root_in_the_linux_bundle_is_trusted() -> None:
    bundle = next(Path(p) for p in trust.LINUX_BUNDLES if Path(p).is_file())
    first = trust.certificates_in(bundle.read_text(encoding="utf-8", errors="replace"))[0]
    body = base64.encodebytes(first).decode()
    pem = f"-----BEGIN CERTIFICATE-----\n{body}-----END CERTIFICATE-----\n"
    assert trust.system_trusts(pem) is True


# -- the engine's own trust store (decision 0032, as amended) ---------------------------


def test_the_engine_s_provisioning_carries_the_root_and_no_sign_in(
    tmp_path: Path, no_company_network: Path
) -> None:
    script = files("mirrordimensions.engine.provision").joinpath("provision.sh").read_text("utf-8")
    assert script.count(outbound.ROOT_SLOT) == 1
    # Before any download, so the first one already finds the root.
    assert script.index(outbound.ROOT_SLOT) < script.index("apt-get update")
    company = _company(tmp_path)
    assert company.root is not None
    filled = outbound.for_engine(script, company)
    held = base64.b64encode(company.root.pem.encode()).decode()
    assert f'COMPANY_ROOT_B64="{held}"' in filled and outbound.ROOT_SLOT not in filled
    # The proxy and its sign-in stay with the gateway.
    assert "proxy.northfield.internal" not in filled and "PROXY" not in filled
    assert 'COMPANY_ROOT_B64=""' in outbound.for_engine(script, outbound.Outbound())
    # With none set on this computer, the engine is told there is none: one set before goes.
    assert 'COMPANY_ROOT_B64=""' in outbound.for_engine(script)
    outbound.save(company)
    assert held in outbound.for_engine(script)
    assert held in lima.render_config(Resources(cpus=2, memory_gb=4, disk_gb=20), "aarch64", "vz")
    assert held in wsl.provision_script()


def test_the_root_goes_into_the_engine_s_trust_store_and_out_again(tmp_path: Path) -> None:
    # The part of the script that handles the root, run here against a folder.
    script = files("mirrordimensions.engine.provision").joinpath("provision.sh").read_text("utf-8")
    start = script.index("COMPANY_ROOT_B64=")
    part = script[start : script.index("if [ ! -f", start)]
    if shutil.which("bash") is None or sys.platform == "win32":
        pytest.skip("needs bash")
    company = _company(tmp_path)
    assert company.root is not None
    state, store, calls = tmp_path / "state", tmp_path / "store", tmp_path / "calls"
    state.mkdir()

    def run(setting: outbound.Outbound) -> str:
        body = outbound.for_engine(part, setting).replace(
            "ROOT_STORE=/usr/local/share/ca-certificates", f'ROOT_STORE="{store}"'
        )
        prelude = (
            f'set -eu\nSTATE="{state}"\nupdate-ca-certificates() {{ echo run >> "{calls}"; }}\n'
        )
        done = subprocess.run(
            ["bash", "-c", prelude + body + '\necho "changed=$ROOT_CHANGED"'],
            capture_output=True,
            text=True,
            check=True,
        )
        return done.stdout.strip()

    def stored() -> list[bytes]:
        found = sorted(store.glob("company-root*.crt")) if store.is_dir() else []
        return [der for file in found for der in trust.certificates_in(file.read_text())]

    assert run(outbound.Outbound()) == "changed=no" and stored() == []
    assert run(company) == "changed=yes"
    assert stored() == trust.certificates_in(company.root.pem)
    # Unchanged the next time: the trust store is not rebuilt, and Docker is not restarted.
    assert run(company) == "changed=no"
    # A second root (a company's internal one, beside the one its network re-signs with):
    # each goes into the store as a file of its own.
    second = outbound.read_root(
        _file(tmp_path, _certificate("Northfield Internal Root")), lambda _pem: True, NOW
    )
    both = company.model_copy(deep=True)
    assert both.add(second) and not both.add(second)
    assert run(both) == "changed=yes"
    assert len(list(store.glob("company-root*.crt"))) == 2
    assert stored() == trust.certificates_in(both.pem) and len(stored()) == 2
    # Back to one, then none: what is no longer given is taken out.
    assert run(company) == "changed=yes" and len(stored()) == 1
    assert run(outbound.Outbound()) == "changed=yes" and stored() == []
    assert calls.read_text().count("run") == 4


def test_a_root_that_does_not_match_is_said_to_be_the_wrong_one(tmp_path: Path) -> None:
    refused = netcheck.Finding(
        host="download.docker.com",
        what="Docker",
        where="the engine",
        outcome="inspected",
        detail="signed by Another Authority",
        trusted=False,
        seen_from="the engine",
    )
    assert netcheck.ways_past([refused])[0] == netcheck.GIVE_ROOT
    outbound.save(_company(tmp_path))
    ways = netcheck.ways_past([refused])
    assert "CN=Northfield Network Security" in ways[0] and "not signed by it" in ways[0]
    assert netcheck.GIVE_ROOT not in ways and len(ways) == 3


class _Recovering(lima.LimaEngine):
    """An engine whose saved provisioning fails at boot, as on a network it could not pass."""

    def __init__(self, root: Path, answers: bool) -> None:
        super().__init__(root)
        self.answers, self.status_now, self.applied = answers, "Stopped", 0

    def _instance(self) -> dict[str, Any] | None:
        return {"name": self.instance, "status": self.status_now}

    def _limactl(self, *args: str, timeout: float | None = None) -> Any:
        if args[0] == "start":
            self.status_now = "Running"
            return subprocess.CompletedProcess(args, 1, "", "did not receive the running status")
        return subprocess.CompletedProcess(args, 0 if self.answers else 255, "", "")

    def shell(self, *command: str, timeout: float = 120) -> Any:
        return self._limactl("shell", *command)

    def python(self, script: str, args: list[str], timeout: float = 180) -> str:
        return ""

    def _restrict_socket(self) -> None:
        return None

    def _reprovision_if_changed(self, on_step: Any = None) -> None:
        self.applied += 1

    def status(self) -> Any:
        return "status"


def test_a_start_whose_saved_provisioning_fails_still_applies_this_version_s(
    tmp_path: Path,
) -> None:
    # Setup stopped on a company network; the root was set; setup is run again. The VM
    # boots, its saved provisioning fails as before, and this version's is applied next.
    engine = _Recovering(tmp_path, answers=True)
    assert engine.start() == "status" and engine.applied == 1
    # A VM that does not answer at all is still an error.
    dead = _Recovering(tmp_path, answers=False)
    with pytest.raises(MirrorError):
        dead.start()
    assert dead.applied == 0


# -- finding the root without asking the person to --------------------------------------


def _signed(
    name: str, issuer: tuple[x509.Certificate, ec.EllipticCurvePrivateKey] | None, authority: bool
) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    start = NOW - datetime.timedelta(days=30)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer[0].subject if issuer else subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(start + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=authority, path_length=None), critical=True)
        .sign(issuer[1] if issuer else key, hashes.SHA256())
    )
    return cert, key


def _der(cert: x509.Certificate) -> bytes:
    return cert.public_bytes(serialization.Encoding.DER)


def test_the_company_s_root_is_found_from_the_chain_the_network_shows() -> None:
    root = _signed("Northfield Root CA", None, True)
    signing = _signed("Northfield Inspection CA", root, True)
    leaf = _signed("github.com", signing, False)
    public = _signed("A Public Root", None, True)
    # Another root with the same name as ours, made by someone else: its key did not sign.
    forged = _signed("Northfield Root CA", None, True)
    held = [
        trust.Held(_der(public[0]), False),
        trust.Held(_der(forged[0]), True),
        trust.Held(_der(root[0]), True),
    ]
    # The network sends its signing certificate with the leaf; the root is in the store.
    found = findroot.climb([leaf[0], signing[0]], held)
    assert found.subject == "CN=Northfield Root CA" and found.added
    assert trust.certificates_in(found.pem) == [_der(root[0])]
    assert found.chain == ["CN=github.com", "CN=Northfield Inspection CA"]
    # It sends only the leaf, and the store holds the signing certificate too.
    both = [*held, trust.Held(_der(signing[0]), True)]
    assert findroot.climb([leaf[0]], both).subject == "CN=Northfield Root CA"
    # It sends the root as well.
    assert findroot.climb([leaf[0], signing[0], root[0]], held).added


def test_a_network_that_replaces_nothing_ends_at_a_root_the_system_shipped() -> None:
    public = _signed("A Public Root", None, True)
    leaf = _signed("github.com", public, False)
    found = findroot.climb([leaf[0]], [trust.Held(_der(public[0]), False)])
    assert found.subject == "CN=A Public Root" and not found.added


def test_a_root_the_store_does_not_hold_is_not_made_up() -> None:
    root = _signed("Northfield Root CA", None, True)
    leaf = _signed("github.com", root, False)
    other = _signed("Somebody Else", None, True)
    with pytest.raises(MirrorError, match="no root for what the network showed") as caught:
        findroot.climb([leaf[0]], [trust.Held(_der(other[0]), True)])
    assert "CN=Northfield Root CA" in caught.value.why and "--ca-file" in caught.value.fix
    # A self-signed certificate the network shows is not trusted for having been shown.
    with pytest.raises(MirrorError):
        findroot.climb([leaf[0], root[0]], [trust.Held(_der(other[0]), True)])
    with pytest.raises(MirrorError, match="showed no certificate"):
        findroot.climb([], [])


def test_the_command_finds_the_root_and_still_asks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_company_network: Path
) -> None:
    run = CliRunner()
    pem = _certificate()
    company = findroot.Found(pem, "CN=Northfield Network Security", True, ["CN=github.com"])
    monkeypatch.setattr(findroot, "find", lambda _host=None: company)
    monkeypatch.setattr(trust, "system_trusts", lambda _pem: True)
    declined = run.invoke(app, ["--no-color", "engine", "company-network", "--detect"], input="n\n")
    assert declined.exit_code == 1 and not no_company_network.exists()
    assert "CN=Northfield Network Security" in declined.output and "SHA-256" in declined.output
    done = run.invoke(app, ["--no-color", "engine", "company-network", "--detect"], input="y\n")
    assert done.exit_code == 0
    saved = outbound.load().root
    assert saved is not None and trust.certificates_in(saved.pem) == trust.certificates_in(pem)
    # On a network that replaces nothing, nothing is set.
    outbound.clear()
    public = findroot.Found(pem, "CN=A Public Root", False, ["CN=github.com"])
    monkeypatch.setattr(findroot, "find", lambda _host=None: public)
    nothing = run.invoke(app, ["--no-color", "engine", "company-network", "--detect"])
    assert nothing.exit_code == 0 and "nothing to set" in nothing.output
    assert not no_company_network.exists()
    both = run.invoke(app, ["engine", "company-network", "--detect", "--ca-file", "x.pem"])
    assert both.exit_code != 0


def test_this_computer_s_trust_store_can_be_listed() -> None:
    held = trust.held_certificates()
    assert any(not item.added for item in held)


def test_a_company_with_two_roots_gives_both_everywhere(tmp_path: Path) -> None:
    # The root the network re-signs outside traffic with, and the one the company's own
    # model gateway is signed by.
    company = _company(tmp_path)
    internal = outbound.read_root(
        _file(tmp_path, _certificate("Northfield Internal Root")), lambda _pem: True, NOW
    )
    assert company.add(internal)
    assert [r.subject for r in company.roots] == [
        "CN=Northfield Network Security",
        "CN=Northfield Internal Root",
    ]
    assert len(trust.certificates_in(company.pem)) == 2
    assert company.summary == ["certificate", "proxy"]
    # Kept, read back, and counted once however often it is added.
    outbound.save(company)
    again = outbound.load()
    assert [r.fingerprint for r in again.roots] == [r.fingerprint for r in company.roots]
    assert not again.add(internal)
    # The gateway is handed both, and so is an agent's build.
    plan = sandbox.plan_from(MANIFEST)
    open_model_routes(plan, ENV, _resolver({"proxy.northfield.internal": "10.9.8.7"})[0], company)
    assert trust.certificates_in(plan.outbound_root.decode()) == trust.certificates_in(company.pem)
    # A setting written before there could be more than one still reads.
    old = {"root": company.root.model_dump() if company.root else None, "proxy": None}
    assert len(outbound.Outbound.model_validate(old).roots) == 1
    # And there is a limit to how many a computer holds.
    full = outbound.Outbound()
    for n in range(outbound.MAX_ROOTS):
        made = _file(tmp_path, _certificate(f"Root {n}"))
        assert full.add(outbound.read_root(made, lambda _pem: True, NOW))
    with pytest.raises(MirrorError, match="already holds"):
        full.add(internal)


def test_a_wrong_root_points_at_the_host_s_own(tmp_path: Path) -> None:
    error = "Certificate verify failed: unable to get local issuer certificate"
    why, fix = outbound.explain(error, _company(tmp_path))
    assert "CN=Northfield Network Security" in why
    assert "--detect --host" in fix and "mirror up" in fix
    assert "--detect --host" in outbound.explain(error, outbound.Outbound())[1]


def test_the_command_adds_a_second_root_for_a_named_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_company_network: Path
) -> None:
    run = CliRunner()
    first, second = _certificate(), _certificate("Northfield Internal Root")
    asked: list[str | None] = []

    def find(host: str | None = None) -> findroot.Found:
        asked.append(host)
        pem, name = (second, "Northfield Internal Root") if host != findroot.HOST else (first, "x")
        return findroot.Found(pem, f"CN={name}", True, ["CN=leaf"])

    monkeypatch.setattr(findroot, "find", find)
    monkeypatch.setattr(trust, "system_trusts", lambda _pem: True)
    command = ["--no-color", "engine", "company-network", "--detect"]
    assert run.invoke(app, command, input="y\n").exit_code == 0
    host = "models.northfield-logistics.com"
    added = run.invoke(app, [*command, "--host", host], input="y\n")
    assert added.exit_code == 0 and asked == [findroot.HOST, host]
    assert len(outbound.load().roots) == 2
    # The same one again changes nothing and does not ask.
    same = run.invoke(app, [*command, "--host", host])
    assert same.exit_code == 0 and "already set" in same.output
    assert len(outbound.load().roots) == 2
    shown = run.invoke(app, ["--no-color", "engine", "company-network"])
    assert shown.output.count("Certificate  ") == 2
    told = json.loads(run.invoke(app, ["--json", "engine", "company-network"]).output)
    assert len(told["roots"]) == 2 and all("pem" not in r for r in told["roots"])


def test_the_windows_stores_are_read_for_what_was_added() -> None:
    company, public = _certificate(), _certificate("Public Root")
    (one,), (two,) = trust.certificates_in(company), trust.certificates_in(public)
    line = lambda kind, der: f"{kind} {base64.b64encode(der).decode()}"  # noqa: E731
    listing = "\r\n".join(
        [
            line("added", one),
            line("shipped", two),
            line("added", two),  # the same root in another store, where it shipped
            "WARNING: something PowerShell said",
            "added not-base64!",
            "",
        ]
    )
    held = trust.parse_windows_listing(listing)
    assert held == [trust.Held(one, True), trust.Held(two, False)]
    # The script asks for certificate stores only, and changes nothing.
    assert "ReadOnly" in trust.WINDOWS_LISTING
    for word in ("Remove-", "Import-", "Set-", "New-", "Invoke-"):
        assert word not in trust.WINDOWS_LISTING


@pytest.mark.skipif(sys.platform != "win32", reason="lists the Windows certificate stores")
def test_windows_lists_its_roots() -> None:
    code, printed, complained = trust.windows_listing()
    assert code == 0 and printed.strip(), (code, printed[:300], complained[-900:])
    held = trust.held_certificates()
    assert len(held) > 10, (printed[:300], complained[-900:])
    assert any(not h.added for h in held)
    # Every one is a certificate that parses.
    for h in held[:20]:
        x509.load_der_x509_certificate(h.der)


def test_a_check_of_one_agent_does_not_ask_for_another_routes_key() -> None:
    """Seen in the portal: an agent on one route failed its check for the unset key of a
    route it never calls."""
    plan = sandbox.plan_from(MANIFEST)
    route = plan.models[0]
    resolve, _asked = _resolver({MODEL_HOST: "203.0.113.20"})
    with pytest.raises(MirrorError, match="which is unset"):
        open_model_routes(plan, {}, resolve, outbound.Outbound())
    with pytest.raises(MirrorError, match="which is unset"):
        open_model_routes(plan, {}, resolve, outbound.Outbound(), only={route.name})
    open_model_routes(plan, {}, resolve, outbound.Outbound(), only={"another-route"})


def test_a_build_does_not_ask_for_a_model_key(tmp_path: Path) -> None:
    """Building a world calls no model. A route whose key is unset is built without one,
    with its one upstream still the only way out; starting for a run still asks."""
    plan = sandbox.plan_from(MANIFEST)
    resolve, _asked = _resolver({MODEL_HOST: "203.0.113.20"})
    company = _company(tmp_path, proxy=None)
    with pytest.raises(MirrorError, match="which is unset"):
        open_model_routes(plan, {}, resolve, company)
    entries = open_model_routes(plan, {}, resolve, company, only=set())
    assert (plan.addr.gw_uplink, "203.0.113.20", 443) in entries
    assert not any(m.credential for m in plan.models)
    config = json.loads(sandbox.routes_json(plan, []))
    assert config["routes"][MODEL_HOST]["upstream"] == "https://203.0.113.20:443"


def test_the_network_stage_of_a_build_opens_routes_without_asking_for_keys(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from types import SimpleNamespace

    from mirrordimensions.service import sandbox as sandbox_svc
    from mirrordimensions.service import world as world_svc

    asked: list[bool] = []
    said: list[str] = []

    def routes(plan: Any, *, need_keys: bool = True) -> list[str]:
        asked.append(need_keys)
        return ["anthropic"]

    monkeypatch.setattr(sandbox_svc, "apply_model_routes", routes)
    sealed: list[Any] = []

    def seal(project: Any, docker: Any, plan: Any) -> list[str]:
        sealed.append(plan)
        return []

    monkeypatch.setattr(sandbox_svc, "seal_and_front", seal)
    monkeypatch.setattr(world_svc, "ensure_leaves", lambda *a, **k: {})  # pyright: ignore[reportUnknownLambdaType]
    monkeypatch.setattr(world_svc.sandbox, "up", lambda *a, **k: [])  # pyright: ignore[reportUnknownLambdaType]
    build = SimpleNamespace(
        fresh=False,
        docker=None,
        secrets={},
        state={},
        project=SimpleNamespace(state_dir=tmp_path),
        plan=SimpleNamespace(tls_names=[], seed=1),
        on_step=said.append,
    )
    world_svc._Run.network(build)  # pyright: ignore[reportPrivateUsage, reportArgumentType]
    assert asked == [False]
    # The engine's rules are set as `mirror up` sets them: the build's own checks test them.
    assert sealed == [build.plan]
    # And the person is told which route still wants its key before a run.
    assert any("without a key for the model route anthropic" in line for line in said)
