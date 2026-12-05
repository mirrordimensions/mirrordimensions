# SPDX-License-Identifier: Apache-2.0
"""Engine service functions (host-level, not per project)."""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel

from mirrordimensions.engine import carry, portable, prepared
from mirrordimensions.engine.base import EngineStatus, Resources, UpdateOutcome
from mirrordimensions.engine.checks import CheckResult, run_checks
from mirrordimensions.engine.lima import LimaEngine, default_resources
from mirrordimensions.engine.netcheck import NetworkReport, engine_advice, from_engine
from mirrordimensions.engine.netcheck import check as check_hosts
from mirrordimensions.engine.registry import DriverName, get_engine, remember
from mirrordimensions.engine.wsl import WslEngine
from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos import preflight as host
from mirrordimensions.hostos.awake import keep_awake
from mirrordimensions.hostos.dirs import data_dir, engine_vm_dir

if TYPE_CHECKING:
    from mirrordimensions.engine.docker_api import Docker

StepFn = Callable[[str], None] | None


class PreflightReport(BaseModel):
    items: list[host.Item]

    @property
    def clear(self) -> bool:
        return all(item.outcome != "fail" for item in self.items)


def preflight(
    resources: Resources | None = None, driver: DriverName | None = None
) -> PreflightReport:
    """Whether this computer can hold an engine: asked before setup downloads anything, so
    a locked-down computer says so at the start and not half-way through."""
    wanted = resources or default_resources()
    name = get_engine(driver).name
    found = [
        host.virtualization(name),
        host.rosetta(),
        host.disk(engine_vm_dir(), wanted.disk_gb),
        host.memory_item(host.total_memory_gb(), wanted.memory_gb),
        host.network_client_item(host.network_clients(host.process_names())),
    ]
    return PreflightReport(items=[item for item in found if item is not None])


def _preflight_or_stop(resources: Resources | None, driver: DriverName | None, say: StepFn) -> None:
    """Before a first setup: stop on what cannot work, and say what may get in the way."""
    report = preflight(resources, driver)
    stopped = [item for item in report.items if item.outcome == "fail"]
    if stopped:
        raise MirrorError(
            "This computer cannot hold an engine yet.",
            " ".join(f"{item.name}: {item.detail}." for item in stopped),
            " ".join(item.fix for item in stopped) + " To see every check: mirror engine preflight",
        )
    for item in report.items:
        if item.outcome in ("warn", "note") and say:
            say(f"{item.outcome}  {item.name}: {item.detail}. {item.fix}")


def setup_engine(
    resources: Resources | None = None,
    driver: DriverName | None = None,
    on_step: StepFn = None,
    experimental: bool = False,
    microvm: bool = False,
) -> EngineStatus:
    engine = get_engine(driver)
    if engine.status().state == "absent":
        _preflight_or_stop(resources, driver, on_step)
    with keep_awake("Setting up the engine"):
        if isinstance(engine, WslEngine):
            status = engine.setup(
                resources or default_resources(),
                on_step,
                experimental=experimental,
                microvm=microvm,
            )
        elif isinstance(engine, LimaEngine):
            status = engine.setup(resources or default_resources(), on_step, microvm=microvm)
        else:
            if microvm:
                raise MirrorError(
                    "The host driver does not set up microVMs.",
                    "On a Linux host, install Kata Containers yourself, or use the lima driver.",
                    "Run: mirror engine setup --driver lima --microvm",
                )
            status = engine.setup(resources or default_resources(), on_step)
    remember(engine.name)  # type: ignore[arg-type]
    return status


def engine_status() -> EngineStatus:
    return get_engine().status()


def start_engine(on_step: StepFn = None) -> EngineStatus:
    return get_engine().start(on_step)


def stop_engine() -> None:
    get_engine().stop()


def destroy_engine() -> None:
    get_engine().destroy()


class UnusedImage(BaseModel):
    name: str
    size_bytes: int


class Cleaned(BaseModel):
    """Images in the engine that nothing kept needs: found, and removed when asked to."""

    images: list[UnusedImage]
    freed_bytes: int
    volumes: int = 0  # nameless volumes no container uses, left by removed containers
    removed: bool


