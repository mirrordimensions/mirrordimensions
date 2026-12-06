# SPDX-License-Identifier: Apache-2.0
"""Move an installed mirror to the newest release, and say what on this computer still runs
the old code.

The command is replaced with the same checks as the install script: the release's package
must match the release's checksums, and it is installed with the versions the release was
tested with. Replacing the command is only the first part of an update (docs/updating.md):
a portal that is open, a world's sealed network and the engine's packages each keep what
they had until they are renewed, so the report names the ones found here.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, Field

from mirrordimensions import __version__
from mirrordimensions.engine.base import UPDATE_DAYS, update_age_days
from mirrordimensions.engine.lima import download, obtain
from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos.info import replaces_running_programs
from mirrordimensions.hostos.tls import outbound_context
from mirrordimensions.project import Project

REPO = "mirrordimensions/mirrordimensions"
SITE = "https://mirrordimensions.com"
StepFn = Any


class Installed(BaseModel):
    version: str
    how: Literal["release", "source", "other"] = Field(
        description="release: by the install script; source: from a clone; other: another way"
    )
    where: str = Field(default="", description="The clone, when installed from source")


class Step(BaseModel):
    """Something on this computer that still runs the code from before the update."""

    what: str
    run: str
    where: str = ""  # the folder to run it in, when it matters


class UpdateReport(BaseModel):
    installed: Installed
    newest: str
    updated: bool = False
    note: str = ""  # why the command was not replaced, when a newer release exists
    steps: list[Step] = Field(default_factory=list[Step])


def _numbers(version: str) -> tuple[int, ...]:
    parts: list[int] = []
    for piece in version.lstrip("v").split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def newer(candidate: str, than: str) -> bool:
    return _numbers(candidate) > _numbers(than)


def find_uv() -> str | None:
    found = shutil.which("uv")
    if found:
        return found
    for name in ("uv", "uv.exe"):
        beside = Path.home() / ".local" / "bin" / name
        if beside.is_file():
            return str(beside)
    return None


def installed(uv: str | None = None) -> Installed:
    """How this copy of the mirror got here, from what the installer recorded about it."""
    try:
        dist = distribution("mirrordimensions")
    except PackageNotFoundError:
        return Installed(version=__version__, how="other")
    try:
        record: dict[str, Any] = json.loads(dist.read_text("direct_url.json") or "{}")
    except ValueError:
        record = {}
    if dict(record.get("dir_info") or {}).get("editable"):
        folder = unquote(urlsplit(str(record.get("url", ""))).path)
        return Installed(version=dist.version, how="source", where=folder)
    # The install script installs it as a uv tool; anything else was put here another way.
    if uv is not None:
        done = subprocess.run([uv, "tool", "dir"], capture_output=True, text=True, check=False)
        tools = Path(done.stdout.strip()) if done.returncode == 0 and done.stdout.strip() else None
        if tools is not None and tools.resolve() in Path(sys.prefix).resolve().parents:
            return Installed(version=dist.version, how="release")
    return Installed(version=dist.version, how="other")


def newest_release() -> str:
    """The newest published release's version: the address GitHub sends "latest" to ends
    with its tag."""
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=outbound_context()))
    request = urllib.request.Request(
        f"https://github.com/{REPO}/releases/latest",
        method="HEAD",
        headers={"User-Agent": "mirrordimensions-update"},
    )
    try:
        with opener.open(request, timeout=30) as response:
            where = str(response.url)
    except OSError as error:
        reason = getattr(error, "reason", None) or error
        raise MirrorError(
            "Could not ask GitHub for the newest release.",
            f"{reason}. On a company network this usually means a proxy that must be used, "
            "certificates replaced by the company's own, or a blocked host.",
            "Run: mirror engine network. It says what this network blocks, and why.",
        ) from error
    marker = "/releases/tag/v"
    if marker not in where:
        raise MirrorError(
            "There is no published release to update to.",
            f"GitHub answered with {where}.",
            f"See https://github.com/{REPO}/releases",
        )
    return where.rpartition(marker)[2]


def _listed(sums: str, name: str) -> str:
    for line in sums.splitlines():
        digest, _, listed = line.partition(" ")
        if listed.strip().lstrip("*") == name:
            return digest.strip()
    return ""


def replace_command(version: str, uv: str, on_step: StepFn = None) -> None:
    """Download release `version`, check it against the release's checksums and install it
    in place of this one, as the install script does."""
    base = f"https://github.com/{REPO}/releases/download/v{version}"
    wheel = f"mirrordimensions-{version}-py3-none-any.whl"
    with tempfile.TemporaryDirectory(prefix="mirror-update-") as folder:
        work = Path(folder)
        download(f"{base}/SHA256SUMS", work / "SHA256SUMS")
        sums = (work / "SHA256SUMS").read_text(encoding="utf-8")
        expected = _listed(sums, wheel)
        if not expected:
            raise MirrorError(
                f"Release {version} lists no package named {wheel}.",
                "Its list of checksums does not name the file this command installs.",
                f"See https://github.com/{REPO}/releases",
            )
        obtain(f"{base}/{wheel}", expected, work / wheel, f"MirrorDimensions {version}", on_step)
        words = [uv, "tool", "install", "--force", str(work / wheel)]
        pinned = _listed(sums, "constraints.txt")
        if pinned:  # the versions of everything it needs, as the release was tested
            obtain(f"{base}/constraints.txt", pinned, work / "constraints.txt", "its versions")
            words += ["--constraints", str(work / "constraints.txt")]
        # A company network that replaces certificates: use the ones this computer trusts.
        # The option's name depends on uv's version.
        said = subprocess.run(
            [uv, "tool", "install", "--help"], capture_output=True, text=True, check=False
        ).stdout
        if "--system-certs" in said:
            words.append("--system-certs")
        elif "--native-tls" in said:
            words.append("--native-tls")
        if on_step is not None:
            on_step(f"Installing MirrorDimensions {version}")
        done = subprocess.run(words, capture_output=True, text=True, check=False)
        if done.returncode != 0:
            raise MirrorError(
                "uv could not install the new release.",
                (done.stderr or done.stdout).strip()[-400:],
                f"The release in use is unchanged. On a company network, see "
                f"{SITE}/docs/restricted-networks/",
            )


def _sandbox_step(target: str) -> Step | None:
    """The sealed network in the engine, when it was started by other code than `target`.
    A stopped engine is not started to find out: nothing runs in it."""
    from mirrordimensions.engine.docker_api import Docker
    from mirrordimensions.engine.registry import get_engine
    from mirrordimensions.network import sandbox

    try:
        engine = get_engine()
        if engine.status().state != "running":
            return None
        labels = Docker(engine.docker_endpoint()).labels(sandbox.GATEWAY_NAME)
    except (MirrorError, OSError):
        return None
    world = labels.get(sandbox.LABEL)
    if not world:
        return None
    started_by = labels.get(sandbox.VERSION_LABEL, "")
    if started_by == target:
        return None
    return Step(
        what=f"The sealed network of {world} is running, started by "
        + (f"version {started_by}" if started_by else "an earlier version")
        + ": its gateway and recorders hold the old code.",
        run="mirror up && mirror doctor",
        where=f"the folder of the world {world}",
    )


def _engine_step(today: datetime) -> Step | None:
    from mirrordimensions.engine.registry import get_engine

    try:
        status = get_engine().status()
    except (MirrorError, OSError):
        return None
    if status.state == "absent":
        return None
    age = update_age_days(status.versions, today.date())
    if age is None or age < UPDATE_DAYS:
        return None
    return Step(
        what=f"The engine's own packages were last updated {age} days ago.",
        run="mirror engine update",
    )


def _program_steps(project: Project | None) -> list[Step]:
    """A portal or an operator server left running for the worlds beside this folder."""
    if project is None:
        return []
    from mirrordimensions.service import sandbox as sandbox_svc
    from mirrordimensions.service import worlds as worlds_svc

    out: list[Step] = []
    for entry in worlds_svc.list_worlds(project):
        world = Project(root=Path(entry.folder))
        port = sandbox_svc.running_portal_port(world)
        if port is not None:
            out.append(
                Step(
                    what=f"A portal is open for {entry.name} (port {port}), started from the "
                    "old code.",
                    run="mirror portal",
                    where=f"{entry.folder}, after stopping the one that is open (Ctrl-C)",
                )
            )
        if sandbox_svc.running_operator_port(world) is not None:
            out.append(
                Step(
                    what=f"An operator MCP server is running for {entry.name}, started from "
                    "the old code.",
                    run="mirror mcp serve --http",
                    where=f"{entry.folder}, after stopping the one that is running",
                )
            )
    return out


def follow_ups(project: Project | None, target: str, today: datetime | None = None) -> list[Step]:
    """What still runs the code from before `target`, on this computer."""
    steps = _program_steps(project)
    for step in (_sandbox_step(target), _engine_step(today or datetime.now(UTC))):
        if step is not None:
            steps.append(step)
    return steps


def update(
    project: Project | None, *, check_only: bool = False, on_step: StepFn = None
) -> UpdateReport:
    """Replace the command with the newest release when there is one and this copy was put
    here by the install script; then say what else needs renewing."""
    uv = find_uv()
    here = installed(uv)
    newest = newest_release()
    report = UpdateReport(installed=here, newest=newest)
    if newer(newest, here.version):
        if here.how == "source":
            report.note = (
                f"This copy runs from the clone at {here.where}, so it follows the source, "
                f"not releases. To update it: git pull there, then {SITE}/docs/updating/"
            )
        elif here.how == "other" or uv is None:
            report.note = (
                "This copy was not installed by the install script, so it is not replaced "
                f"here. Install the release with: curl -fsSL {SITE}/install.sh | sh"
            )
        elif not replaces_running_programs():
            report.note = (
                "Windows cannot replace a program while it runs. Close this window's mirror "
                f"commands and run, in PowerShell: irm {SITE}/install.ps1 | iex"
            )
        elif not check_only:
            replace_command(newest, uv, on_step)
            report.updated = True
    target = newest if report.updated else here.version
    report.steps = follow_ups(project, target)
    return report
