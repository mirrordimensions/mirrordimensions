# SPDX-License-Identifier: Apache-2.0
"""What this computer's network lets engine setup download.

Setup fetches from a fixed list of hosts: some from this computer, the rest from inside
the engine VM. A company network can stand in the way in three ways: a proxy that must be
used, a device that replaces certificates with the company's own, or a host that is simply
blocked. This module looks at each host from this computer and says which it met.

It looks and reports. It changes nothing, sends nothing but a TLS greeting, and reads no
page.
"""

from __future__ import annotations

import base64
import re
import socket
import ssl
import subprocess
import urllib.request
from collections.abc import Callable
from typing import Literal
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.x509.oid import NameOID
from pydantic import BaseModel

from mirrordimensions.engine import outbound
from mirrordimensions.hostos.info import Arch, HostOS, host_arch, host_os
from mirrordimensions.hostos.tls import outbound_context, strict_context

Where = Literal["this computer", "the engine"]
Outcome = Literal["open", "inspected", "cut", "refused", "silent", "no name", "proxy"]
TIMEOUT = 10.0
IMAGES = "container images"
# What a finding means for setup: it works, this computer can fetch it for the engine
# (engine/carry.py), or it stops setup.
Effect = Literal["works", "carried", "blocked"]


class Need(BaseModel):
    """One host setup downloads from, what it holds, and which side fetches it."""

    host: str
    what: str
    where: Where
    port: int = 443


class Finding(BaseModel):
    host: str
    what: str
    where: Where
    outcome: Outcome
    detail: str = ""
    via: str = ""  # the proxy used, without any sign-in it carries
    trusted: bool = True  # for "inspected": this computer trusts whoever signed instead
    seen_from: Where = "this computer"
    # This computer is set to give the engine its company's root (decision 0032), so what
    # this computer trusts, the engine will too.
    engine_trusts: bool = False

    @property
    def effect(self) -> Effect:
        """A certificate replaced by one this computer trusts stops nothing this computer
        downloads. The engine is not given that certificate: it refuses, but this computer
        can fetch container images for it. What the engine installs itself is stopped."""
        if self.outcome == "open":
            return "works"
        resigned = self.outcome == "inspected" and (self.trusted or self.seen_from == "the engine")
        if not resigned:
            return "blocked"
        if self.where == "this computer":
            return "works"
        if self.engine_trusts and self.trusted and self.seen_from == "this computer":
            return "works"
        return "carried" if self.what == IMAGES else "blocked"


class NetworkReport(BaseModel):
    findings: list[Finding]
    proxy_script: str = ""
    proxies_named: list[str] = []
    advice: list[str] = []

    @property
    def clear(self) -> bool:
        """Nothing stops setup. Images this computer must fetch for the engine do not."""
        return all(f.effect != "blocked" for f in self.findings)


def needs(system: HostOS | None = None, arch: Arch | None = None) -> list[Need]:
    """Every host setup and a first world download from, for this kind of computer."""
    system, arch = system or host_os(), arch or host_arch()
    found: list[Need] = []
    if system == "windows":
        found.append(
            Need(host="releases.ubuntu.com", what="the engine's Linux", where="this computer")
        )
    else:
        lima = "Lima, which runs the engine"
        found += [
            Need(host="github.com", what=lima, where="this computer"),
            Need(host="release-assets.githubusercontent.com", what=lima, where="this computer"),
            Need(host="cloud-images.ubuntu.com", what="the engine's Linux", where="this computer"),
        ]
    packages = "the engine's packages"
    if arch == "arm64":
        found.append(Need(host="ports.ubuntu.com", what=packages, where="the engine", port=80))
    else:
        found += [
            Need(host="archive.ubuntu.com", what=packages, where="the engine", port=80),
            Need(host="security.ubuntu.com", what=packages, where="the engine", port=80),
        ]
    images = IMAGES
    found += [
        Need(host="download.docker.com", what="Docker", where="the engine"),
        Need(host="gvisor.dev", what="gVisor", where="the engine"),
        Need(host="storage.googleapis.com", what="gVisor", where="the engine"),
        Need(host="registry-1.docker.io", what=images, where="the engine"),
        Need(host="auth.docker.io", what=images, where="the engine"),
        Need(host="production.cloudflare.docker.com", what=images, where="the engine"),
        Need(host="quay.io", what=images, where="the engine"),
        Need(host="cdn01.quay.io", what=images, where="the engine"),
        Need(host="mcr.microsoft.com", what=images, where="the engine"),
    ]
    return found


