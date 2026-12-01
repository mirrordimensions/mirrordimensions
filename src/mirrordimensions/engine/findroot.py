# SPDX-License-Identifier: Apache-2.0
"""Finding a company's root certificate without asking the person to (decision 0032).

A network that re-signs TLS shows a certificate chain that ends at the company's root,
and the computer's trust store holds that root: it is how the computer trusts the network.
So the mirror can find it: greet one public host, read the chain it was shown (trusting
nothing), and climb from the top of that chain through the trust store to a certificate
that signed itself. A person then confirms it by name and fingerprint, as with a file.

If the climb ends at a root that came with the operating system, the network is not
replacing certificates, and there is nothing to set.
"""

from __future__ import annotations

import contextlib
import socket
import ssl
import warnings
from collections.abc import Callable
from dataclasses import dataclass

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization

from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos import trust

HOST = "github.com"  # one of the hosts setup itself needs
Connect = Callable[[str, int, float], socket.socket]


@dataclass
class Found:
    pem: str
    subject: str
    added: bool  # put in the trust store by an administrator, not shipped with the system
    chain: list[str]  # who the host's certificates were for, leaf first


def _direct(host: str, port: int, timeout: float) -> socket.socket:
    return socket.create_connection((host, port), timeout=timeout)


def shown_chain(
    host: str = HOST, port: int = 443, timeout: float = 15, connect: Connect = _direct
) -> list[x509.Certificate]:
    """The certificates a host showed, leaf first, read without trusting any of them."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # only to read the chain; nothing is sent
    try:
        with context.wrap_socket(connect(host, port, timeout), server_hostname=host) as tls:
            whole = getattr(tls, "get_unverified_chain", None)  # Python 3.13 and later
            ders = list(whole() or []) if whole else []
            if not ders:
                leaf = tls.getpeercert(binary_form=True)
                ders = [leaf] if leaf else []
    except (ssl.SSLError, OSError) as error:
        raise MirrorError(
            f"Could not reach {host} to see how this network signs.",
            str(error)[:200],
            "Run: mirror engine network, to see what this network allows.",
        ) from error
    return [x509.load_der_x509_certificate(der) for der in ders]


def _signed_by(cert: x509.Certificate, issuer: x509.Certificate) -> bool:
    try:
        cert.verify_directly_issued_by(issuer)
    except (InvalidSignature, ValueError, TypeError):
        return False
    return True


def climb(chain: list[x509.Certificate], held: list[trust.Held]) -> Found:
    """From the top of a shown chain, up through the trust store, to a root."""
    if not chain:
        raise MirrorError(
            "The host showed no certificate.",
            "There is nothing to find a root from.",
            "Run: mirror engine network",
        )
    store: list[tuple[x509.Certificate, bool]] = []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # old roots written against today's rules
        for item in held:
            with contextlib.suppress(ValueError):  # one the library cannot read is skipped
                store.append((x509.load_der_x509_certificate(item.der), item.added))
    top, added = chain[-1], False
    for _ in range(8):
        if top.subject == top.issuer and _signed_by(top, top):
            in_store = [a for c, a in store if c == top]
            if not in_store:
                break
            return Found(
                pem=top.public_bytes(serialization.Encoding.PEM).decode(),
                subject=top.subject.rfc4514_string(),
                added=added or any(in_store),
                chain=[c.subject.rfc4514_string() for c in chain],
            )
        above = [(c, a) for c, a in store if c.subject == top.issuer and _signed_by(top, c)]
        if not above:
            break
        top, added = above[0]
    raise MirrorError(
        "This computer's trust store has no root for what the network showed.",
        f"The chain stops at a certificate issued by {top.issuer.rfc4514_string()}, and no "
        "trusted certificate with that name signed it.",
        "If your company replaces certificates, its root is not installed on this computer: "
        "your IT team installs it. Or give the file: mirror engine company-network --ca-file "
        "<root.pem>.",
    )


def find(host: str = HOST, connect: Connect = _direct) -> Found:
    held = trust.held_certificates()
    if not held:
        raise MirrorError(
            "This computer's trust store cannot be listed here.",
            "The operating system did not list its trusted certificates.",
            "Export your company's root and give the file: mirror engine company-network "
            "--ca-file <root.pem> (docs/restricted-networks.md shows how).",
        )
    return climb(shown_chain(host, connect=connect), held)
