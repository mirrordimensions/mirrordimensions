# SPDX-License-Identifier: Apache-2.0
"""The network check tells a proxy, replaced certificates and a blocked host apart."""

from __future__ import annotations

import datetime
import hashlib
import re
import socket
import ssl
import subprocess
import sys
import threading
import urllib.error
from collections.abc import Callable, Iterator
from importlib.resources import files
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from ruamel.yaml import YAML

from mirrordimensions.agents import browser
from mirrordimensions.engine import lima, netcheck
from mirrordimensions.engine.base import Resources
from mirrordimensions.engine.netcheck import Finding, Need
from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos import tls
from mirrordimensions.service import engine as engine_service

HOST = "downloads.northfield-freight.com"
NEED = Need(host=HOST, what="packages", where="the engine")


def _name(org: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, org)])


def _certificates(folder: Path, bare: bool = False) -> tuple[Path, Path, Path]:
    """A company's own root and a certificate it issued for HOST: (root, cert, key).

    A bare root has no key usage extension, as many company roots do not."""
    now = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    later = now + datetime.timedelta(days=3650)
    root_key = ec.generate_private_key(ec.SECP256R1())
    usage = x509.KeyUsage(
        digital_signature=True,
        key_cert_sign=True,
        crl_sign=True,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        encipher_only=False,
        decipher_only=False,
    )
    builder = x509.CertificateBuilder()
    if not bare:
        builder = builder.add_extension(usage, critical=True)
    root = (
        builder.subject_name(_name("Northfield Network Security"))
        .issuer_name(_name("Northfield Network Security"))
        .public_key(root_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(later)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(root_key.public_key()), False)
        .sign(root_key, hashes.SHA256())
    )
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (
        x509.CertificateBuilder()
        .subject_name(_name("Northfield"))
        .issuer_name(root.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(later)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(root_key.public_key()), False
        )
        .sign(root_key, hashes.SHA256())
    )
    paths = (folder / "root.pem", folder / "cert.pem", folder / "key.pem")
    paths[0].write_bytes(root.public_bytes(serialization.Encoding.PEM))
    paths[1].write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    paths[2].write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return paths


def _serve(handle: Callable[[socket.socket], None]) -> Iterator[int]:
    """A server on this computer's loopback that hands each connection to `handle`."""
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(0.2)
    stop = threading.Event()

    def loop() -> None:
        while not stop.is_set():
            try:
                conn, _ = listener.accept()
            except OSError:
                continue
            threading.Thread(target=handle, args=(conn,), daemon=True).start()

    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    try:
        yield listener.getsockname()[1]
    finally:
        stop.set()
        thread.join()
        listener.close()


@pytest.fixture
def pki(tmp_path: Path) -> tuple[Path, Path, Path]:
    return _certificates(tmp_path)


def _tls(pki: tuple[Path, Path, Path]) -> Iterator[int]:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(pki[1], pki[2])

    def handle(conn: socket.socket) -> None:
        try:
            with context.wrap_socket(conn, server_side=True) as served:
                served.recv(1)
        except OSError:
            conn.close()

    yield from _serve(handle)


@pytest.fixture
def tls_port(pki: tuple[Path, Path, Path]) -> Iterator[int]:
    yield from _tls(pki)


@pytest.fixture
def bare_port(tmp_path: Path) -> Iterator[int]:
    (tmp_path / "bare").mkdir()
    yield from _tls(_certificates(tmp_path / "bare", bare=True))


@pytest.fixture
def closing_port() -> Iterator[int]:
    yield from _serve(lambda conn: conn.close())


def _to(port: int) -> netcheck.Dial:
    return lambda _host, _port, timeout: socket.create_connection(("127.0.0.1", port), timeout)


def test_a_host_with_a_certificate_this_computer_trusts_is_open(
    pki: tuple[Path, Path, Path], tls_port: int
) -> None:
    found = netcheck.probe(NEED, roots=str(pki[0]), dial=_to(tls_port))
    assert (found.outcome, found.via) == ("open", "")


