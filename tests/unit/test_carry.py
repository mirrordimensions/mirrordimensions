# SPDX-License-Identifier: Apache-2.0
"""Images downloaded by this computer for the engine: asked of a stand-in registry on this
machine, checked against their digests, and packed so the engine finds them again."""

from __future__ import annotations

import hashlib
import json
import tarfile
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from docker.errors import APIError

from mirrordimensions.engine import carry
from mirrordimensions.errors import MirrorError
from mirrordimensions.service import engine as service

REPO = "northfield/ledger"
TOKEN = "t-0451"


def _digest(body: bytes) -> str:
    return "sha256:" + hashlib.sha256(body).hexdigest()


def _manifest(arch: str) -> tuple[bytes, dict[str, bytes]]:
    config = json.dumps({"architecture": arch, "os": "linux"}).encode()
    layer = f"layer for {arch}".encode() * 50
    blobs = {_digest(config): config, _digest(layer): layer}
    body = json.dumps(
        {
            "schemaVersion": 2,
            "mediaType": carry.MANIFEST_TYPES[0],
            "config": {"digest": _digest(config), "size": len(config)},
            "layers": [{"digest": _digest(layer), "size": len(layer)}],
        }
    ).encode()
    return body, blobs


class Stand(BaseHTTPRequestHandler):
    """A registry that wants a token, serves an index for two platforms, and sends layer
    downloads to another address, as registries with a content network do."""

    manifests: ClassVar[dict[str, tuple[bytes, str]]] = {}
    blobs: ClassVar[dict[str, bytes]] = {}
    elsewhere: ClassVar[str] = ""
    seen: ClassVar[list[tuple[str, str, bool]]] = []
    damage: ClassVar[set[str]] = set()

    def log_message(self, format: str, *args: Any) -> None:
        return None

    def _send(self, status: int, body: bytes = b"", **headers: str) -> None:
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key.replace("_", "-"), value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        signed = self.headers.get("Authorization") == f"Bearer {TOKEN}"
        port = self.server.server_address[1]
        Stand.seen.append((str(port), self.path.split("?")[0], "Authorization" in self.headers))
        if self.path.startswith("/token"):
            self._send(200, json.dumps({"token": TOKEN}).encode())
        elif self.path.startswith("/cdn/"):
            digest = self.path.removeprefix("/cdn/")
            body = Stand.blobs[digest]
            self._send(200, body[:-1] + b"!" if digest in Stand.damage else body)
        elif not signed:
            here = f"http://127.0.0.1:{port}/token"
            ask = f'Bearer realm="{here}",service="registry.northfield"'
            self._send(401, WWW_Authenticate=ask)
        elif "/manifests/" in self.path:
            found = Stand.manifests.get(self.path.rsplit("/", 1)[1])
            if found is None:
                self._send(404)
            else:
                self._send(200, found[0], Content_Type=found[1])
        elif "/blobs/" in self.path:
            # Only a digest this stand holds is sent on, never what the request named.
            wanted = self.path.rsplit("/", 1)[1]
            digest = next((d for d in Stand.blobs if d == wanted), None)
            if digest is None:
                self._send(404)
            else:
                self._send(307, Location=f"{Stand.elsewhere}/cdn/{digest}")
        else:
            self._send(404)


@pytest.fixture
def registry() -> Iterator[SimpleNamespace]:
    servers = [ThreadingHTTPServer(("127.0.0.1", 0), Stand) for _ in range(2)]
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    arm, arm_blobs = _manifest("arm64")
    amd, amd_blobs = _manifest("amd64")
    index = json.dumps(
        {
            "schemaVersion": 2,
            "mediaType": carry.INDEX_TYPES[0],
            "manifests": [
                {"digest": _digest(amd), "platform": {"os": "linux", "architecture": "amd64"}},
                {"digest": _digest(arm), "platform": {"os": "linux", "architecture": "arm64"}},
                {"digest": _digest(b"x"), "platform": {"os": "unknown", "architecture": "unknown"}},
            ],
        }
    ).encode()
    Stand.manifests = {
        _digest(index): (index, carry.INDEX_TYPES[0]),
        "4.2": (index, carry.INDEX_TYPES[0]),
        _digest(arm): (arm, carry.MANIFEST_TYPES[0]),
        _digest(amd): (amd, carry.MANIFEST_TYPES[0]),
    }
    Stand.blobs = arm_blobs | amd_blobs
    Stand.elsewhere = f"http://127.0.0.1:{servers[1].server_address[1]}"
    Stand.seen, Stand.damage = [], set()
    base = f"http://127.0.0.1:{servers[0].server_address[1]}"
    image = f"registry.northfield/{REPO}:4.2@{_digest(index)}"
    yield SimpleNamespace(
        base=base,
        image=image,
        index=index,
        arm=arm,
        arm_blobs=arm_blobs,
        ports=[str(s.server_address[1]) for s in servers],
    )
    for server in servers:
        server.shutdown()
        server.server_close()


