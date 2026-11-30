# SPDX-License-Identifier: Apache-2.0
"""Whether this computer already trusts a root certificate.

The mirror hands a company's root to its gateway only if the computer's own trust store
holds it (decision 0032). Whoever can put a root there already decides what this computer
trusts, so the mirror follows that decision and never widens it: a file someone was talked
into passing is refused unless the operating system trusts it too.

Each system is asked in its own way:

- macOS: `security verify-cert`, which applies the keychains' trust settings.
- Windows: the root stores of the machine and the user, by SHA-1 thumbprint.
- Linux: the distribution's bundle of trusted roots.
"""

from __future__ import annotations

import contextlib
import hashlib
import ssl
import subprocess
import tempfile
from pathlib import Path

from mirrordimensions.hostos.info import host_os

LINUX_BUNDLES = (
    "/etc/ssl/certs/ca-certificates.crt",  # Debian, Ubuntu
    "/etc/pki/tls/certs/ca-bundle.crt",  # Fedora, RHEL
    "/etc/ssl/ca-bundle.pem",  # openSUSE
    "/etc/ssl/cert.pem",  # Alpine, Arch
)
_BEGIN, _END = "-----BEGIN CERTIFICATE-----", "-----END CERTIFICATE-----"


def certificates_in(text: str) -> list[bytes]:
    """Every certificate in PEM text, in DER form. Text between certificates is ignored."""
    found: list[bytes] = []
    rest = text
    while _BEGIN in rest and _END in rest:
        start = rest.index(_BEGIN)
        end = rest.index(_END, start) + len(_END)
        with contextlib.suppress(ValueError):
            found.append(ssl.PEM_cert_to_DER_cert(rest[start:end]))
        rest = rest[end:]
    return found


def system_trusts(pem: str) -> bool | None:
    """True if this computer's trust store holds the certificate, False if it does not,
    None if the store could not be asked."""
    ders = certificates_in(pem)
    if len(ders) != 1:
        return False
    system = host_os()
    if system == "macos":
        return _macos(pem)
    if system == "windows":
        return _windows(hashlib.sha1(ders[0], usedforsecurity=False).hexdigest().upper())
    if system == "linux":
        return in_bundles(ders[0], [Path(p) for p in LINUX_BUNDLES])
    return None


def in_bundles(der: bytes, bundles: list[Path]) -> bool | None:
    """Whether one of the bundle files holds the certificate; None if none can be read."""
    read = False
    for bundle in bundles:
        try:
            text = bundle.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        read = True
        if der in certificates_in(text):
            return True
    return False if read else None


def _macos(pem: str) -> bool | None:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "root.pem"
        path.write_text(pem, encoding="utf-8")
        try:
            # -L: no network lookups. The answer comes from the keychains' trust settings.
            done = subprocess.run(
                ["/usr/bin/security", "verify-cert", "-L", "-c", str(path)],
                capture_output=True,
                timeout=20,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
    return done.returncode == 0


def _windows(thumbprint: str) -> bool | None:
    script = (
        "$found = Get-ChildItem Cert:\\LocalMachine\\Root, Cert:\\CurrentUser\\Root | "
        f"Where-Object {{ $_.Thumbprint -eq '{thumbprint}' }}; "
        "if ($found) { 'trusted' } else { 'unknown' }"
    )
    try:
        done = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout.strip() == "trusted"
