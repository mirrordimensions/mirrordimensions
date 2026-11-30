# SPDX-License-Identifier: Apache-2.0
"""A prepared engine carried in a file (decision 0033): the file says what it holds, the
disk in it is checked, and a cleaned copy holds nothing of a person's worlds."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import tarfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from docker.errors import ImageNotFound
from ruamel.yaml import YAML
from typer.testing import CliRunner

from mirrordimensions.cli.app import app
from mirrordimensions.engine import lima, portable, prepared
from mirrordimensions.engine.base import Resources
from mirrordimensions.errors import MirrorError
from mirrordimensions.service import engine as service

ABOUT = portable.About(
    made="2026-11-30",
    mirror="0.1.0",
    host_os="macos",
    arch="arm64",
    vm_type="vz",
    lima="2.3.0",
    guest="Ubuntu 26.04.1 LTS",
    disk_gb=40,
    images=["gitea/gitea:28.4.0-rootless@sha256:15ab", "alpine:3.22"],
)


def _disk(tmp_path: Path) -> Path:
    """A small disk with data at both ends and a long empty stretch between."""
    disk = tmp_path / "disk"
    with disk.open("wb") as file:
        file.write(b"boot sector " * 1000)
        file.seek(24 << 20)
        file.write(b"last blocks " * 1000)
    return disk


def _export(tmp_path: Path) -> tuple[Path, str, Path]:
    disk = _disk(tmp_path)
    extra = tmp_path / "lima-2.3.0-Darwin-arm64.tar.gz"
    extra.write_bytes(b"lima archive")
    dest = tmp_path / "engine.mdx"
    digest = portable.pack(dest, ABOUT, disk, {extra.name: extra})
    return dest, digest, disk


def test_an_export_says_what_it_holds_before_anything_is_unpacked(tmp_path: Path) -> None:
    dest, digest, disk = _export(tmp_path)
    assert digest == hashlib.sha256(disk.read_bytes()).hexdigest()
    assert portable.read_about(dest) == ABOUT
    with tarfile.open(dest, "r|gz") as tar:
        names = [member.name for member in tar]
    assert names[0] == portable.ABOUT and names[-1] == portable.CHECK
    # The empty stretch costs almost nothing to carry.
    assert dest.stat().st_size < disk.stat().st_size // 20
    assert not list(tmp_path.glob("*.part"))


def test_the_disk_comes_back_whole_and_its_empty_stretches_stay_empty(tmp_path: Path) -> None:
    dest, digest, disk = _export(tmp_path)
    out, files = tmp_path / "in" / "disk.raw", tmp_path / "in" / "files"
    out.parent.mkdir()
    said: list[str] = []
    about, got = portable.unpack(dest, out, files, said.append)
    assert about == ABOUT and got == digest
    assert out.read_bytes() == disk.read_bytes()
    assert (files / "lima-2.3.0-Darwin-arm64.tar.gz").read_bytes() == b"lima archive"
    if hasattr(out.stat(), "st_blocks") and out.stat().st_blocks:
        assert out.stat().st_blocks * 512 < out.stat().st_size  # sparse where the system allows
    assert said and all(line.strip().endswith("%") for line in said)


def _rewrite(src: Path, dest: Path, change: Any) -> None:
    """Copy an export, letting `change` replace or add entries."""
    with tarfile.open(src, "r|gz") as old, tarfile.open(dest, "w|gz") as new:
        for member in old:
            body = old.extractfile(member)
            data = body.read() if body else b""
            for name, content in change(member.name, data):
                info = tarfile.TarInfo(name)
                info.size = len(content)
                new.addfile(info, io.BytesIO(content))


def test_a_changed_disk_is_refused_and_not_kept(tmp_path: Path) -> None:
    dest, _digest, _disk_file = _export(tmp_path)
    bad = tmp_path / "bad.mdx"

    def flip(name: str, data: bytes) -> list[tuple[str, bytes]]:
        return [(name, b"X" + data[1:] if name == portable.DISK else data)]

    _rewrite(dest, bad, flip)
    out = tmp_path / "disk.raw"
    with pytest.raises(MirrorError, match="does not match its own checksum"):
        portable.unpack(bad, out, tmp_path / "files")
    assert not out.exists()
    # Cut short on the way: the same, said as damage.
    short = tmp_path / "short.mdx"
    short.write_bytes(dest.read_bytes()[: dest.stat().st_size // 2])
    with pytest.raises(MirrorError, match="could not be unpacked"):
        portable.unpack(short, out, tmp_path / "files")
    assert not out.exists()


def test_nothing_in_an_export_chooses_where_a_file_lands(tmp_path: Path) -> None:
    dest, _digest, _disk_file = _export(tmp_path)
    sly = tmp_path / "sly.mdx"

    def add(name: str, data: bytes) -> list[tuple[str, bytes]]:
        if name == portable.DISK:
            return [(f"{portable.FILES}../../escaped.txt", b"outside"), (name, data)]
        return [(name, data)]

    _rewrite(dest, sly, add)
    files = tmp_path / "deep" / "files"
    portable.unpack(sly, tmp_path / "disk.raw", files)
    assert (files / "escaped.txt").read_bytes() == b"outside"
    assert (
        not (tmp_path / "escaped.txt").exists() and not (tmp_path / "deep" / "escaped.txt").exists()
    )


def test_a_file_that_is_not_an_export_is_said_to_be_one(tmp_path: Path) -> None:
    text = tmp_path / "notes.mdx"
    text.write_text("not an archive", encoding="utf-8")
    with pytest.raises(MirrorError, match="not an engine export"):
        portable.read_about(text)
    other = tmp_path / "other.mdx"
    with tarfile.open(other, "w|gz") as tar:
        info = tarfile.TarInfo("readme.txt")
        info.size = 2
        tar.addfile(info, io.BytesIO(b"hi"))
    with pytest.raises(MirrorError, match="does not start with a description"):
        portable.read_about(other)
    newer = tmp_path / "newer.mdx"
    with tarfile.open(newer, "w|gz") as tar:
        body = ABOUT.model_copy(update={"format": 9}).model_dump_json().encode()
        info = tarfile.TarInfo(portable.ABOUT)
        info.size = len(body)
        tar.addfile(info, io.BytesIO(body))
    with pytest.raises(MirrorError, match="format is 9"):
        portable.read_about(newer)
    with gzip.open(newer) as real:  # a real gzip file, refused for what it holds
        assert real.read(1)


def test_an_export_for_another_kind_of_computer_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(prepared, "host_os", lambda: "macos")
    monkeypatch.setattr(prepared, "host_arch", lambda: "arm64")
    prepared.check_fits(ABOUT, tmp_path / "engine.mdx")
    intel = ABOUT.model_copy(update={"arch": "x64"})
    with pytest.raises(MirrorError, match="made for macos on x64"):
        prepared.check_fits(intel, tmp_path / "engine.mdx")


def test_exporting_is_refused_where_it_is_not_built(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prepared, "host_os", lambda: "linux")
    with pytest.raises(MirrorError, match="macOS only for now") as caught:
        prepared.export(lima.LimaEngine(Path("unused")), Path("engine.mdx"), [])
    assert "mirror engine setup" in caught.value.fix
    monkeypatch.setattr(prepared, "host_os", lambda: "macos")
    with pytest.raises(MirrorError, match="macOS only for now"):
        prepared.export(object(), Path("engine.mdx"), [])


def test_an_engine_can_start_from_a_prepared_disk(tmp_path: Path) -> None:
    disk = tmp_path / "prepared-engine.raw"
    text = lima.render_config(
        Resources(cpus=2, memory_gb=4, disk_gb=40), "aarch64", "vz", prepared=disk
    )
    loaded = YAML(typ="safe").load(text)  # pyright: ignore[reportUnknownMemberType]
    # No pinned digest: the disk is an engine's own, checked when the export was unpacked.
    assert loaded["images"] == [{"location": str(disk), "arch": "aarch64"}]
    assert loaded["mounts"] == [] and loaded["propagateProxyEnv"] is False


class _Thing:
    def __init__(self, name: str, gone: list[str], **attrs: Any) -> None:
        self.name, self.id, self._gone, self.attrs = name, name, gone, attrs

    def remove(self, **_kwargs: Any) -> None:
        self._gone.append(self.name)


class _Images:
    def __init__(self, held: dict[str, _Thing], gone: list[str]) -> None:
        self.held, self.gone = held, gone

    def get(self, name: str) -> _Thing:
        if name not in self.held:
            raise ImageNotFound(name)
        return self.held[name]

    def list(self, **_kwargs: Any) -> list[_Thing]:
        return list({id(image): image for image in self.held.values()}.values())

    def remove(self, name: str, **_kwargs: Any) -> None:
        self.gone.append(name)

    def prune(self, **_kwargs: Any) -> None:
        self.gone.append("dangling")


def test_a_cleaned_copy_keeps_only_the_pinned_images() -> None:
    gone: list[str] = []
    pinned = _Thing("pinned", gone, RepoTags=[], RepoDigests=["gitea/gitea@sha256:15ab"])
    base = _Thing("base", gone, RepoTags=["workstation-browser:base"], RepoDigests=[])
    world = _Thing("world", gone, RepoTags=["workstation-browser:w-4821"], RepoDigests=[])
    agent = _Thing("agent", gone, RepoTags=[], RepoDigests=[])
    images = _Images(
        {
            "gitea/gitea:28.4.0-rootless@sha256:15ab": pinned,
            "workstation-browser:base": base,
            "workstation-browser:w-4821": world,
            "agent": agent,
        },
        gone,
    )
    client = SimpleNamespace(
        containers=SimpleNamespace(list=lambda **_k: [_Thing("edge-proxy-02", gone)]),
        volumes=SimpleNamespace(list=lambda: [_Thing("snapshot-1", gone)]),
        networks=SimpleNamespace(list=lambda: [_Thing("bridge", gone), _Thing("corp-lan", gone)]),
        images=images,
        api=SimpleNamespace(prune_builds=lambda **_k: gone.append("build cache")),
    )
    docker: Any = SimpleNamespace(_client=client)
    keep = ["gitea/gitea:28.4.0-rootless@sha256:15ab", "workstation-browser:base", "not/here:1"]
    kept = prepared.clean_images(docker, keep)
    assert kept == ["gitea/gitea:28.4.0-rootless@sha256:15ab", "workstation-browser:base"]
    # The stopped gateway (it holds the provider's key), the volumes and the world's own
    # images go; Docker's built-in networks and the pinned images stay.
    assert gone == [
        "edge-proxy-02",
        "snapshot-1",
        "corp-lan",
        "workstation-browser:w-4821",
        "agent",
        "dangling",
        "build cache",
    ]


def test_the_clean_up_removes_the_account_the_logs_and_the_keys() -> None:
    for part in ("userdel -r -f", "ssh_host_", "cloud-init clean", "/etc/machine-id", "poweroff"):
        assert part in prepared.CLEAN
    compile(prepared.CLEAN, "clean", "exec")


def test_the_import_command_shows_the_export_and_asks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest, digest, _disk_file = _export(tmp_path)
    run = CliRunner()
    asked: list[tuple[Path, str | None]] = []

    def importing(
        src: Path, _resources: object, on_step: object = None, sha256: str | None = None
    ) -> Any:
        asked.append((src, sha256))
        raise MirrorError("stopped here", "the test goes no further", "nothing to do")

    monkeypatch.setattr(service, "import_engine", importing)
    declined = run.invoke(app, ["--no-color", "engine", "import", str(dest)], input="n\n")
    assert declined.exit_code == 1 and asked == []
    assert "exported on 2026-11-30" in declined.output and "your own team" in declined.output
    run.invoke(app, ["engine", "import", str(dest), "--sha256", digest, "--yes"])
    assert asked == [(dest, digest)]
    missing = run.invoke(app, ["engine", "import", str(tmp_path / "none.mdx"), "--yes"])
    assert missing.exit_code != 0 and len(asked) == 1


def test_an_export_never_overwrites_a_file(tmp_path: Path) -> None:
    there = tmp_path / "engine.mdx"
    there.write_bytes(b"kept")
    with pytest.raises(MirrorError, match="already exists"):
        service.export_engine(there)
    assert there.read_bytes() == b"kept"
    assert json.loads(ABOUT.model_dump_json())["format"] == portable.FORMAT