def _source(registry: SimpleNamespace, image: str | None = None) -> carry.Registry:
    return carry.Registry(carry.parse(image or registry.image), base=registry.base, timeout=5)


def test_references_name_the_registry_the_repository_and_the_pin() -> None:
    plain = carry.parse("alpine:3.22")
    assert (plain.registry, plain.repository, plain.tag, plain.digest) == (
        carry.DOCKER_HUB,
        "library/alpine",
        "3.22",
        "",
    )
    assert plain.name == "docker.io/library/alpine:3.22"
    pinned = carry.parse("gitea/gitea:28.4.0-rootless@sha256:15ab")
    assert (pinned.repository, pinned.tag, pinned.digest) == (
        "gitea/gitea",
        "28.4.0-rootless",
        "sha256:15ab",
    )
    other = carry.parse("quay.io/cilium/tetragon:v1.8.0@sha256:5ed9")
    assert (other.registry, other.repository) == ("quay.io", "cilium/tetragon")
    assert other.name == "quay.io/cilium/tetragon:v1.8.0"
    local = carry.parse("localhost:5000/tools/probe")
    assert (local.registry, local.repository, local.tag) == (
        "localhost:5000",
        "tools/probe",
        "latest",
    )


def test_an_image_is_downloaded_for_one_platform_and_packed_for_the_engine(
    registry: SimpleNamespace, tmp_path: Path
) -> None:
    archive = carry.fetch(registry.image, "arm64", tmp_path / "work", registry=_source(registry))
    with tarfile.open(archive) as tar:
        names = set(tar.getnames())
        index = json.loads(tar.extractfile("index.json").read())  # type: ignore[union-attr]
        layout = json.loads(tar.extractfile("oci-layout").read())  # type: ignore[union-attr]
        held = {
            name.rsplit("/", 1)[1]: tar.extractfile(name).read()  # type: ignore[union-attr]
            for name in names
            if name.startswith("blobs/sha256/")
        }
    assert layout == {"imageLayoutVersion": "1.0.0"}
    # The engine files the image under its name, and the pinned digest then finds it.
    (entry,) = index["manifests"]
    assert entry["digest"] == _digest(registry.index) and entry["size"] == len(registry.index)
    assert entry["annotations"]["io.containerd.image.name"] == f"registry.northfield/{REPO}:4.2"
    # The index, the arm64 manifest and its two parts; nothing of the other platform.
    wanted = {_digest(registry.index), _digest(registry.arm), *registry.arm_blobs}
    assert {f"sha256:{name}" for name in held} == wanted
    assert all(_digest(body) == f"sha256:{name}" for name, body in held.items())


def test_the_registry_s_token_never_goes_to_another_host(
    registry: SimpleNamespace, tmp_path: Path
) -> None:
    carry.fetch(registry.image, "amd64", tmp_path / "work", registry=_source(registry))
    first, second = registry.ports
    asked = [(port, path) for port, path, _signed in Stand.seen]
    assert (first, "/token") in asked
    elsewhere = [signed for port, _path, signed in Stand.seen if port == second]
    assert len(elsewhere) == 2 and not any(elsewhere)
    manifests = [signed for port, path, signed in Stand.seen if "/manifests/" in path]
    assert manifests[0] is False and all(manifests[1:])  # asked once without, then signed


def test_a_part_changed_on_the_way_is_refused_and_not_kept(
    registry: SimpleNamespace, tmp_path: Path
) -> None:
    layer = max(registry.arm_blobs, key=lambda d: len(registry.arm_blobs[d]))
    Stand.damage = {layer}
    work = tmp_path / "work"
    with pytest.raises(MirrorError, match="not the one asked for"):
        carry.fetch(registry.image, "arm64", work, registry=_source(registry))
    blobs = work / "blobs" / "sha256"
    assert not (blobs / layer.removeprefix("sha256:")).exists()
    assert not list(blobs.glob("*.part"))
    # The next try keeps the parts that arrived whole and fetches only the rest.
    Stand.damage, Stand.seen = set(), []
    carry.fetch(registry.image, "arm64", work, registry=_source(registry))
    assert [path for _port, path, _signed in Stand.seen if path.startswith("/cdn/")] == [
        f"/cdn/{layer}"
    ]


