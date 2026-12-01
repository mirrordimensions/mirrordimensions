# SPDX-License-Identifier: Apache-2.0
"""A company network between the gateway and the model (decision 0032).

Two things a strict network asks of anything that calls out, kept as one setting of this
computer (not of a project: a colleague's network is their own):

- **A root certificate.** The network opens TLS connections and re-signs them with the
  company's root. The gateway trusts that root as well as the public ones, so the model's
  certificate still has to name the model's host.
- **A proxy.** Calls leave through it. The gateway asks it for the model's host and for
  nothing else, and the firewall opens the proxy's one address in place of the model's.

The root also goes into the engine VM's own trust store, so the engine can download what
it installs itself (Docker, gVisor, images) on such a network. The proxy and its sign-in
go to the gateway only. No container an agent can reach holds any of them. A proxy's name
and password are not stored: they are read from `MIRROR_PROXY_SIGN_IN` when a world comes
up.
"""

from __future__ import annotations

import base64
import ipaddress
import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from pydantic import BaseModel, ValidationError

from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos import trust
from mirrordimensions.hostos.dirs import config_dir
from mirrordimensions.hostos.files import write_text

SIGN_IN_ENV = "MIRROR_PROXY_SIGN_IN"
FILE = "company-network.json"
COMMAND = "mirror engine company-network"
# The engine's firewall drops these before any allowed address: the host as the engine
# sees it, and link-local addresses.
NEVER_REACHED = ("192.168.5.0/24", "169.254.0.0/16", "127.0.0.0/8", "0.0.0.0/8")


class Root(BaseModel):
    """A root certificate and what a person checks it by."""

    pem: str
    subject: str
    fingerprint: str  # SHA-256, as pairs of hex digits
    expires: str  # YYYY-MM-DD


MAX_ROOTS = 5


class Outbound(BaseModel):
    root: Root | None = None
    # Further roots. A company often has more than one: the root its network re-signs
    # outside traffic with, and another its own internal services are signed by.
    more: list[Root] = []
    proxy: str | None = None  # host:port, never a name or password

    @property
    def roots(self) -> list[Root]:
        return [*([self.root] if self.root else []), *self.more]

    @property
    def pem(self) -> str:
        """Every root, one after another: the form trust stores and clients take."""
        return "".join(
            root.pem if root.pem.endswith("\n") else root.pem + "\n" for root in self.roots
        )

    @property
    def subjects(self) -> str:
        return "; ".join(root.subject for root in self.roots)

    def add(self, root: Root) -> bool:
        """Hold a root, unless it is held already. Returns whether it was added."""
        if any(held.fingerprint == root.fingerprint for held in self.roots):
            return False
        if len(self.roots) >= MAX_ROOTS:
            raise MirrorError(
                f"This computer already holds {MAX_ROOTS} company roots.",
                "Each one widens what the engine and the gateway accept.",
                f"Remove them all and set the ones in use: {COMMAND} --off",
            )
        if self.root is None:
            self.root = root
        else:
            self.more.append(root)
        return True

    @property
    def summary(self) -> list[str]:
        """What a result's platform block says was between the gateway and the model."""
        return [name for name, on in (("certificate", self.root), ("proxy", self.proxy)) if on]


def path() -> Path:
    return config_dir() / FILE


