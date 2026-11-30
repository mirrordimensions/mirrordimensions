# SPDX-License-Identifier: Apache-2.0
"""Container images fetched by this computer and handed to the engine.

The engine pulls its own images. On a company network it often cannot: it is given neither
the computer's proxy nor the company's certificate, on purpose. This computer usually can.
So when the engine's pull fails, this computer downloads the image from its registry and
loads it into the engine through the Docker API, the one way anything crosses to it.

What arrives is checked the same way a pull checks it. An image is pinned by the digest of
its manifest, every layer is named by its digest in that manifest, and each is hashed as it
is downloaded. A network that re-signs connections can read the download but cannot change
it unnoticed.

The archive is an OCI image layout, named so that the engine finds the image again under
the pinned reference (`name:tag@sha256:...`).
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import tarfile
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlencode, urljoin, urlsplit

from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos.tls import outbound_context

INDEX_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
)
MANIFEST_TYPES = (
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
)
ACCEPT = ", ".join((*INDEX_TYPES, *MANIFEST_TYPES))
DOCKER_HUB = "registry-1.docker.io"
_CHUNK = 1 << 20
LARGE_MB = 50
_CHALLENGE = re.compile(r'(\w+)="([^"]*)"')

StepFn = Callable[[str], None] | None


@dataclass(frozen=True)
class Reference:
    """Where an image is: its registry, repository, tag and pinned digest."""

    registry: str  # the host to ask
    repository: str
    tag: str
    digest: str  # "sha256:..." or "" when the image is named by tag alone
    name: str  # as the engine knows it: docker.io/library/alpine:3.22


def parse(image: str) -> Reference:
    """`alpine:3.22`, `quay.io/cilium/tetragon:v1.8.0@sha256:...` and the like."""
    rest, _, digest = image.partition("@")
    first, slash, remainder = rest.partition("/")
    if slash and ("." in first or ":" in first or first == "localhost"):
        domain, path = first, remainder
    else:
        domain, path = "docker.io", rest
    repository, colon, tag = path.rpartition(":")
    if not colon or "/" in tag:
        repository, tag = path, "latest"
    if domain == "docker.io" and "/" not in repository:
        repository = f"library/{repository}"
    return Reference(
        registry=DOCKER_HUB if domain == "docker.io" else domain,
        repository=repository,
        tag=tag,
        digest=digest,
        name=f"{domain}/{repository}:{tag}",
    )


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None  # followed by hand, so a registry's token never reaches another host


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(
        _NoRedirect, urllib.request.HTTPSHandler(context=outbound_context())
    )


class Registry:
    """One registry, asked for one repository's manifests and blobs without signing in."""

    def __init__(
        self,
        ref: Reference,
        base: str | None = None,
        opener: urllib.request.OpenerDirector | None = None,
        timeout: float = 60,
    ) -> None:
        self.ref = ref
        self.base = base or f"https://{ref.registry}"
        self.opener = opener or _opener()
        self.timeout = timeout
        self.token = ""

    def _open(self, url: str, accept: str, authorized: bool = True, hops: int = 0) -> Any:
        headers = {"Accept": accept, "User-Agent": "mirror"}
        if authorized and self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(url, headers=headers)  # noqa: S310
        try:
            return self.opener.open(request, timeout=self.timeout)
        except urllib.error.HTTPError as error:
            if error.code in (301, 302, 303, 307, 308) and hops < 5:
                there = urljoin(url, error.headers.get("Location", ""))
                same = urlsplit(there).netloc == urlsplit(self.base).netloc
                return self._open(there, accept, authorized and same, hops + 1)
            challenge = error.headers.get("WWW-Authenticate", "")
            if error.code == 401 and authorized and not self.token and "Bearer" in challenge:
                self.token = self._token(challenge)
                return self._open(url, accept, True, hops)
            raise

    def _token(self, challenge: str) -> str:
        asked = dict(_CHALLENGE.findall(challenge))
        realm = asked.pop("realm", "")
        if not realm.startswith(("https://", "http://")):
            raise OSError(f"the registry named no place to ask for access ({challenge[:80]})")
        asked.setdefault("scope", f"repository:{self.ref.repository}:pull")
        request = urllib.request.Request(  # noqa: S310
            f"{realm}?{urlencode(asked)}", headers={"User-Agent": "mirror"}
        )
        with self.opener.open(request, timeout=self.timeout) as answer:
            data = json.loads(answer.read())
        return str(data.get("token") or data.get("access_token") or "")

    def manifest(self, reference: str) -> tuple[bytes, str]:
        """A manifest or index by tag or digest: its bytes and its media type."""
        url = f"{self.base}/v2/{self.ref.repository}/manifests/{reference}"
        with self._open(url, ACCEPT) as answer:
            body = cast(bytes, answer.read())
            kind = str(answer.headers.get("Content-Type", "")).split(";")[0].strip()
        if reference.startswith("sha256:"):
            _must_match(reference, hashlib.sha256(body).hexdigest(), "a manifest")
        return body, kind or str(json.loads(body).get("mediaType", ""))

    def blob(self, digest: str, dest: Path) -> None:
        """One layer or configuration, hashed as it arrives. A whole file already there
        is checked and kept."""
        if dest.is_file() and _sha256(dest) == digest.removeprefix("sha256:"):
            return
        url = f"{self.base}/v2/{self.ref.repository}/blobs/{digest}"
        seen = hashlib.sha256()
        part = dest.with_name(dest.name + ".part")
        with self._open(url, "*/*") as answer, part.open("wb") as out:
            while chunk := answer.read(_CHUNK):
                seen.update(chunk)
                out.write(chunk)
        if f"sha256:{seen.hexdigest()}" != digest:
            part.unlink(missing_ok=True)
        _must_match(digest, seen.hexdigest(), "a layer")
        part.replace(dest)