def clean_engine(keep: list[str], *, remove: bool) -> Cleaned:
    """Find the images the engine holds that are not needed, and with `remove` take them
    out. Needed: every image the mirror pins for a world, the images named in `keep` (a
    world's own: its agents' and its browser's), and any image a container was made from.
    What goes is what removed agents and other worlds left; an agent's image is built
    again the next time that agent is checked or run. Nameless volumes that no container
    uses go too: an image's own declaration made them, and nothing can reach them again."""
    from mirrordimensions.agents.browser import BASE_TAG
    from mirrordimensions.engine.docker_api import Docker

    engine = get_engine()
    status = engine.status()
    if status.state != "running":
        raise MirrorError(
            "The engine is not running.",
            f"Its state is {status.state}; its images are listed by a running engine.",
            "Run: mirror engine start",
        )
    docker = Docker(engine.docker_endpoint())
    wanted = [image for image, _platform in world_images()] + [BASE_TAG, *keep]
    held = {docker.image_id(image) for image in dict.fromkeys(wanted)} | docker.images_in_use()
    found: list[tuple[str, UnusedImage]] = []
    for image_id, names, size in docker.images():
        if image_id not in held:
            name = ", ".join(sorted(names)) or image_id.removeprefix("sha256:")[:12]
            found.append((image_id, UnusedImage(name=name, size_bytes=size)))
    found.sort(key=lambda item: item[1].name)
    nameless = docker.nameless_volumes()
    if remove:
        for image_id, _ in found:
            docker.remove_image(image_id)
        for volume in nameless:
            docker.remove_volume(volume)
    return Cleaned(
        images=[image for _, image in found],
        freed_bytes=sum(image.size_bytes for _, image in found),
        volumes=len(nameless),
        removed=remove,
    )


def check_engine() -> list[CheckResult]:
    engine = get_engine()
    if not isinstance(engine, (LimaEngine, WslEngine)):
        raise MirrorError(
            f"Engine checks are not yet available for the {engine.name} driver.",
            "They run for the lima and wsl drivers.",
            "Track progress in docs/platforms.md.",
        )
    with keep_awake("Checking the engine"):
        return run_checks(engine)


def check_network() -> NetworkReport:
    """Whether this network lets setup download what it needs: from this computer and,
    when a Lima engine is running, from inside it. Needs no engine."""
    engine = get_engine()
    inside = None
    if isinstance(engine, LimaEngine) and engine.status().state == "running":
        inside = engine.python
    return check_hosts(engine=inside)


class Fetched(BaseModel):
    name: str
    outcome: Literal["here", "fetched", "failed", "waiting"]
    detail: str = ""


class FetchReport(BaseModel):
    items: list[Fetched]
    advice: list[str] = []
    still_needed: list[str] = []

    @property
    def complete(self) -> bool:
        return all(item.outcome in ("here", "fetched") for item in self.items)


STILL_NEEDED = [
    "Your model provider, on every run: the engine calls the endpoint in mirror.yaml.",
    "An agent's own image, when you add an agent that brings one.",
]


def world_images() -> list[tuple[str, str | None]]:
    """Every pinned image the engine checks and a world run, with the platform each is
    pulled for (None: the engine's own)."""
    from mirrordimensions.agents.browser import BROWSER_BASE
    from mirrordimensions.engine.checks import PROBE_IMAGE
    from mirrordimensions.network.sandbox import IMAGES
    from mirrordimensions.snapshot.volumes import HELPER_IMAGE
    from mirrordimensions.twins.base import images as twin_images
    from mirrordimensions.twins.relay import RELAY_IMAGE

    wanted: list[tuple[str, str | None]] = [(image, None) for image in IMAGES.values()]
    wanted += [(HELPER_IMAGE, None), (RELAY_IMAGE, None), (PROBE_IMAGE, None)]
    wanted += [(PROBE_IMAGE, "linux/amd64"), *twin_images(), (BROWSER_BASE, None)]
    return list(dict.fromkeys(wanted))


def _short(image: str) -> str:
    return image.split("@", 1)[0]


def fetch_engine(on_step: StepFn = None) -> FetchReport:
    """Download everything the engine and a first world need, so it can be done once on a
    network that allows it. Says what is here, what was fetched and what could not be."""
    from docker.errors import DockerException

    from mirrordimensions.agents import browser
    from mirrordimensions.engine.docker_api import Docker

    say = on_step or _quiet
    engine = get_engine()
    items: list[Fetched] = []
    state = engine.status().state
    with keep_awake("Fetching what the engine needs"):
        if isinstance(engine, LimaEngine) and state == "absent":
            for name, ensure in (
                ("Lima", engine.ensure_lima),
                ("The engine's Linux image", engine.ensure_guest_image),
            ):
                ensure(on_step)
                items.append(Fetched(name=name, outcome="here"))
        if state != "running":
            why = "the engine is not set up" if state == "absent" else f"the engine is {state}"
            run = "mirror engine setup" if state == "absent" else "mirror engine start"
            items.append(
                Fetched(
                    name="Docker, gVisor and the container images",
                    outcome="waiting",
                    detail=f"{why}. Run: {run}, then this again",
                )
            )
            return FetchReport(items=items, still_needed=STILL_NEEDED)
        docker = Docker(engine.docker_endpoint())
        engine_arch = "amd64" if engine.status().arch == "x64" else "arm64"
        for image, platform in world_images():
            name = _short(image) + (f" ({platform})" if platform else "")
            held = docker.image_arch(image) if "@" in image else None
            if held is not None and platform in (None, f"linux/{held}"):
                items.append(Fetched(name=name, outcome="here"))
                continue
            say(f"Fetching {name}")
            try:
                docker.pull(image, platform=platform)
                items.append(Fetched(name=name, outcome="fetched"))
                continue
            except (DockerException, OSError) as error:
                refused = str(error)[:160]
            # The engine could not. This computer may be able to: it has the proxy and
            # the certificates the engine is not given.
            say(f"The engine could not; downloading {name} on this computer")
            arch = (platform or f"linux/{engine_arch}").split("/")[1]
            try:
                _carry(docker, image, arch, on_step)
                items.append(Fetched(name=name, outcome="fetched", detail=CARRIED))
            except (MirrorError, DockerException, OSError) as error:
                why = error.why if isinstance(error, MirrorError) else str(error)
                items.append(
                    Fetched(
                        name=name,
                        outcome="failed",
                        detail=f"the engine: {refused}; this computer: {why[:160]}",
                    )
                )
        if all(item.outcome != "failed" for item in items):
            say("Preparing the browser image")
            try:
                built = browser.ensure_base(docker)
                outcome = "fetched" if built else "here"
                items.append(Fetched(name="The browser's packages", outcome=outcome))
            except MirrorError as error:
                items.append(
                    Fetched(
                        name="The browser's packages", outcome="failed", detail=error.why[-160:]
                    )
                )
        advice: list[str] = []
        if any(item.outcome == "failed" for item in items) and isinstance(engine, LimaEngine):
            advice = engine_advice(from_engine(engine.python))
    return FetchReport(items=items, advice=advice, still_needed=STILL_NEEDED)