def load(where: Path | None = None) -> Outbound:
    """This computer's setting; empty if none was made."""
    file = where or path()
    try:
        return Outbound.model_validate(json.loads(file.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return Outbound()
    except (OSError, ValueError, ValidationError) as exc:
        raise MirrorError(
            "The company network setting cannot be read.",
            f"{file}: {str(exc).splitlines()[0]}",
            f"Set it again ({COMMAND} --ca-file <file>) or remove it ({COMMAND} --off).",
        ) from exc


def save(setting: Outbound, where: Path | None = None) -> None:
    write_text(where or path(), setting.model_dump_json(indent=2) + "\n", owner_only=True)


def clear(where: Path | None = None) -> bool:
    file = where or path()
    if not file.exists():
        return False
    file.unlink()
    return True


Trusts = Callable[[str], bool | None]


def read_root(file: Path, trusts: Trusts | None = None, now: datetime | None = None) -> Root:
    """The root certificate in a file, if it is one this computer already trusts."""
    try:
        text = file.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise MirrorError(
            f"Cannot read {file}.", str(exc), "Give the path of a certificate in PEM form."
        ) from exc
    found = trust.certificates_in(text)
    if len(found) != 1:
        raise MirrorError(
            f"{file} holds {len(found)} certificates; one root is needed.",
            "The gateway is given exactly one company root, so that what it trusts is plain.",
            "Export the root alone, in PEM form (docs/restricted-networks.md shows how).",
        )
    cert = x509.load_der_x509_certificate(found[0])
    subject = cert.subject.rfc4514_string()
    if not _is_authority(cert):
        raise MirrorError(
            f"The certificate in {file} is not a certificate authority's.",
            f"It is for {subject}: a server's or a person's certificate cannot sign others.",
            "Export the company's root certificate, the one at the top of the chain.",
        )
    moment = now or datetime.now(UTC)
    if cert.not_valid_after_utc <= moment:
        raise MirrorError(
            f"The certificate in {file} expired on {cert.not_valid_after_utc:%Y-%m-%d}.",
            f"It is for {subject}.",
            "Ask your network team for the current root, then try again.",
        )
    pem = _pem(found[0])
    trusted = (trusts or trust.system_trusts)(pem)
    if trusted is None:
        raise MirrorError(
            "Cannot ask this computer whether it trusts that certificate.",
            "The mirror gives its gateway a company root only if the computer's own trust "
            "store holds it, and the store did not answer.",
            "See docs/restricted-networks.md for how each system is asked.",
        )
    if not trusted:
        raise MirrorError(
            f"This computer does not trust the certificate in {file}.",
            f"It is for {subject}. The mirror follows what this computer already trusts and "
            "does not add to it: a root that is not in the trust store could be anyone's.",
            "If it is your company's, your IT team installs it on the computer; then try "
            "again. If someone sent you this file, do not use it.",
        )
    digest = cert.fingerprint(hashes.SHA256()).hex().upper()
    return Root(
        pem=pem,
        subject=subject,
        fingerprint=":".join(digest[i : i + 2] for i in range(0, len(digest), 2)),
        expires=f"{cert.not_valid_after_utc:%Y-%m-%d}",
    )


def _is_authority(cert: x509.Certificate) -> bool:
    try:
        basic = cert.extensions.get_extension_for_class(x509.BasicConstraints).value
    except x509.ExtensionNotFound:
        # Roots written before the extension existed carry none; they sign themselves.
        return cert.subject == cert.issuer
    return bool(basic.ca)


def _pem(der: bytes) -> str:
    body = base64.encodebytes(der).decode("ascii")
    return f"-----BEGIN CERTIFICATE-----\n{body}-----END CERTIFICATE-----\n"


def read_proxy(text: str) -> str:
    """A proxy as it is stored: host:port. A name and password are refused, not dropped
    silently, so nobody believes they were kept."""
    parts = urlsplit(text if "//" in text else f"//{text}")
    if parts.scheme not in ("", "http"):
        raise MirrorError(
            f"A proxy reached over {parts.scheme} is not supported.",
            "The gateway speaks plain HTTP to the proxy and asks it to connect onward "
            "(CONNECT); the call to the model inside stays encrypted.",
            "Give the proxy as host:port, for example proxy.internal:8080.",
        )
    if parts.username or parts.password:
        raise MirrorError(
            "The proxy address holds a name or password.",
            "The mirror does not store a proxy's sign-in.",
            f"Give host:port only, and set {SIGN_IN_ENV}=name:password in the shell that "
            "runs mirror up.",
        )
    try:
        port = parts.port
    except ValueError:
        port = None
    if not parts.hostname or not port:
        raise MirrorError(
            f"{text!r} is not a proxy address.",
            "A host and a port are needed.",
            "Give the proxy as host:port, for example proxy.internal:8080.",
        )
    return f"{parts.hostname}:{port}"


def sign_in(environ: Mapping[str, str]) -> str | None:
    """The proxy's name:password from the environment, if one is set."""
    value = environ.get(SIGN_IN_ENV, "").strip()
    if not value:
        return None
    if ":" not in value:
        raise MirrorError(
            f"{SIGN_IN_ENV} is not in the form name:password.",
            "The gateway sends it to the proxy as Basic sign-in.",
            f"Set {SIGN_IN_ENV}=name:password, or unset it if the proxy asks for none.",
        )
    return value


ROOT_SLOT = "__COMPANY_ROOT_B64__"


def for_engine(script: str, setting: Outbound | None = None) -> str:
    """The engine's provisioning script with this computer's company root filled in, or
    with none. The root goes into the engine's own trust store, for what the engine
    downloads itself; the proxy and its sign-in are not given to the engine."""
    setting = load() if setting is None else setting
    held = base64.b64encode(setting.pem.encode()).decode() if setting.roots else ""
    return script.replace(ROOT_SLOT, held)


def explain(error: str, setting: Outbound) -> tuple[str, str]:
    """Why a model call failed between the gateway and the provider, and what to do, from
    the gateway's own error text."""
    if "Certificate verify failed" in error:
        if setting.roots:
            return (
                "the model's certificate is signed by neither a public root nor one this "
                f"computer was set to give ({setting.subjects})",
                "A company's own services are often signed by another root than the one "
                f"its network re-signs with. Add the one this host uses: {COMMAND} --detect "
                "--host <the model's host>, then mirror down and mirror up.",
            )
        return (
            "the model's certificate is not signed by a public root: this network replaces "
            "certificates with its own, or the host is a service of your company's own",
            f"Give the gateway the root it is signed by: {COMMAND} --detect --host <the "
            "model's host>, then mirror down and mirror up. See docs/restricted-networks.md.",
        )
    if "407" in error:
        return (
            "the company proxy asked for a sign-in, or refused the one it was given",
            f"Set {SIGN_IN_ENV}=name:password in the shell that runs mirror up, then mirror "
            "up again. Only Basic sign-in is supported.",
        )
    if "Upstream proxy" in error:
        return (
            f"the company proxy would not connect onward ({error.rsplit(': ', 1)[-1]})",
            "Ask your network team to allow your model provider's host through the proxy.",
        )
    if setting.proxy:
        return (
            f"no answer through the company proxy {setting.proxy}",
            f"Check this computer is on the company network. Off it, call the model "
            f"directly: {COMMAND} --off, then mirror up.",
        )
    return (
        "the gateway could not reach the provider",
        "Run mirror engine network to see what this network allows. If it needs a proxy or "
        f"replaces certificates: {COMMAND} --help.",
    )


def reachable_from_gateway(address: str) -> bool:
    """False for an address the engine's firewall never lets a container reach: this
    computer itself, as seen from the engine."""
    ip = ipaddress.ip_address(address)
    return not any(ip in ipaddress.ip_network(block) for block in NEVER_REACHED)
