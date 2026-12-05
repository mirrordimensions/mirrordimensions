# SPDX-License-Identifier: Apache-2.0
"""Portable file writing and owner-only permissions.

- Text is always UTF-8 with `\\n` line endings, written in binary mode, so the same
  content gives the same bytes on every host.
- Owner-only means POSIX modes 0600 and 0700 on macOS and Linux, and on Windows an
  access list that grants only the current user, with inheritance removed.
"""

from __future__ import annotations

import csv
import io
import json
import os
import secrets
import stat
import subprocess
import time
from functools import cache
from pathlib import Path
from typing import Any

from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos.info import is_windows

# Windows principals that must never appear on an owner-only path.
_WIDE_PRINCIPALS = (
    "Everyone",
    "BUILTIN\\Users",
    "Authenticated Users",
    "NT AUTHORITY\\Authenticated Users",
)


def read_json(path: Path, fix: str = "") -> Any:
    """Read a JSON state file. One that cannot be read (a crash left it cut short, or it was
    edited) is said as a refusal naming the file, not as a traceback."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise MirrorError(
            f"{path.name} cannot be read.",
            f"{path} is not valid JSON ({str(exc)[:120]}); a stop part-way through writing it "
            "can leave it so.",
            fix or f"Remove {path}, then run the command again.",
        ) from exc


def to_lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _write_atomic(path: Path, data: bytes, *, owner_only: bool) -> None:
    """Write beside the target, then replace it, so a crash leaves the old file or the new
    one and never a truncated one. With `owner_only` the file is created 0600 from the
    start on POSIX, so its content is never readable by others, and restricted before it
    is put in place on Windows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(
        tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), _mode(owner_only)
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if owner_only:
            set_owner_only(tmp)
        _replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _mode(owner_only: bool) -> int:
    return 0o600 if owner_only else 0o666  # the umask trims the latter, as for any new file


def _replace(source: Path, target: Path) -> None:
    # Windows refuses to replace a file another process has open for a moment (a scanner,
    # a reader); a few short retries ride that out.
    for attempt in range(5):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == 4 or not is_windows():
                raise
            time.sleep(0.05 * (attempt + 1))


def write_text(path: Path, text: str, *, owner_only: bool = False) -> None:
    """Write `text` as UTF-8 with `\\n` line endings, all or nothing."""
    _write_atomic(path, to_lf(text).encode("utf-8"), owner_only=owner_only)


def write_bytes(path: Path, data: bytes, *, owner_only: bool = False) -> None:
    _write_atomic(path, data, owner_only=owner_only)


def make_dir(path: Path, *, owner_only: bool = False) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if owner_only:
        set_owner_only(path)


def set_owner_only(path: Path) -> None:
    if is_windows():
        _windows_restrict(path)
    else:
        os.chmod(path, 0o700 if path.is_dir() else 0o600)


def owner_only_problem(path: Path) -> str | None:
    """Return why `path` is not owner-only, or None if it is."""
    if is_windows():
        return _windows_problem(path)
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        return f"{path} has mode {oct(mode)}; group and others must have no access"
    return None


@cache
def _current_user_sid() -> str:
    result = _run(["whoami", "/user", "/fo", "csv", "/nh"])
    rows = list(csv.reader(io.StringIO(result)))
    if not rows or len(rows[0]) < 2:
        raise MirrorError(
            "Could not identify the current Windows user.",
            f"`whoami /user` printed: {result.strip()!r}",
            "Run the command from a normal user session and try again.",
        )
    return rows[0][1]


def _windows_restrict(path: Path) -> None:
    grant = f"*{_current_user_sid()}:(OI)(CI)F" if path.is_dir() else f"*{_current_user_sid()}:F"
    _run(["icacls", str(path), "/inheritance:r", "/grant:r", grant])


def _windows_problem(path: Path) -> str | None:
    listing = _run(["icacls", str(path)])
    if "(I)" in listing:
        return f"{path} inherits permissions from its parent folder"
    for principal in _WIDE_PRINCIPALS:
        if principal.lower() in listing.lower():
            return f"{path} grants access to {principal}"
    return None


def _run(args: list[str]) -> str:
    try:
        done = subprocess.run(args, capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise MirrorError(
            f"Could not run {args[0]}.",
            str(exc),
            "Check that the command is available and that you own the folder.",
        ) from exc
    return done.stdout


def named_path(text: str) -> Path:
    """A file or folder the owner named, as a path: `~` opened out, made absolute.

    The owner may name anything on their own computer; reading what they name is the
    purpose (docs/security/threat-model.md, "Files the owner names"). What is refused
    here is a name no file can have, so that it is said as a refusal where it was given
    and not as a fault further in. Every place that takes a path from a person comes
    through this, so there is one place to read when asking what such a path may be."""
    from mirrordimensions.errors import MirrorError

    name = text.strip()
    if not name:
        raise MirrorError("No file was named.", "", "Give its path.")
    if "\x00" in name or any(len(part) > 255 for part in Path(name).parts):
        raise MirrorError(
            "That name cannot be used.",
            "A name holds no null character and no part longer than 255 characters.",
            "Give the path as this computer shows it.",
        )
    return Path(name).expanduser().absolute()