def export_engine(dest: Path, on_step: StepFn = None) -> tuple[str, portable.About]:
    """Write a cleaned copy of this computer's engine to a file (decision 0033)."""
    from mirrordimensions.agents.browser import BASE_TAG

    if dest.exists():
        raise MirrorError(
            f"{dest} already exists.",
            "An export does not overwrite a file.",
            "Give another name, or remove that file first.",
        )
    keep = [image for image, _platform in world_images()] + [BASE_TAG]
    with keep_awake("Exporting the engine"):
        digest = prepared.export(get_engine(), dest, list(dict.fromkeys(keep)), on_step)
    return digest, portable.read_about(dest)


def import_engine(
    src: Path,
    resources: Resources | None = None,
    on_step: StepFn = None,
    sha256: str | None = None,
) -> EngineStatus:
    """Make this computer's engine from an export (decision 0033)."""
    if not src.is_file():
        raise MirrorError(
            f"There is no file at {src}.",
            "An import reads the file mirror engine export wrote.",
            "Check the path.",
        )
    engine = get_engine("lima")
    _preflight_or_stop(resources, "lima", on_step)
    with keep_awake("Importing the engine"):
        status = prepared.import_(engine, src, resources or default_resources(), on_step, sha256)
    remember("lima")
    return status


CARRIED = "downloaded by this computer and loaded into the engine"


def carry_image(docker: Docker, image: str, arch: str, on_step: StepFn) -> None:
    """Fetch an image on this computer and load it into the engine, for callers outside
    this module (an agent's base image)."""
    _carry(docker, image, arch, on_step)


def _carry(docker: Docker, image: str, arch: str, on_step: StepFn) -> None:
    """Download an image on this computer and load it into the engine. The download is
    removed once loaded; after a failure its whole parts stay, so the next try resumes."""
    name = hashlib.sha256(f"{image} {arch}".encode()).hexdigest()[:16]
    folder = data_dir() / "downloads" / "images" / name
    docker.load(carry.fetch(image, arch, folder, on_step))
    shutil.rmtree(folder, ignore_errors=True)


def _quiet(_text: str) -> None:
    return None


def update_engine(*, restart: bool = False, on_step: StepFn = None) -> UpdateOutcome:
    """Install the engine's pending package updates (decision 0019).

    Only while nothing runs in it: an update can restart Docker, which would stop a run or
    a world. With `restart`, an engine that needs a restart for the update (a new kernel)
    is stopped and started again."""
    from mirrordimensions.engine.docker_api import Docker

    engine = get_engine()
    status = engine.status()
    if status.state != "running":
        raise MirrorError(
            "The engine is not running.",
            f"Its state is {status.state}; updates are installed in a running engine.",
            "Run: mirror engine start",
        )
    running = int(Docker(engine.docker_endpoint()).info().get("ContainersRunning", 0))
    if running:
        raise MirrorError(
            f"{running} container(s) are running in the engine.",
            "An update can restart Docker, which would stop a run or a world part-way.",
            "Wait for any run to end, then run: mirror down",
        )
    say = on_step or _quiet
    say("Installing the engine's updates (this can take a few minutes)")
    with keep_awake("Updating the engine"):
        outcome = engine.update()
        if outcome.reboot_required and restart:
            say("Restarting the engine to finish the update")
            engine.stop()
            started = engine.start(on_step)
            outcome.kernel = started.versions.get("kernel", outcome.kernel)
            outcome.reboot_required = started.versions.get("reboot") == "yes"
    return outcome