def test_a_company_root_this_computer_trusts_but_python_finds_too_bare(
    tmp_path: Path, bare_port: int
) -> None:
    # The usual company network: its root is in the computer's trust store but has no key
    # usage extension. Python 3.13 refuses it by default; the mirror's downloads accept it.
    root = str(tmp_path / "bare" / "root.pem")
    found = netcheck.probe(NEED, roots=root, dial=_to(bare_port))
    assert (found.outcome, found.trusted) == ("inspected", True)
    assert found.detail == "signed by Northfield Network Security"
    with pytest.raises(ssl.SSLCertVerificationError, match="key usage"):
        tls.strict_context(root).wrap_socket(
            socket.create_connection(("127.0.0.1", bare_port)), server_hostname=HOST
        )
    with tls.outbound_context(root).wrap_socket(
        socket.create_connection(("127.0.0.1", bare_port)), server_hostname=HOST
    ) as accepted:
        assert accepted.version()


def test_a_replaced_certificate_is_named_by_who_signed_it(tls_port: int) -> None:
    # The public roots do not know the company's own root: this is what a TLS-inspecting
    # network looks like to a download.
    found = netcheck.probe(NEED, dial=_to(tls_port))
    assert (found.outcome, found.trusted) == ("inspected", False)
    assert found.detail == "signed by Northfield Network Security"


def test_a_connection_cut_during_the_greeting_is_cut(closing_port: int) -> None:
    found = netcheck.probe(NEED, dial=_to(closing_port))
    assert found.outcome == "cut" and "TLS greeting" in found.detail


def test_a_closed_port_a_silent_host_and_an_unknown_name() -> None:
    def refuse(_h: str, _p: int, _t: float) -> socket.socket:
        raise ConnectionRefusedError

    def silent(_h: str, _p: int, _t: float) -> socket.socket:
        raise TimeoutError

    def unknown(_h: str, _p: int, _t: float) -> socket.socket:
        raise socket.gaierror

    assert netcheck.probe(NEED, dial=refuse).outcome == "refused"
    assert netcheck.probe(NEED, dial=silent).outcome == "silent"
    assert netcheck.probe(NEED, dial=unknown).outcome == "no name"


def test_a_plain_port_is_only_connected_to(closing_port: int) -> None:
    need = Need(host=HOST, what="packages", where="the engine", port=80)
    assert netcheck.probe(need, dial=_to(closing_port)).outcome == "open"


def _proxy(target: int, seen: list[bytes], answer: bytes) -> Callable[[socket.socket], None]:
    def handle(conn: socket.socket) -> None:
        asked = b""
        while b"\r\n\r\n" not in asked:
            asked += conn.recv(4096)
        seen.append(asked)
        conn.sendall(answer)
        if b" 200 " not in answer:
            conn.close()
            return
        upstream = socket.create_connection(("127.0.0.1", target))

        def pump(a: socket.socket, b: socket.socket) -> None:
            try:
                while data := a.recv(4096):
                    b.sendall(data)
            except OSError:
                pass
            finally:
                b.close()

        threading.Thread(target=pump, args=(conn, upstream), daemon=True).start()
        pump(upstream, conn)

    return handle


def test_through_a_proxy_and_its_sign_in_is_never_shown(
    pki: tuple[Path, Path, Path], tls_port: int
) -> None:
    seen: list[bytes] = []
    ok = b"HTTP/1.1 200 Connection established\r\n\r\n"
    for port in _serve(_proxy(tls_port, seen, ok)):
        proxy = f"http://m.okafor:s3cret@127.0.0.1:{port}"
        found = netcheck.probe(NEED, proxy=proxy, roots=str(pki[0]))
        assert found.outcome == "open"
        assert found.via == f"127.0.0.1:{port}"
        assert "okafor" not in found.model_dump_json() and "s3cret" not in found.model_dump_json()
        assert seen[0].startswith(f"CONNECT {HOST}:443 HTTP/1.1".encode())
        assert b"Proxy-Authorization: Basic " in seen[0]


