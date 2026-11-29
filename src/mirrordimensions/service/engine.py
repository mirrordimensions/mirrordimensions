# SPDX-License-Identifier: Apache-2.0
"""Engine service functions (host-level, not per project)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel

from mirrordimensions.engine.base import EngineStatus, Resources, UpdateOutcome
from mirrordimensions.engine.checks import CheckResult, run_checks
from mirrordimensions.engine.lima import LimaEngine, default_resources
from mirrordimensions.engine.netcheck import NetworkReport, engine_advice, from_engine
from mirrordimensions.engine.netcheck import check as check_hosts
from mirrordimensions.engine.registry import DriverName, get_engine, remember
from mirrordimensions.engine.wsl import WslEngine
from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos.awake import keep_awake

StepFn = Callable[[str], None] | None


def setup_engine(
    resources: Resources | None = None,
    driver: DriverName | None = None,
    on_step: StepFn = None,
    experimental: bool = False,
    microvm: bool = False,
) -> EngineStatus:
    engine = get_engine(driver)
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
        for image, platform in world_images():
            name = _short(image) + (f" ({platform})" if platform else "")
            if "@" in image and platform is None and docker.image_arch(image) is not None:
                items.append(Fetched(name=name, outcome="here"))
                continue
            say(f"Fetching {name}")
            try:
                docker.pull(image, platform=platform)
                items.append(Fetched(name=name, outcome="fetched"))
            except (DockerException, OSError) as error:
                items.append(Fetched(name=name, outcome="failed", detail=str(error)[:160]))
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