def test_a_manifest_that_is_not_the_pinned_one_is_refused(
    registry: SimpleNamespace, tmp_path: Path
) -> None:
    wrong = _digest(b"some other image")
    Stand.manifests[wrong] = (registry.index, carry.INDEX_TYPES[0])
    image = f"registry.northfield/{REPO}:4.2@{wrong}"
    with pytest.raises(MirrorError, match="not the one asked for"):
        carry.fetch(image, "arm64", tmp_path / "work", registry=_source(registry, image))


def test_what_cannot_be_downloaded_is_said_plainly(
    registry: SimpleNamespace, tmp_path: Path
) -> None:
    with pytest.raises(MirrorError, match="no build for linux/riscv64"):
        carry.fetch(registry.image, "riscv64", tmp_path / "a", registry=_source(registry))
    missing = f"registry.northfield/{REPO}:9.9"
    with pytest.raises(MirrorError, match="could not download") as caught:
        carry.fetch(missing, "arm64", tmp_path / "b", registry=_source(registry, missing))
    assert "mirror engine network" in caught.value.fix
    # An image named by tag alone is taken as the registry gives it, as a pull does.
    tagged = f"registry.northfield/{REPO}:4.2"
    assert carry.fetch(
        tagged, "arm64", tmp_path / "c", registry=_source(registry, tagged)
    ).is_file()


class _Engine:
    name = "lima"

    def status(self) -> SimpleNamespace:
        return SimpleNamespace(state="running", arch="arm64")

    def docker_endpoint(self) -> str:
        return "unused"


class _Docker:
    """An engine that holds one image and cannot pull any."""

    loaded: ClassVar[list[str]] = []

    def __init__(self, _endpoint: object) -> None:
        return None

    def image_arch(self, image: str) -> str | None:
        return "amd64" if image.startswith("held/") else None

    def pull(self, image: str, platform: str | None = None) -> None:
        raise APIError("tls: failed to verify certificate: x509: unknown authority")

    def load(self, archive: Path) -> None:
        _Docker.loaded.append(archive.parent.name)


def test_fetch_falls_back_to_this_computer_when_the_engine_cannot_pull(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mirrordimensions.agents import browser
    from mirrordimensions.engine import docker_api

    wanted = [
        ("held/app:1@sha256:aa", "linux/amd64"),
        ("northfield/ledger:4.2@sha256:bb", None),
        ("northfield/ledger:4.2@sha256:bb", "linux/amd64"),
        ("northfield/blocked:1@sha256:cc", None),
    ]
    asked: list[tuple[str, str]] = []

    def fetch(image: str, arch: str, folder: Path, _on_step: object) -> Path:
        asked.append((image.split("@")[0], arch))
        if "blocked" in image:
            raise MirrorError("could not", "the proxy refused it (403)", "ask")
        folder.mkdir(parents=True)
        (folder / "image.tar").write_bytes(b"archive")
        return folder / "image.tar"

    _Docker.loaded = []
    monkeypatch.setattr(service, "get_engine", lambda: _Engine())
    monkeypatch.setattr(service, "world_images", lambda: wanted)
    monkeypatch.setattr(service, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(service.carry, "fetch", fetch)
    monkeypatch.setattr(docker_api, "Docker", _Docker)
    monkeypatch.setattr(browser, "ensure_base", lambda _docker: False)
    said: list[str] = []
    report = service.fetch_engine(said.append)
    outcomes = [(item.name, item.outcome) for item in report.items]
    assert outcomes == [
        ("held/app:1 (linux/amd64)", "here"),
        ("northfield/ledger:4.2", "fetched"),
        ("northfield/ledger:4.2 (linux/amd64)", "fetched"),
        ("northfield/blocked:1", "failed"),
    ]
    # The engine's own architecture unless the image is pinned to another.
    assert asked == [
        ("northfield/ledger:4.2", "arm64"),
        ("northfield/ledger:4.2", "amd64"),
        ("northfield/blocked:1", "arm64"),
    ]
    assert report.items[1].detail == service.CARRIED and len(_Docker.loaded) == 2
    failed = report.items[3].detail
    assert "unknown authority" in failed and "the proxy refused it (403)" in failed
    assert not report.complete
    assert any("downloading northfield/ledger:4.2 on this computer" in line for line in said)
    # What was loaded is not kept on this computer.
    assert not any((tmp_path / "downloads" / "images").iterdir())
