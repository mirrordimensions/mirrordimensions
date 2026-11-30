# SPDX-License-Identifier: Apache-2.0
"""The file a prepared engine is carried in (decision 0033).

One gzip-compressed tar, read and written as a stream:

- `about.json` first: what the engine is, so a computer it does not fit says so before
  unpacking anything large.
- `files/<name>`: small files setup would otherwise download (Lima's archive). Each is
  still checked against the mirror's own pin before it is used.
- `disk.raw`: the engine's disk.
- `check.json` last: the SHA-256 of the disk, known only once it has been written.

The check tells a damaged file from a whole one. It does not say who made the file: an
engine is trusted with everything that runs in it, so a person imports only an export they
or their own team made, and compares the checksum the export printed.
"""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any

from pydantic import BaseModel, ValidationError

from mirrordimensions.errors import MirrorError

FORMAT = 1
ABOUT, DISK, CHECK, FILES = "about.json", "disk.raw", "check.json", "files/"
_CHUNK = 4 << 20
_ZEROS = bytes(_CHUNK)

StepFn = Callable[[str], None] | None


class About(BaseModel):
    format: int = FORMAT
    made: str  # YYYY-MM-DD
    mirror: str  # the mirror's version that made it
    host_os: str
    arch: str  # the engine's: arm64 or x64
    vm_type: str
    lima: str
    guest: str
    disk_gb: int
    images: list[str]


class _Hashing:
    """A file being read, hashed and counted as it goes."""

    def __init__(self, file: IO[bytes], size: int, on_step: StepFn) -> None:
        self.file, self.size, self.on_step = file, size, on_step
        self.seen = hashlib.sha256()
        self.done = 0
        self.said = 0

    def read(self, count: int = -1) -> bytes:
        chunk = self.file.read(count)
        self.seen.update(chunk)
        self.done += len(chunk)
        tenth = self.done * 10 // max(self.size, 1)
        if self.on_step and tenth > self.said and tenth < 10:
            self.said = tenth
            self.on_step(f"  {tenth * 10}%")
        return chunk


def _add(tar: tarfile.TarFile, name: str, body: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(body)
    tar.addfile(info, io.BytesIO(body))


def pack(
    dest: Path, about: About, disk: Path, extras: dict[str, Path], on_step: StepFn = None
) -> str:
    """Write the export and return the disk's SHA-256."""
    part = dest.with_name(dest.name + ".part")
    try:
        with tarfile.open(part, "w|gz", compresslevel=1) as tar:
            tar.copybufsize = _CHUNK  # pyright: ignore[reportAttributeAccessIssue]
            _add(tar, ABOUT, about.model_dump_json(indent=2).encode())
            for name, path in sorted(extras.items()):
                tar.add(path, arcname=f"{FILES}{name}")
            info = tarfile.TarInfo(DISK)
            info.size = disk.stat().st_size
            with disk.open("rb") as file:
                reader = _Hashing(file, info.size, on_step)
                tar.addfile(info, reader)  # pyright: ignore[reportArgumentType]
            digest = reader.seen.hexdigest()
            _add(tar, CHECK, json.dumps({"sha256": digest}).encode())
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)
    return digest


def _not_an_export(src: Path, why: str) -> MirrorError:
    return MirrorError(
        f"{src} is not an engine export this version can read.",
        why,
        "Make it again with: mirror engine export <file>, on a computer with this version "
        "of the mirror.",
    )


def read_about(src: Path) -> About:
    """What an export holds, from its first entry."""
    try:
        with tarfile.open(src, "r|gz") as tar:
            first = tar.next()
            if first is None or first.name != ABOUT:
                raise _not_an_export(src, "It does not start with a description of an engine.")
            body = tar.extractfile(first)
            about = About.model_validate_json(body.read() if body else b"")
    except (OSError, tarfile.TarError, EOFError, ValidationError) as error:
        raise _not_an_export(src, str(error).splitlines()[0][:160]) from error
    if about.format != FORMAT:
        raise _not_an_export(src, f"Its format is {about.format}; this version reads {FORMAT}.")
    return about


def _write_sparse(source: Any, size: int, dest: Path, on_step: StepFn) -> str:
    """Write a disk, leaving its empty stretches unwritten, and return its SHA-256."""
    reader = _Hashing(source, size, on_step)
    with dest.open("wb") as out:
        while chunk := reader.read(_CHUNK):
            if chunk == _ZEROS[: len(chunk)]:
                out.seek(len(chunk), 1)
            else:
                out.write(chunk)
        out.truncate(size)
    return reader.seen.hexdigest()


def unpack(src: Path, disk: Path, files: Path, on_step: StepFn = None) -> tuple[About, str]:
    """Unpack an export: the disk to `disk`, its small files into `files`. The disk is
    removed again unless it matches the checksum the export ends with. Returns what the
    export says it is, and the disk's SHA-256."""
    about = read_about(src)
    digest, wanted = "", ""
    try:
        with tarfile.open(src, "r|gz") as tar:
            for member in tar:
                body = tar.extractfile(member) if member.isfile() else None
                if body is None:
                    continue
                if member.name == DISK:
                    digest = _write_sparse(body, member.size, disk, on_step)
                elif member.name == CHECK:
                    wanted = str(json.loads(body.read()).get("sha256", ""))
                elif member.name.startswith(FILES):
                    # A name only: nothing in an export chooses where a file lands.
                    name = Path(member.name).name
                    if name and member.size < 1 << 30:
                        files.mkdir(parents=True, exist_ok=True)
                        (files / name).write_bytes(body.read())
    except (OSError, tarfile.TarError, EOFError, ValueError) as error:
        disk.unlink(missing_ok=True)
        raise MirrorError(
            f"{src} could not be unpacked.",
            f"{str(error).splitlines()[0][:160]}. The file is cut short or damaged.",
            "Copy it again from where it was made, then run the import again.",
        ) from error
    if not digest or digest != wanted:
        disk.unlink(missing_ok=True)
        raise MirrorError(
            f"The engine in {src} does not match its own checksum.",
            f"The export ends with sha256:{wanted or 'none'}; the disk unpacked hashes to "
            f"sha256:{digest or 'nothing'}. The file was damaged or changed.",
            "Copy it again from where it was made. Nothing of it was kept.",
        )
    return about, digest
