# SPDX-License-Identifier: Apache-2.0
"""The two install scripts keep their promises on paper: one pinned uv for both, checked by
checksum, no sudo, nothing run before the whole script has arrived. CI runs them for real
on each operating system (the `installer` job)."""

from __future__ import annotations

import re
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent.parent / "scripts"
SH = (SCRIPTS / "install.sh").read_text(encoding="utf-8")
PS = (SCRIPTS / "install.ps1").read_text(encoding="utf-8")


def _code(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def test_both_scripts_pin_the_same_uv_with_a_checksum_for_each_target() -> None:
    sh_version = re.search(r'^UV_VERSION="([\d.]+)"$', SH, re.M)
    ps_version = re.search(r"^\$UvVersion = '([\d.]+)'$", PS, re.M)
    assert sh_version and ps_version and sh_version.group(1) == ps_version.group(1)
    sums = re.findall(r'^UV_SHA_\w+="([0-9a-f]{64})"$', SH, re.M)
    sums += re.findall(r"^\$UvSha = '([0-9a-f]{64})'$", PS, re.M)
    assert len(sums) == 3 and len(set(sums)) == 3  # macOS arm64, Linux x64, Windows x64


def test_neither_script_asks_for_more_rights_or_runs_before_it_has_arrived() -> None:
    # Never run with more rights (the word appears only where root is refused).
    assert not re.search(r"(^|[;&|(]\s*)sudo\s", _code(SH), re.M) and "RunAs" not in _code(PS)
    assert 'id -u)" != 0' in SH
    assert _code(SH).rstrip().endswith('main "$@"')
    assert _code(PS).rstrip().endswith("Install-Mirror")


def test_every_download_is_checked_before_it_is_used() -> None:
    # Each fetch of something that will be run or installed is followed by a check of it.
    for text, fetch, verify in ((SH, "fetch ", "verify "), (PS, "Fetch ", "Verify ")):
        lines = [line.strip() for line in _code(text).splitlines()]
        fetched = [
            i for i, line in enumerate(lines) if line.startswith(fetch) and "SHA256SUMS" not in line
        ]
        assert len(fetched) == 3  # the package, the versions list, uv
        for i in fetched:
            assert any(line.startswith(verify) for line in lines[i + 1 : i + 4]), lines[i]


def test_the_scripts_are_plain_text_with_unix_line_endings() -> None:
    for name in ("install.sh", "install.ps1"):
        raw = (SCRIPTS / name).read_bytes()
        assert b"\r" not in raw and raw.endswith(b"\n")
        raw.decode("ascii")  # no character a terminal or an old PowerShell could misread
