# SPDX-License-Identifier: Apache-2.0
"""How this computer checks the servers the mirror itself calls.

Setup's downloads and a model called from this computer go out over TLS. The server's
certificate must chain to a root this computer trusts and must name the host.

Python 3.13 added stricter checks on the form of each certificate in the chain. Many
company networks open TLS connections and re-sign them with a root of their own, and many
of those roots fail the stricter checks (no key usage extension) although the computer
trusts them. Browsers, curl and Python up to 3.12 accept them. So those checks are left
off here: who is trusted does not change, only how a trusted root must be written.
"""

from __future__ import annotations

import ssl


def outbound_context(roots: str | None = None) -> ssl.SSLContext:
    """A client context that trusts this computer's roots (or the file given)."""
    context = strict_context(roots)
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return context


def strict_context(roots: str | None = None) -> ssl.SSLContext:
    """Python's own default checks, for telling the two apart (engine/netcheck.py)."""
    context = ssl.create_default_context(cafile=roots)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context