def proxy_for(host: str) -> str:
    """The proxy this computer is set to use for a host: from the environment, else from
    the system's own settings where Python can read them. Empty if none."""
    if urllib.request.proxy_bypass(host):
        return ""
    proxies = urllib.request.getproxies()
    return proxies.get("https") or proxies.get("all") or ""


def proxy_script() -> str:
    """The address of a proxy auto-configuration script, if this computer uses one.

    Such a script chooses a proxy per address. Browsers run it; neither the mirror nor the
    tools setup uses do, so on a network that needs it they connect directly and fail.
    Read on macOS only: see docs/restricted-networks.md."""
    if host_os() != "macos":
        return ""
    try:
        done = subprocess.run(
            ["/usr/sbin/scutil", "--proxy"], capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return script_in(done.stdout)


_NAMED_PROXY = re.compile(r"\bPROXY\s+([A-Za-z0-9][A-Za-z0-9.-]*:\d{2,5})")


def proxies_named(text: str) -> list[str]:
    """The proxies a proxy script names, in the order they appear. The script is read as
    text and never run: it is a program from the network, and only a browser's sandbox
    is a fit place to run it. So this cannot say which proxy the script would pick for a
    given address, only which ones it knows."""
    found: list[str] = []
    for name in _NAMED_PROXY.findall(text):
        if name.lower() not in (n.lower() for n in found):
            found.append(name)
    return found[:6]


def fetch_script(url: str, timeout: float = 6.0) -> str:
    """A proxy script's text, or nothing if it cannot be had."""
    if not url.startswith(("http://", "https://")):
        return ""
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "mirror"})  # noqa: S310
        with urllib.request.urlopen(request, timeout=timeout, context=outbound_context()) as got:  # noqa: S310
            return got.read(512_000).decode("utf-8", "replace")
    except (OSError, ValueError):
        return ""


def script_in(settings: str) -> str:
    """The script address in `scutil --proxy` output, if the script is switched on."""
    values: dict[str, str] = {}
    for line in settings.splitlines():
        key, sep, value = line.partition(" : ")
        if sep:
            values[key.strip()] = value.strip()
    if values.get("ProxyAutoConfigEnable") != "1":
        return ""
    return values.get("ProxyAutoConfigURLString", "")


def without_sign_in(proxy: str) -> str:
    """A proxy address as it may be shown: the host and port, never a name or password."""
    parts = urlsplit(proxy if "//" in proxy else f"//{proxy}")
    return f"{parts.hostname or ''}:{parts.port or 80}"


def _through(proxy: str, host: str, port: int, timeout: float) -> socket.socket:
    """A connection to host:port opened through an HTTP proxy's CONNECT."""
    parts = urlsplit(proxy if "//" in proxy else f"//{proxy}")
    sock = socket.create_connection((parts.hostname or "", parts.port or 80), timeout=timeout)
    request = f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n"
    if parts.username:
        pair = f"{parts.username}:{parts.password or ''}".encode()
        request += f"Proxy-Authorization: Basic {base64.b64encode(pair).decode()}\r\n"
    sock.sendall((request + "\r\n").encode())
    answer = b""
    while b"\r\n\r\n" not in answer and len(answer) < 65536:
        chunk = sock.recv(4096)
        if not chunk:
            break
        answer += chunk
    status = answer.split(b"\r\n", 1)[0].decode("latin-1").split(" ")
    code = status[1] if len(status) > 1 else ""
    if code != "200":
        sock.close()
        raise _ProxySaidNo(code)
    return sock