def test_a_proxy_that_wants_a_sign_in_or_does_not_answer(tls_port: int) -> None:
    seen: list[bytes] = []
    for port in _serve(
        _proxy(tls_port, seen, b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n")
    ):
        found = netcheck.probe(NEED, proxy=f"http://127.0.0.1:{port}")
        assert (found.outcome, found.detail) == ("proxy", "the proxy asks for a sign-in")
    with socket.create_server(("127.0.0.1", 0)) as gone:
        free = gone.getsockname()[1]
    found = netcheck.probe(NEED, proxy=f"http://127.0.0.1:{free}")
    assert found.outcome == "proxy" and "did not answer" in found.detail


def test_the_proxy_script_is_read_only_when_switched_on() -> None:
    on = (
        "<dictionary> {\n  HTTPEnable : 0\n  ProxyAutoConfigEnable : 1\n"
        "  ProxyAutoConfigURLString : http://wpad.northfield-freight.com/proxy.pac\n}\n"
    )
    assert netcheck.script_in(on) == "http://wpad.northfield-freight.com/proxy.pac"
    assert netcheck.script_in(on.replace("Enable : 1", "Enable : 0")) == ""
    assert netcheck.script_in("<dictionary> {\n}\n") == ""


def test_what_setup_needs_differs_by_computer() -> None:
    mac = {n.host: n for n in netcheck.needs("macos", "arm64")}
    assert mac["github.com"].where == "this computer"
    assert mac["ports.ubuntu.com"].port == 80 and "archive.ubuntu.com" not in mac
    windows = {n.host for n in netcheck.needs("windows", "x64")}
    assert {"releases.ubuntu.com"} <= windows and not {"github.com"} & windows
    assert {"archive.ubuntu.com", "security.ubuntu.com"} <= windows
    # Whatever the engine downloads from is the same on every computer.
    assert {"download.docker.com", "gvisor.dev", "registry-1.docker.io", "quay.io"} <= windows


def _finding(
    outcome: netcheck.Outcome, host: str = HOST, detail: str = "", via: str = ""
) -> Finding:
    return Finding(
        host=host, what="packages", where="the engine", outcome=outcome, detail=detail, via=via
    )


def test_the_advice_follows_what_was_found() -> None:
    clear = netcheck.advice([_finding("open")], "")
    assert len(clear) == 1 and clear[0].startswith("Every host answered")
    blocked = netcheck.advice([_finding("open"), _finding("cut", "gvisor.dev")], "")
    assert "gvisor.dev" in blocked[0] and "allow" in blocked[0] and len(blocked) == 1
    seen = _finding("inspected", detail="signed by Northfield")
    inspected = netcheck.advice([seen], "")
    assert "trusts them" in inspected[0] and "signed by Northfield" in inspected[0]
    assert "SSL_CERT_FILE" not in inspected[0] and "fetch container images" in inspected[0]
    # What the engine installs itself is what stops, and the ways past it are named.
    assert inspected[1].startswith("The engine installs packages itself")
    assert "mirror engine company-network --detect" in inspected[1]
    assert "mirror engine import" in inspected[1] and len(inspected) == 2
    # Once the root is set, the engine will trust what this computer does: nothing stops.
    given = netcheck.advice([seen.model_copy(update={"engine_trusts": True})], "")
    assert len(given) == 2 and "setup and model calls can pass" in given[1]
    unknown = netcheck.advice([seen.model_copy(update={"trusted": False})], "")
    assert "SSL_CERT_FILE" in unknown[0] and len(unknown) == 2
    assert "company-network" not in unknown[1] and "mirror engine import" in unknown[1]
    script = netcheck.advice([_finding("silent")], "http://wpad.northfield-freight.com/proxy.pac")
    assert "HTTPS_PROXY" in script[0]
    # A proxy script is not worth a word when everything answered without it.
    quiet = netcheck.advice([seen], "http://wpad.northfield-freight.com/proxy.pac")
    assert all("script" not in line for line in quiet)
    proxied = netcheck.advice([_finding("open", via="10.1.2.3:8080")], "http://x/proxy.pac")
    assert all("script" not in line for line in proxied) and "is not given" in proxied[0]


def test_a_report_is_clear_when_nothing_stops_setup() -> None:
    assert netcheck.NetworkReport(findings=[_finding("open")]).clear
    assert not netcheck.NetworkReport(findings=[_finding("open"), _finding("cut")]).clear
    # A proxy script alone stops nothing.
    assert netcheck.NetworkReport(findings=[_finding("open")], proxy_script="http://x").clear


def test_a_replaced_certificate_stops_only_what_the_engine_installs_itself() -> None:
    def seen(what: str, where: netcheck.Where, **more: object) -> Finding:
        made = Finding(
            host=HOST, what=what, where=where, outcome="inspected", detail="signed by Northfield"
        )
        return made.model_copy(update=more)

    # This computer trusts its company's root, so its own downloads work.
    assert seen("Lima", "this computer").effect == "works"
    # The engine does not have that root. Images can be fetched for it; packages cannot.
    assert seen(netcheck.IMAGES, "the engine").effect == "carried"
    assert seen("Docker", "the engine").effect == "blocked"
    assert (
        seen(netcheck.IMAGES, "the engine", seen_from="the engine", trusted=False).effect
        == "carried"
    )
    # A root this computer does not trust stops its own downloads too.
    assert seen("Lima", "this computer", trusted=False).effect == "blocked"
    assert seen(netcheck.IMAGES, "the engine", trusted=False).effect == "blocked"
    assert _finding("cut").effect == "blocked" and _finding("open").effect == "works"
    # With the company's root given to the engine, it trusts what this computer trusts.
    assert seen("Docker", "the engine", engine_trusts=True).effect == "works"
    assert seen(netcheck.IMAGES, "the engine", engine_trusts=True).effect == "works"
    assert seen("Docker", "the engine", engine_trusts=True, trusted=False).effect == "blocked"
    carried = netcheck.NetworkReport(
        findings=[seen("Lima", "this computer"), seen(netcheck.IMAGES, "the engine")]
    )
    assert carried.clear
    assert not netcheck.NetworkReport(
        findings=[*carried.findings, seen("Docker", "the engine")]
    ).clear


def test_a_failed_download_says_what_to_do(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def cut(*_args: object, **_kwargs: object) -> None:
        raise urllib.error.URLError("[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred")

    monkeypatch.setattr(lima.urllib.request, "urlopen", cut)
    with pytest.raises(MirrorError) as raised:
        lima.download("https://downloads.northfield-freight.com/a/lima.tar.gz", tmp_path / "l.tgz")
    assert raised.value.what == "Could not download l.tgz from downloads.northfield-freight.com."
    assert "UNEXPECTED_EOF" in raised.value.why
    assert "mirror engine network" in raised.value.fix
    assert list(tmp_path.iterdir()) == []


# -- from inside the engine, and files fetched by hand ---------------------------------


def _engine_python(script: str, args: list[str]) -> str:
    """Stand in for the engine's Python with this computer's."""
    done = subprocess.run(
        [sys.executable, "-", *args], input=script, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_the_engine_s_own_probe_tells_the_cases_apart(tls_port: int, closing_port: int) -> None:
    # The script the engine runs, run here against stand-in servers. The stand-in's
    # certificate is not one this Python trusts, as a company's is not one the engine does.
    with socket.create_server(("127.0.0.1", 0)) as gone:
        free = gone.getsockname()[1]
    printed = _engine_python(netcheck.ENGINE_PROBE, [f"localhost:{tls_port}", f"127.0.0.1:{free}"])
    rows = [line.split("\t") for line in printed.splitlines()]
    assert rows[0][:2] == ["localhost", "inspected"]
    assert rows[0][2] == "signed by Northfield Network Security"
    assert rows[1][:2] == ["127.0.0.1", "refused"]
    cut = _engine_python(netcheck.ENGINE_PROBE, [f"localhost:{closing_port}"]).split("\t")
    assert cut[1] == "cut" and "TLS greeting" in cut[2]


def test_what_the_engine_printed_becomes_findings() -> None:
    asked: list[list[str]] = []

    def engine(_script: str, args: list[str]) -> str:
        asked.append(args)
        return (
            "download.docker.com\tinspected\tsigned by Northfield Network Security\n"
            "ports.ubuntu.com\topen\t\n"
            "gvisor.dev\tsilent\tno answer in 10 seconds\n"
            "not-asked.northfield-freight.com\topen\t\n"
            "quay.io\tsomething else\t\n"
        )

    found = netcheck.from_engine(engine, "macos", "arm64")
    places = set(asked[0])
    assert {"ports.ubuntu.com:80", "download.docker.com:443"} <= places
    assert all(":" in item for item in places) and "github.com:443" not in places
    assert [(f.host, f.outcome) for f in found] == [
        ("download.docker.com", "inspected"),
        ("ports.ubuntu.com", "open"),
        ("gvisor.dev", "silent"),
    ]
    assert all(f.seen_from == "the engine" for f in found) and not found[0].trusted
    said = netcheck.engine_advice(found)
    assert "(signed by Northfield Network Security)" in said[0]
    assert said[0].partition(" for: ")[2].split(". ")[0] == "download.docker.com"
    assert "gvisor.dev (silent)" in said[1]
    # The way that needs least comes first: the root this computer already trusts.
    assert said[2] == netcheck.GIVE_ROOT and "company-network --detect" in said[2]
    assert "hotspot" in said[3] and "mirror engine fetch" in said[3]
    assert netcheck.ways_past(found) == said[2:]
    assert netcheck.engine_advice(found[1:2]) == [] and netcheck.ways_past(found[1:2]) == []
    # Blocked outright, with no certificate replaced: a root would not help, so it is not offered.
    assert netcheck.GIVE_ROOT not in netcheck.ways_past(found[2:])
    # Once the engine has been asked, the report says what it met, not what is likely.
    whole = netcheck.advice([_finding("inspected", detail="signed by Northfield"), *found], "")
    assert not any("is likely to fail" in line for line in whole)
    assert any("From inside the engine" in line for line in whole)


def test_a_file_fetched_by_hand_is_used_if_it_matches(tmp_path: Path) -> None:
    dest = tmp_path / "lima.tar.gz"
    dest.write_bytes(b"the pinned file")
    digest = hashlib.sha256(b"the pinned file").hexdigest()

    def never(_url: str, _dest: Path) -> None:
        raise AssertionError("a file that matches is not downloaded again")

    url = "https://downloads.northfield-freight.com/lima.tar.gz"
    assert lima.obtain(url, digest, dest, "Lima", fetch=never) is False
    # A wrong file is replaced by a download, and a download that is still wrong is
    # removed and refused, with the way to fetch it by hand.
    dest.write_bytes(b"something else")
    said: list[str] = []
    fetched = lima.obtain(
        url,
        digest,
        dest,
        "Lima",
        said.append,
        fetch=lambda _u, d: d.write_bytes(b"the pinned file"),
    )
    assert fetched is True and said == ["Downloading Lima"]
    dest.unlink()
    with pytest.raises(MirrorError) as raised:
        lima.obtain(url, digest, dest, "Lima", fetch=lambda _u, d: d.write_bytes(b"rewritten"))
    assert "checksum" in raised.value.what and not dest.exists()
    assert url in raised.value.fix and str(dest) in raised.value.fix


def test_a_failed_download_offers_three_ways_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cut(*_args: object, **_kwargs: object) -> None:
        raise urllib.error.URLError("certificate verify failed")

    monkeypatch.setattr(lima.urllib.request, "urlopen", cut)
    url = "https://downloads.northfield-freight.com/a/image.img"
    with pytest.raises(MirrorError) as raised:
        lima.download(url, tmp_path / "image.img")
    fix = raised.value.fix
    assert "mirror engine network" in fix and "hotspot" in fix
    assert f"open {url} in a browser" in fix and str(tmp_path / "image.img") in fix


class _Engine(lima.LimaEngine):
    """An engine whose guest answers as told."""

    def __init__(self, root: Path, stage: str, printed: str) -> None:
        super().__init__(root)
        self.stage, self.printed = stage, printed

    def shell(self, *command: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(command), 0, self.stage + "\n", "")

    def python(self, script: str, args: list[str], timeout: float = 180) -> str:
        return self.printed


def test_a_failed_step_in_the_engine_is_explained_by_its_network(tmp_path: Path) -> None:
    blocked = "download.docker.com\tinspected\tsigned by Northfield Network Security\n"
    error = lima.LimaEngine._provision_error(_Engine(tmp_path, "docker", blocked), "curl: (60)")  # pyright: ignore[reportPrivateUsage]
    assert error.what == "The engine could not download Docker's signing key."
    assert "Northfield Network Security" in error.why
    assert "hotspot" in error.fix and "restricted-networks.md" in error.fix
    # A step that failed for another reason keeps its own output and says which step.
    other = lima.LimaEngine._provision_error(  # pyright: ignore[reportPrivateUsage]
        _Engine(tmp_path, "install", "download.docker.com\topen\t\n"), "dpkg: error"
    )
    assert "did not finish" in other.what
    assert "Docker and gVisor" in other.why and "dpkg: error" in other.why
    # No step recorded: the VM itself did not come up.
    none = lima.LimaEngine._provision_error(_Engine(tmp_path, "", ""), "vz: not permitted")  # pyright: ignore[reportPrivateUsage]
    assert none.what == "The engine VM did not start." and "vz: not permitted" in none.why


def test_provisioning_names_each_step_that_downloads() -> None:
    script = files("mirrordimensions.engine.provision").joinpath("provision.sh").read_text("utf-8")
    named = re.findall(r"^\s*STAGE=(\w+)$", script, re.MULTILINE)
    assert named == ["start", "packages", "docker", "gvisor", "install", "configure"]
    assert set(named) - {"start", "configure"} <= set(lima.STAGES)
    assert (
        f"FAILED={lima.FAILED_MARKER}" in script
        and 'trap \'echo "$STAGE" > "$FAILED"\' ERR' in script
    )
    config = files("mirrordimensions.engine.provision").joinpath("lima.yaml").read_text("utf-8")
    assert f"test -f {lima.FAILED_MARKER}" in config


def test_the_engine_s_linux_can_be_a_file_on_this_computer(tmp_path: Path) -> None:
    image = tmp_path / "ubuntu.img"
    text = lima.render_config(
        Resources(cpus=2, memory_gb=4, disk_gb=20), "aarch64", "vz", image=image
    )
    loaded = YAML(typ="safe").load(text)  # pyright: ignore[reportUnknownMemberType]
    assert loaded["images"] == [
        {"location": str(image), "arch": "aarch64", "digest": lima.pins.GUEST_IMAGES["aarch64"][1]}
    ]


def test_every_image_a_first_world_runs_is_listed_once() -> None:
    wanted = engine_service.world_images()
    assert len(wanted) == len(set(wanted))
    names = {image.split("@")[0] for image, _platform in wanted}
    assert {"gitea/gitea:28.4.0-rootless", "postgres:17-alpine", "coredns/coredns:1.15.0"} <= names
    assert ("alpine:3.22", "linux/amd64") in wanted
    # Everything but the engine check's own probe is pinned by digest.
    assert all("@sha256:" in image for image, _platform in wanted if image != "alpine:3.22")
    assert browser.dockerfile(b"pem")["Dockerfile"].decode().startswith(browser._BASE_STEPS)  # pyright: ignore[reportPrivateUsage]


def test_a_proxy_script_is_read_for_the_proxies_it_names_and_never_run() -> None:
    script = """
    function FindProxyForURL(url, host) {
      if (isPlainHostName(host)) return "DIRECT";
      if (shExpMatch(host, "*.northfield-logistics.com")) return "DIRECT";
      if (dnsDomainIs(host, ".example-partner.com")) return "PROXY edge-b.northfield.internal:9443";
      return "PROXY edge-a.northfield.internal:8080; PROXY edge-b.northfield.internal:9443; DIRECT";
    }
    """
    assert netcheck.proxies_named(script) == [
        "edge-b.northfield.internal:9443",
        "edge-a.northfield.internal:8080",
    ]
    assert netcheck.proxies_named("function FindProxyForURL() { return 'DIRECT'; }") == []
    assert netcheck.fetch_script("file:///etc/passwd") == ""  # web addresses only
    stopped = [_finding("silent")]
    said = netcheck.advice(
        stopped, "http://wpad.northfield.internal/proxy.pac", ["a.internal:8080"]
    )
    assert "read, not run" in said[1] and "--proxy a.internal:8080" in said[1]
    assert "HTTPS_PROXY=http://a.internal:8080" in said[1]
    # Nothing is said about the script when every host answered without it.
    assert all(
        "script" not in line for line in netcheck.advice([_finding("open")], "http://x", ["a:80"])
    )
