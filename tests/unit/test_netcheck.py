# SPDX-License-Identifier: Apache-2.0
"""The network check tells a proxy, replaced certificates and a blocked host apart."""

from __future__ import annotations

import datetime
import socket
import ssl
import threading
import urllib.error
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from mirrordimensions.engine import lima, netcheck
from mirrordimensions.engine.netcheck import Finding, Need
from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos import tls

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
    assert "SSL_CERT_FILE" not in inspected[0] and "does not yet" in inspected[1]
    unknown = netcheck.advice([seen.model_copy(update={"trusted": False})], "")
    assert "SSL_CERT_FILE" in unknown[0] and "does not yet" in unknown[1]
    script = netcheck.advice([_finding("silent")], "http://wpad.northfield-freight.com/proxy.pac")
    assert "HTTPS_PROXY" in script[0]
    proxied = netcheck.advice([_finding("open", via="10.1.2.3:8080")], "http://x/proxy.pac")
    assert all("script" not in line for line in proxied) and "does not yet" in proxied[0]


def test_a_report_is_clear_only_when_everything_is_open() -> None:
    assert netcheck.NetworkReport(findings=[_finding("open")]).clear
    assert not netcheck.NetworkReport(findings=[_finding("open"), _finding("cut")]).clear
    assert not netcheck.NetworkReport(findings=[_finding("open")], proxy_script="http://x").clear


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
