# SPDX-License-Identifier: Apache-2.0
"""Whether this computer already trusts a root certificate.

The mirror hands a company's root to its gateway only if the computer's own trust store
holds it (decision 0032). Whoever can put a root there already decides what this computer
trusts, so the mirror follows that decision and never widens it: a file someone was talked
into passing is refused unless the operating system trusts it too.

Each system is asked in its own way:

- macOS: `security verify-cert`, which applies the keychains' trust settings.
- Windows: the root stores of the machine and the user, by SHA-256 of the certificate.
- Linux: the distribution's bundle of trusted roots.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import ssl
import subprocess
import tempfile
from pathlib import Path
from typing import NamedTuple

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
        return _windows(hashlib.sha256(ders[0]).hexdigest().upper())
    if system == "linux":
        return in_bundles(ders[0], [Path(p) for p in LINUX_BUNDLES])
    return None


MACOS_ADDED = "/Library/Keychains/System.keychain"  # where an administrator's roots go
MACOS_SHIPPED = "/System/Library/Keychains/SystemRootCertificates.keychain"
LINUX_ADDED = ("/usr/local/share/ca-certificates", "/etc/pki/ca-trust/source/anchors")


class Held(NamedTuple):
    """A certificate in this computer's trust store, and whether someone added it there
    (a company's root) or it came with the operating system (a public one)."""

    der: bytes
    added: bool


def held_certificates() -> list[Held]:
    """The certificates this computer's trust store holds, to find a company's root among.
    Empty where the store cannot be listed."""
    system = host_os()
    if system == "macos":
        return [
            *(Held(der, True) for der in _keychain([MACOS_ADDED])),
            *(Held(der, True) for der in _keychain([])),  # the person's own keychains
            *(Held(der, False) for der in _keychain([MACOS_SHIPPED])),
        ]
    if system == "linux":
        added: list[bytes] = []
        for folder in LINUX_ADDED:
            for file in sorted(Path(folder).glob("**/*")) if Path(folder).is_dir() else []:
                with contextlib.suppress(OSError):
                    added += certificates_in(file.read_text(encoding="utf-8", errors="replace"))
        shipped: list[bytes] = []
        for bundle in LINUX_BUNDLES:
            with contextlib.suppress(OSError):
                shipped += certificates_in(
                    Path(bundle).read_text(encoding="utf-8", errors="replace")
                )
        return [
            *(Held(d, True) for d in added),
            *(Held(d, False) for d in shipped if d not in added),
        ]
    if system == "windows":
        return _windows_store()
    return []


# Windows keeps the roots Microsoft distributes for other authorities in a store of their
# own (AuthRoot), and Microsoft's own roots in Root, beside whatever an administrator or a
# group policy adds. So a root counts as added when it is in Root, is not in AuthRoot and
# is not Microsoft's. The intermediate store (CA) is listed too: a chain is climbed
# through it.
WINDOWS_LISTING = r"""
$ProgressPreference = 'SilentlyContinue'
function Held($name) {
  foreach ($where in 'LocalMachine', 'CurrentUser') {
    try {
      $store = [System.Security.Cryptography.X509Certificates.X509Store]::new($name, $where)
      $store.Open('ReadOnly, OpenExistingOnly')
      $store.Certificates
      $store.Close()
    } catch { [Console]::Error.WriteLine("$where\$name" + ': ' + $_.Exception.Message) }
  }
}
$shipped = @{}
Held 'AuthRoot' | ForEach-Object { $shipped[$_.Thumbprint] = 1 }
foreach ($name in 'Root', 'AuthRoot', 'CA') {
  Held $name | ForEach-Object {
    $ours = $name -eq 'Root' -and -not $shipped.ContainsKey($_.Thumbprint)
    $ours = $ours -and $_.Subject -notmatch 'Microsoft'
    $kind = if ($ours) { 'added' } else { 'shipped' }
    [Console]::Out.WriteLine($kind + ' ' + [Convert]::ToBase64String($_.RawData))
  }
}
"""


def parse_windows_listing(text: str) -> list[Held]:
    """What the listing printed: a line for each certificate, its kind and its bytes."""
    found: dict[bytes, bool] = {}
    for line in text.splitlines():
        kind, _, encoded = line.strip().partition(" ")
        if kind not in ("shipped", "added") or not encoded:
            continue
        try:
            der = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            continue
        # Held in more than one store, a certificate is added only if every copy is.
        found[der] = found.get(der, True) and kind == "added"
    return [Held(der, added) for der, added in found.items()]


def windows_listing() -> tuple[int, str, str]:
    """Run the listing: its exit code, what it printed, and what it complained of. The
    script is handed over encoded, so no quoting stands between here and PowerShell."""
    encoded = base64.b64encode(WINDOWS_LISTING.encode("utf-16-le")).decode()
    try:
        done = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, "", str(exc)
    return done.returncode, done.stdout, done.stderr


def _windows_store() -> list[Held]:
    code, printed, _ = windows_listing()
    return parse_windows_listing(printed) if code == 0 else []


def _keychain(keychains: list[str]) -> list[bytes]:
    try:
        done = subprocess.run(
            ["/usr/bin/security", "find-certificate", "-a", "-p", *keychains],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return certificates_in(done.stdout)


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


def _windows(digest: str) -> bool | None:
    script = (
        "$found = Get-ChildItem Cert:\\LocalMachine\\Root, Cert:\\CurrentUser\\Root | "
        f"Where-Object {{ $_.GetCertHashString('SHA256') -eq '{digest}' }}; "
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