def _sha256(path: Path) -> str:
    seen = hashlib.sha256()
    with path.open("rb") as file:
        while chunk := file.read(_CHUNK):
            seen.update(chunk)
    return seen.hexdigest()


def _must_match(wanted: str, got: str, what: str) -> None:
    if wanted.removeprefix("sha256:") != got:
        raise MirrorError(
            f"The registry sent {what} that is not the one asked for.",
            f"Asked for {wanted}; what arrived hashes to sha256:{got}. The download was "
            "damaged or changed on the way, and nothing of it was kept.",
            "Run it again. If it repeats on this network, fetch on another one.",
        )


def _for_platform(index: dict[str, Any], arch: str) -> dict[str, Any]:
    """The entry of an index for Linux on one architecture."""
    for entry in cast(list[dict[str, Any]], index.get("manifests", [])):
        platform = cast(dict[str, Any], entry.get("platform") or {})
        if platform.get("os") == "linux" and platform.get("architecture") == arch:
            return entry
    raise MirrorError(
        f"The image has no build for linux/{arch}.",
        "Its index lists other platforms only.",
        "Check the image's pin in the mirror; this is not something a network causes.",
    )


def fetch(
    image: str,
    arch: str,
    folder: Path,
    on_step: StepFn = None,
    registry: Registry | None = None,
) -> Path:
    """Download one image for linux/`arch` into `folder` and return the archive to load.

    `arch` is Docker's name for it: arm64 or amd64."""
    ref = parse(image)
    source = registry or Registry(ref)
    blobs = folder / "blobs" / "sha256"
    blobs.mkdir(parents=True, exist_ok=True)

    def keep(body: bytes) -> str:
        digest = hashlib.sha256(body).hexdigest()
        (blobs / digest).write_bytes(body)
        return f"sha256:{digest}"

    try:
        top, kind = source.manifest(ref.digest or ref.tag)
        top_digest = keep(top)
        manifest = top
        if kind in INDEX_TYPES:
            entry = _for_platform(json.loads(top), arch)
            manifest, _kind = source.manifest(str(entry["digest"]))
            keep(manifest)
        parts = json.loads(manifest)
        wanted = [parts["config"], *parts.get("layers", [])]
        for number, part in enumerate(wanted, 1):
            size = int(part.get("size", 0)) // 2**20
            if on_step and size >= LARGE_MB:  # the small ones pass in a moment
                on_step(f"  part {number} of {len(wanted)}: {size} MB")
            digest = str(part["digest"])
            source.blob(digest, blobs / digest.removeprefix("sha256:"))
    except (OSError, ValueError, KeyError) as error:
        raise MirrorError(
            f"This computer could not download {ref.name} from {ref.registry}.",
            str(error)[:200],
            "Run: mirror engine network, to see what this network allows.",
        ) from error
    index = {
        "schemaVersion": 2,
        "mediaType": INDEX_TYPES[0],
        "manifests": [
            {
                "mediaType": kind,
                "digest": top_digest,
                "size": len(top),
                # The name the engine files the image under; with the digest above, the
                # pinned reference then finds it.
                "annotations": {
                    "io.containerd.image.name": ref.name,
                    "org.opencontainers.image.ref.name": ref.tag,
                },
            }
        ],
    }
    archive = folder / "image.tar"
    with tarfile.open(archive, "w") as tar:
        _add(tar, "oci-layout", b'{"imageLayoutVersion":"1.0.0"}')
        _add(tar, "index.json", json.dumps(index).encode())
        for blob in sorted(blobs.iterdir()):
            if blob.is_file() and not blob.name.endswith(".part"):
                tar.add(blob, arcname=f"blobs/sha256/{blob.name}")
    return archive


def _add(tar: tarfile.TarFile, name: str, body: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(body)
    tar.addfile(info, io.BytesIO(body))