class _ProxySaidNo(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _issuer(der: bytes | None) -> str:
    if not der:
        return "an unnamed issuer"
    name = x509.load_der_x509_certificate(der).issuer
    said = [
        str(found[0].value)
        for oid in (NameOID.ORGANIZATION_NAME, NameOID.COMMON_NAME)
        if (found := name.get_attributes_for_oid(oid))
    ]
    if len(said) == 2 and said[0] != said[1]:
        # The organization says whose it is; the certificate's own name is what a person
        # finds in their trust store.
        return f"{said[0]} (certificate: {said[1]})"
    return said[0] if said else name.rfc4514_string() or "an unnamed issuer"


Dial = Callable[[str, int, float], socket.socket]


def _direct(host: str, port: int, timeout: float) -> socket.socket:
    return socket.create_connection((host, port), timeout=timeout)


def probe(
    need: Need,
    proxy: str = "",
    timeout: float = TIMEOUT,
    roots: str | None = None,
    dial: Dial = _direct,
) -> Finding:
    """Greet one host the way a download would, and say what answered."""

    def finding(outcome: Outcome, detail: str = "", trusted: bool = True) -> Finding:
        via = without_sign_in(proxy) if proxy else ""
        return Finding(
            host=need.host,
            what=need.what,
            where=need.where,
            outcome=outcome,
            detail=detail,
            via=via,
            trusted=trusted,
        )

    def connect() -> socket.socket:
        if proxy:
            return _through(proxy, need.host, need.port, timeout)
        return dial(need.host, need.port, timeout)

    try:
        sock = connect()
    except _ProxySaidNo as said:
        if said.code == "407":
            return finding("proxy", "the proxy asks for a sign-in")
        return finding("proxy", f"the proxy answered {said.code or 'nothing'}")
    except OSError as error:
        if proxy:
            return finding("proxy", f"the proxy did not answer ({error.strerror or error})")
        if isinstance(error, socket.gaierror):
            return finding("no name", "the name was not found")
        if isinstance(error, ConnectionRefusedError):
            return finding("refused", "the connection was refused")
        if isinstance(error, TimeoutError):
            return finding("silent", f"no answer in {timeout:.0f} seconds")
        return finding("cut", error.strerror or str(error))
    if need.port != 443:
        sock.close()
        return finding("open")
    # First as Python checks by default; then as a download does (hostos/tls.py). A chain
    # that passes only the second is one a company's own root signed.
    try:
        with strict_context(roots).wrap_socket(sock, server_hostname=need.host):
            return finding("open")
    except ssl.SSLCertVerificationError as error:
        said = error.verify_message
    except TimeoutError:
        return finding("silent", "connected, then no answer")
    except (ssl.SSLError, OSError) as error:
        reason = getattr(error, "reason", None) or getattr(error, "strerror", None) or str(error)
        return finding("cut", f"cut during the TLS greeting ({reason})")
    signer = _who_signed(connect, need.host) or said
    try:
        with outbound_context(roots).wrap_socket(connect(), server_hostname=need.host):
            return finding("inspected", signer)
    except (ssl.SSLError, OSError, _ProxySaidNo):
        return finding("inspected", signer, trusted=False)


def _who_signed(connect: Callable[[], socket.socket], host: str) -> str:
    """Who issued the certificate a host showed, read without trusting it."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # only to read the issuer's name; nothing is sent
    try:
        with context.wrap_socket(connect(), server_hostname=host) as tls:
            return "signed by " + _issuer(tls.getpeercert(binary_form=True))
    except (ssl.SSLError, OSError, _ProxySaidNo, ValueError):
        return ""


# Run by the engine's own Python, with `host:port` arguments; prints one line per host:
# host, outcome, detail, separated by tabs. It is sent on standard input and stored nowhere.
ENGINE_PROBE = r"""
import re, socket, ssl, subprocess, sys

def signer(host, port):
    loose = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    loose.minimum_version = ssl.TLSVersion.TLSv1_2
    loose.check_hostname = False
    loose.verify_mode = ssl.CERT_NONE
    try:
        raw = socket.create_connection((host, port), 10)
        with loose.wrap_socket(raw, server_hostname=host) as t:
            der = t.getpeercert(True)
        said = subprocess.run(
            ["openssl", "x509", "-inform", "DER", "-noout", "-issuer", "-nameopt", "RFC2253"],
            input=der, capture_output=True, timeout=10,
        ).stdout.decode("utf-8", "replace")
        found = re.search(r"O=([^,\n]+)", said) or re.search(r"CN=([^,\n]+)", said)
        return "signed by " + found.group(1).strip() if found else ""
    except Exception:
        return ""

def look(host, port):
    try:
        sock = socket.create_connection((host, port), 10)
    except socket.gaierror:
        return "no name", "the name was not found"
    except ConnectionRefusedError:
        return "refused", "the connection was refused"
    except TimeoutError:
        return "silent", "no answer in 10 seconds"
    except OSError as error:
        return "cut", str(error.strerror or error)
    if port == 80:
        sock.close()
        return "open", ""
    strict = ssl.create_default_context()
    strict.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        with strict.wrap_socket(sock, server_hostname=host):
            return "open", ""
    except ssl.SSLCertVerificationError as error:
        return "inspected", signer(host, port) or str(error.verify_message)
    except TimeoutError:
        return "silent", "connected, then no answer"
    except (ssl.SSLError, OSError) as error:
        return "cut", "cut during the TLS greeting (%s)" % (getattr(error, "reason", None) or error)

for item in sys.argv[1:]:
    host, _, port = item.rpartition(":")
    outcome, detail = look(host, int(port))
    print("\t".join((host, outcome, detail.replace("\t", " ").replace("\n", " "))))
"""

RunPython = Callable[[str, list[str]], str]
_OUTCOMES: frozenset[str] = frozenset(
    {"open", "inspected", "cut", "refused", "silent", "no name", "proxy"}
)


def from_engine(
    run: RunPython, system: HostOS | None = None, arch: Arch | None = None
) -> list[Finding]:
    """What the engine itself can reach: the hosts it downloads from, greeted from inside it.

    `run` runs a Python script in the engine with arguments and returns what it printed.
    The engine has no proxy settings and no added certificates, so a replaced certificate
    is always one it does not trust."""
    wanted = {n.host: n for n in needs(system, arch) if n.where == "the engine"}
    printed = run(ENGINE_PROBE, [f"{n.host}:{n.port}" for n in wanted.values()])
    findings: list[Finding] = []
    for line in printed.splitlines():
        host, _, rest = line.partition("\t")
        outcome, _, detail = rest.partition("\t")
        if host not in wanted or outcome not in _OUTCOMES:
            continue
        findings.append(
            Finding(
                host=host,
                what=wanted[host].what,
                where="the engine",
                outcome=outcome,  # type: ignore[arg-type]
                detail=detail.strip(),
                trusted=outcome != "inspected",
                seen_from="the engine",
            )
        )
    return findings


OPEN_NETWORK = (
    "Move this computer to a network without these limits (home Wi-Fi or a phone hotspot, "
    "with the VPN off), then run: mirror engine setup, and after it: mirror engine fetch. "
    "Setup carries on from where it stopped, and fetch downloads everything a first world "
    "needs, so nothing has to be downloaded again on the company network."
)


def engine_advice(findings: list[Finding]) -> list[str]:
    """What the engine's own findings mean. Empty when it reached everything."""
    bad = [f for f in findings if f.seen_from == "the engine" and f.outcome != "open"]
    if not bad:
        return []
    inspected = [f for f in bad if f.outcome == "inspected"]
    stopped = [f for f in bad if f.outcome != "inspected"]
    said: list[str] = []
    if inspected:
        who = sorted({f.detail for f in inspected if f.detail})
        said.append(
            "From inside the engine, this network replaces certificates with its own"
            + (f" ({'; '.join(who)})" if who else "")
            + " for: "
            + ", ".join(f.host for f in inspected)
            + ". The engine does not have your company's certificate, so it refuses them."
        )
    if stopped:
        said.append(
            "From inside the engine, not reachable: "
            + ", ".join(f"{f.host} ({f.outcome})" for f in stopped)
            + "."
        )
    return said + ways_past(findings)


GIVE_ROOT = (
    "Give the engine your company's root certificate, the one this computer already trusts: "
    "mirror engine company-network --detect, then mirror engine setup again. It finds the "
    "root in this computer's trust store and asks before using it."
)


def ways_past(findings: list[Finding]) -> list[str]:
    """The ways past what the engine could not reach, the one that needs least first."""
    bad = [f for f in findings if f.seen_from == "the engine" and f.outcome != "open"]
    if not bad:
        return []
    ways: list[str] = []
    if any(f.outcome == "inspected" for f in bad):
        held = outbound.load()
        if not held.roots:
            ways.append(GIVE_ROOT)
        else:
            ways.append(
                f"The engine was given what you set ({held.subjects}), and what it met is "
                "not signed by it. Add the one this network uses: mirror engine "
                "company-network --detect."
            )
    ways.append(OPEN_NETWORK)
    ways.append(
        "Or ask your network team to allow the hosts in docs/restricted-networks.md "
        "without replacing their certificates."
    )
    return ways


def advice(findings: list[Finding], script: str, named: list[str] | None = None) -> list[str]:
    """What the findings mean and what to do, in the order to do it."""
    said: list[str] = []
    here = [f for f in findings if f.seen_from == "this computer"]
    stopped = [f for f in here if f.outcome in ("cut", "refused", "silent", "no name")]
    inspected = [f for f in here if f.outcome == "inspected"]
    proxied = sorted({f.via for f in here if f.via})
    refused = [f for f in here if f.outcome == "proxy"]
    if script and not proxied and (stopped or refused):
        # Only worth saying when something did not answer: many networks set a script and
        # still let direct connections through.
        said.append(
            f"This computer picks its proxy with a script ({script}). Setup does not run such "
            "scripts and connects directly. Set HTTPS_PROXY to your company's proxy, "
            "then run this again."
        )
        if named:
            said.append(
                "The script names these proxies: "
                + ", ".join(named)
                + ". It was read, not run, so which one it would pick is not known: try the "
                "first (export HTTPS_PROXY=http://" + named[0] + "), and for model calls: "
                "mirror engine company-network --proxy " + named[0] + "."
            )
    if refused:
        said.append(
            "Through the proxy, these failed: "
            + ", ".join(f"{f.host} ({f.detail})" for f in refused)
            + ". Check the proxy's address in HTTPS_PROXY and any sign-in it needs, or ask "
            "for these hosts to be allowed."
        )
    if stopped:
        said.append(
            "Not reachable from this computer: "
            + ", ".join(f.host for f in stopped)
            + ". Ask your network team to allow them; docs/restricted-networks.md has the "
            "whole list to hand over."
        )
    if inspected:
        who = sorted({f.detail for f in inspected if f.detail})
        text = "This network replaces certificates with its own"
        text += f" ({'; '.join(who)})." if who else "."
        if all(f.trusted for f in inspected):
            text += (
                " This computer trusts them, so what it downloads itself works, and it can "
                "fetch container images for the engine (mirror engine fetch does that when "
                "the engine cannot)."
            )
        else:
            text += (
                " This computer does not trust them. For the downloads it makes itself, set "
                "SSL_CERT_FILE to a file holding your company's root certificate."
            )
        said.append(text)
    asked_engine = any(f.seen_from == "the engine" for f in findings)
    said += engine_advice(findings)
    held_up = sorted({f.what for f in here if f.where == "the engine" and f.effect == "blocked"})
    if held_up and not asked_engine and not stopped and all(f.trusted for f in inspected):
        said.append(
            f"The engine installs {' and '.join(held_up)} itself and does not have your "
            "company's certificate, so that step of mirror engine setup stops on this "
            "network. Give it the certificate this computer already trusts: mirror engine "
            "company-network --detect, then mirror engine setup. The other ways: "
            "run setup once on a network without these limits, or import an engine exported "
            "on another Mac (mirror engine import). See docs/restricted-networks.md."
        )
    elif held_up and not asked_engine and not stopped:
        said.append(
            f"The engine installs {' and '.join(held_up)} itself and will refuse these "
            "certificates too. Run setup once on a network without these limits, or import "
            "an engine exported on another Mac (mirror engine import). See "
            "docs/restricted-networks.md."
        )
    elif proxied and not asked_engine and not stopped:
        said.append(
            "This computer reaches these hosts through a proxy, which the engine is not "
            "given. What the engine installs itself (Docker and gVisor) may not download on "
            "this network; this computer fetches container images for it. Run mirror engine "
            "setup to find out, and see docs/restricted-networks.md if it stops."
        )
    given = any(f.engine_trusts for f in here)
    if inspected and all(f.trusted for f in inspected) and given:
        said.append(
            "This computer is set to give your company's root to the engine and the gateway "
            "(mirror engine company-network), so setup and model calls can pass this network."
        )
    elif inspected and all(f.trusted for f in inspected) and not held_up:
        said.append(
            "For model calls from a world on this network, set your company's root: mirror "
            "engine company-network --detect."
        )
    if not said:
        said.append(
            "Every host answered. The engine uses this computer's connection, so setup should "
            "be able to download what it needs."
        )
    return said


def check(
    system: HostOS | None = None,
    arch: Arch | None = None,
    timeout: float = TIMEOUT,
    engine: RunPython | None = None,
) -> NetworkReport:
    """Greet every host from this computer and, given a running engine, from inside it."""
    script = proxy_script()
    findings = [probe(need, proxy_for(need.host), timeout) for need in needs(system, arch)]
    if outbound.load().roots:
        findings = [f.model_copy(update={"engine_trusts": True}) for f in findings]
    if engine is not None:
        findings += from_engine(engine, system, arch)
    named = proxies_named(fetch_script(script)) if script else []
    return NetworkReport(
        findings=findings,
        proxy_script=script,
        proxies_named=named,
        advice=advice(findings, script, named),
    )
