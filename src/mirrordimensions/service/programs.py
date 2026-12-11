# SPDX-License-Identifier: Apache-2.0
"""Agent programs: the command-line agents and desktop apps a team already uses (Claude
Code, Codex, OpenCode and others), kept as a catalogue of data files so that onboarding
asks "which one?" and not for an image, a folder and a command (decision 0036).

A program can be tested two ways. Sealed: the mirror writes an image's files for its
command-line edition into the world's folder, to be built and run inside the world like
any hosted agent. Where it is: a desktop app stays on the person's computer and comes in
through an MCP server of the world, as a remote agent does, over `mirror world connect`.

What a program is, which job it is given and which model it calls are three separate
choices. Nothing is read from the person's computer but a program's name and version."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from importlib.resources import files
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import BaseModel, Field, model_validator
from ruamel.yaml import YAML

from mirrordimensions.config.loader import load_model
from mirrordimensions.config.manifest import Manifest
from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos.files import make_dir, write_text
from mirrordimensions.hostos.info import host_os
from mirrordimensions.project import Project

FOLDER = "agent-programs"
CODE = ("code-hosting", "gitea")
CHAT = ("team-chat", "mattermost")
OTHER = "other"
Status = Literal["verified", "documented", "unchecked", "yours"]
STATUS_WORDS: dict[str, str] = {
    "verified": "run in a world",
    "documented": "written from its documentation, not yet run",
    "unchecked": "its documentation left gaps: expect to correct it",
    "yours": "as you described it",
}
# Images whose package manager the install line uses.
BASES = {
    "node": "node:22-bookworm-slim"
    "@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb",
    "python": "python:3.12-slim-bookworm"
    "@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64",
}


Arch = Literal["amd64", "arm64"]


class Download(BaseModel):
    """One file fetched at build time and checked against the checksum the recipe pins."""

    url: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    file: str = Field(pattern=r"^[A-Za-z0-9._-]+$", description="Its name under /tmp/download")


class Terms(BaseModel):
    """One of the maker's documents a closed program is used under."""

    title: str
    url: str
    updated: str = Field(default="", description="Its own date, where it gives one")
    read: str = Field(default="", description="When the project read it; empty: not readable")


class Closed(BaseModel):
    """A program its maker does not publish the source of (decision 0049, the owner's
    conditions of 2026-12-09): marked, built only when the person accepts its maker's terms,
    never pushed or shared, never built by the project's CI."""

    licence: str = Field(description="What its licence says, in a line")
    terms: list[Terms] = Field(min_length=1)
    versions: Literal["pinned", "newest"] = Field(
        default="pinned",
        description="pinned: the recipe fixes one version and its checksums; newest: its "
        "maker requires current versions, so the newest is built and the checksum its maker "
        "publishes is checked, and each run records which version it was",
    )
    training: str = Field(description="Whether its maker trains on what it sends, and how not")
    publishing: str = Field(description="What its maker's terms say of publishing results")
    note: str = ""


class Sealed(BaseModel):
    """How its command-line edition is installed and started for one piece of work."""

    status: Status
    runs: Literal["once", "stays"] = "once"
    base: str
    packages: list[str] = Field(default_factory=list[str])
    home: bool = False  # its installer puts it in the user's home, not under a prefix
    install: str
    providers: list[str]
    model: dict[str, str] = Field(default_factory=dict[str, str])
    env: dict[str, str] = Field(default_factory=dict[str, str])
    download: dict[Arch, list[Download]] = Field(
        default_factory=dict[Arch, list[Download]],
        description="Files fetched and checked before `install`, for the engine's processor",
    )
    run: str
    note: str = ""


class Desktop(BaseModel):
    """How its desktop app is given a local MCP server."""

    title: str
    status: Status
    how: Literal["config", "yaml", "command"]
    key: str = "mcpServers"
    config: dict[str, str] = Field(default_factory=dict[str, str])
    add: str = Field(
        default="",
        description="Its own command that adds a local MCP server, up to the server's "
        "command: `codex mcp add {name} --`",
    )
    open: str = ""
    after: str = ""


class Spec(BaseModel):
    title: str
    maker: str = ""
    order: int = 99
    detect: list[str] = Field(default_factory=list[str])
    note: str = Field(
        default="", description="Said of a program with no recipe: why, and what to choose"
    )
    closed: Closed | None = None
    sealed: Sealed | None = None
    desktop: Desktop | None = None

    @model_validator(mode="after")
    def _pinned(self) -> Self:
        pinned = self.closed and self.sealed and self.closed.versions == "pinned"
        if pinned and not {"amd64", "arm64"} <= set(self.sealed.download if self.sealed else {}):
            raise ValueError(
                "a closed program pinned to one version names its downloads and their "
                "checksums for amd64 and arm64"
            )
        return self


class Program(BaseModel):
    """One row of the list a person chooses from."""

    id: str
    title: str
    maker: str
    found: str | None = Field(default=None, description="Its version on this computer")
    sealed: Status | None = None
    sealed_note: str = ""
    note: str = Field(default="", description="Why it has no recipe, and what to choose")
    providers: list[str] = Field(default_factory=list[str])
    desktop: Status | None = None
    desktop_title: str = ""
    route: str | None = Field(
        default=None, description="A model route of this world it can call, where one exists"
    )
    closed: Closed | None = Field(
        default=None, description="Set for a closed program: its maker's terms, to accept"
    )


class Job(BaseModel):
    id: str  # engineer, desk, own
    label: str
    summary: str
    role: str
    available: bool
    missing: str = ""


class Custom(BaseModel):
    """A program the catalogue does not hold, as its owner describes it."""

    title: str = "Your agent"
    base: Literal["node", "python"] = "node"
    install: str
    run: str
    provider: str = "anthropic"


class Connection(BaseModel):
    """What a person adds to a desktop app so it reaches one MCP server of the world."""

    program: str
    app: str
    title: str
    status: Status
    command: list[str]
    file: str = Field(description="The app's settings file on this computer, where known")
    snippet: str = Field(description="What to add to that file, or the command line itself")
    steps: list[str]


def catalogue() -> dict[str, Spec]:
    found: dict[str, Spec] = {}
    for entry in files("mirrordimensions.agents.programs").iterdir():
        if entry.name.endswith(".yaml"):
            data: dict[str, Any] = YAML(typ="safe").load(entry.read_text("utf-8"))  # pyright: ignore[reportUnknownMemberType]
            found[entry.name.removesuffix(".yaml")] = Spec.model_validate(data)
    return dict(sorted(found.items(), key=lambda kv: (kv[1].order, kv[0])))


def detect(spec: Spec) -> str | None:
    """Its version, where its command is on this computer's path. Nothing else is read."""
    if not spec.detect or shutil.which(spec.detect[0]) is None:
        return None
    try:
        done = subprocess.run(
            spec.detect,
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return "installed"
    line = (done.stdout or done.stderr).strip().splitlines()
    return line[0][:40] if line else "installed"


_FOUND: dict[str, str | None] = {}


def _look(specs: dict[str, Spec]) -> dict[str, str | None]:
    """Each program's version on this computer, asked of all at once and once per process:
    some take seconds to answer."""
    missing = {k: v for k, v in specs.items() if k not in _FOUND}
    if missing:
        with ThreadPoolExecutor(max_workers=len(missing)) as pool:
            _FOUND.update(zip(missing, pool.map(detect, missing.values()), strict=True))
    return _FOUND


def list_programs(*, look: bool = True) -> list[Program]:
    specs = catalogue()
    found = _look(specs) if look else {}
    out: list[Program] = []
    for key, spec in specs.items():
        out.append(
            Program(
                id=key,
                title=spec.title,
                maker=spec.maker,
                found=found.get(key),
                sealed=spec.sealed.status if spec.sealed else None,
                sealed_note=spec.sealed.note if spec.sealed else "",
                note=spec.note,
                providers=spec.sealed.providers if spec.sealed else [],
                desktop=spec.desktop.status if spec.desktop else None,
                desktop_title=spec.desktop.title if spec.desktop else "",
                closed=spec.closed,
            )
        )
    # What is on this computer comes first.
    return sorted(out, key=lambda p: p.found is None)


def _manifest(project: Project) -> Manifest:
    manifest, problems = load_model(project.manifest_path, Manifest)
    if manifest is None:
        raise MirrorError(
            "mirror.yaml is not valid.",
            problems[0].render() if problems else "",
            "Run: mirror validate",
        )
    return manifest


PROVIDER_NAMES = {"anthropic": "Anthropic", "openai": "OpenAI", "gemini": "Google Gemini"}


def with_routes(project: Project, listed: list[Program]) -> list[Program]:
    """Each program with the model route of this world it can call, so that a mismatch is
    seen when choosing and not after."""
    models = _manifest(project).models
    for program in listed:
        fits = [
            m
            for m in models
            if {m.provider, *(a.provider for a in m.also)} & set(program.providers)
        ]
        fits.sort(key=lambda m: m.provider not in program.providers)
        program.route = fits[0].name if fits else None
    return listed


def _systems(manifest: Manifest) -> dict[str, Any]:
    """The world's systems a job is done in, by what they are: code, chat, desk."""
    found: dict[str, Any] = {}
    for app in manifest.apps:
        if app.visibility == "absent" or app.build == "unavailable":
            continue
        if app.kind in CODE or app.product in CODE:
            found.setdefault("code", app)
        elif app.kind in CHAT or app.product in CHAT:
            found.setdefault("chat", app)
        elif app.described is not None and app.described.role == "desk":
            found.setdefault("desk", app)
    return found


JOBS: dict[str, dict[str, Any]] = {
    "engineer": {
        "label": "An engineer",
        "summary": "Works the code host and team chat. For the software scenarios.",
        "role": "engineer",
        "needs": ["code", "chat"],
        "brief": "brief-engineer.md",
    },
    "desk": {
        "label": "On the {desk}",
        "summary": "Works the {desk} and team chat. For the use cases of your industry.",
        "role": "support",
        "needs": ["desk", "chat"],
        "brief": "brief-desk.md",
    },
    "own": {
        "label": "Your own brief",
        "summary": "You write what it is told when work arrives.",
        "role": "engineer",
        "needs": [],
        "brief": "",
    },
}


def list_jobs(project: Project) -> list[Job]:
    from mirrordimensions.service import usecases

    manifest = _manifest(project)
    have = _systems(manifest)
    title = usecases.for_world(manifest).desk.title
    words = {"code": "code hosting", "chat": "team chat", "desk": title}
    out: list[Job] = []
    for key, job in JOBS.items():
        lacking = [words[n] for n in job["needs"] if n not in have]
        missing = ""
        if lacking:
            missing = "This world has no " + " or ".join(lacking) + "."
            if "desk" in job["needs"] and "desk" not in have:
                missing += " Add it: mirror usecase setup."
        out.append(
            Job(
                id=key,
                label=str(job["label"]).format(desk=title),
                summary=str(job["summary"]).format(desk=title),
                role=job["role"],
                available=not lacking,
                missing=missing,
            )
        )
    return out


def brief_text(job: str) -> str:
    """The standing brief of a job, for showing and changing before it is written."""
    name = JOBS[job]["brief"] if job in JOBS else ""
    if not name:
        return ""
    return files("mirrordimensions.agents.programs").joinpath(name).read_text("utf-8")


def terms_words(title: str, closed: Closed) -> str:
    """What a person is asked to accept before a closed program is built."""
    lines = [
        f"{title} is not open source. {closed.licence}",
        "It is built on your own engine, with your own account and key, under its maker's "
        "terms, which you accept yourself:",
    ]
    for t in closed.terms:
        when = f"read by the project {t.read}" if t.read else "the project could not read it"
        lines.append(f"  {t.title}: {t.url} ({when})")
    lines.append(f"Training: {closed.training}")
    lines.append(f"Publishing results: {closed.publishing}")
    if closed.note:
        lines.append(closed.note)
    lines.append("Its image is never pushed or shared. This is not legal advice.")
    return "\n".join(lines)


def is_closed(program: str | None) -> Closed | None:
    spec = catalogue().get(program or "")
    return spec.closed if spec else None


def _spec(program: str, custom: Custom | None) -> tuple[str, Sealed]:
    if program == OTHER:
        if custom is None:
            raise MirrorError(
                "A program of your own needs its install and run commands.",
                "The mirror builds its image from them.",
                "Give both: --install '<command>' --run '<command>'",
            )
        return custom.title, Sealed(
            status="yours",
            base=BASES[custom.base],
            install=custom.install,
            providers=[custom.provider],
            run=custom.run,
        )
    spec = catalogue().get(program)
    if spec is None:
        raise MirrorError(
            f"There is no agent program called {program!r}.",
            "Known: " + ", ".join(catalogue()) + f", or {OTHER} for one of your own.",
            "List them: mirror agent programs",
        )
    if spec.sealed is None:
        raise MirrorError(
            f"{spec.title} has no recipe for running inside a world.",
            "No documentation for its command line was found to write one from.",
            f"Give its commands yourself: --program {OTHER} --install '<command>' --run "
            "'<command>'. Or connect its desktop app: --where desktop.",
        )
    return spec.title, spec.sealed


# Put on a closed program's image when it is built (service/agents.py), outside its files.
CLOSED_LABEL = "com.mirrordimensions.closed"


def _fetch(sealed: Sealed) -> str:
    """The shell that fetches a recipe's pinned files for the engine's processor and stops
    the build unless each matches its checksum; empty when it pins none."""
    if not sealed.download:
        return ""
    cases: list[str] = []
    for arch, items in sorted(sealed.download.items()):
        gets = " && ".join(
            f"curl -fsSL -o /tmp/download/{d.file} {json.dumps(d.url)}" for d in items
        )
        sums = " ".join(f"'{d.sha256}  {d.file}'" for d in items)
        cases.append(f"{arch}) {gets} && printf '%s\\n' {sums} > /tmp/download/SHA256SUMS ;;")
    known = ", ".join(sorted(sealed.download))
    return (
        "apt-get update && apt-get install -y --no-install-recommends curl ca-certificates "
        "&& mkdir -p /tmp/download \\\n"
        ' && case "$(dpkg --print-architecture)" in '
        + " ".join(cases)
        + f' *) echo "This recipe pins downloads for {known} only." >&2; exit 1 ;; esac \\\n'
        " && (cd /tmp/download && sha256sum -c --strict SHA256SUMS)"
    )


def dockerfile(title: str, sealed: Sealed, closed: Closed | None = None) -> str:
    """The image for a program's command-line edition: installed at build time, with
    nothing in it from the mirror."""
    tools = " ".join(["git", "curl", "jq", "ca-certificates", *sealed.packages])
    env = "".join(f" \\\n    {k}={json.dumps(v)}" for k, v in sealed.env.items())
    setup = (
        "RUN apt-get update \\\n"
        f" && apt-get install -y --no-install-recommends {tools} \\\n"
        " && rm -rf /var/lib/apt/lists/* \\\n"
        " && useradd -m -u 1001 -s /bin/bash dev\n"
    )
    tail = (
        "COPY work.sh brief.md /opt/assist/\n"
        "RUN chmod 0755 /opt/assist/work.sh\n"
        "USER dev\n"
        "WORKDIR /home/dev\n"
        'CMD ["/opt/assist/work.sh"]\n'
    )
    head = (
        "# SPDX-License-Identifier: Apache-2.0\n"
        f"# {title}, installed at build time under its maker's terms. Pin the version you\n"
        "# have reviewed. On a network that re-signs TLS, build-root.crt holds the company's\n"
        "# root (the file is added to every build; it is empty elsewhere).\n"
    )
    if closed is not None:
        head += (
            f"#\n# {title} is not open source. {closed.licence}\n"
            "# This image is built on your own engine under the terms you accepted. Do not\n"
            "# push it to a registry or share it: the terms do not let it be passed on.\n"
        )
    head += "\n"
    fetch = _fetch(sealed)
    roots = (
        "if [ -s /tmp/build-root.crt ]; then "
        "cat /etc/ssl/certs/ca-certificates.crt /tmp/build-root.crt > /tmp/roots.pem; "
        "export NODE_EXTRA_CA_CERTS=/tmp/build-root.crt CURL_CA_BUNDLE=/tmp/roots.pem "
        "SSL_CERT_FILE=/tmp/roots.pem GIT_SSL_CAINFO=/tmp/roots.pem PIP_CERT=/tmp/roots.pem; fi"
    )
    if sealed.home:
        return (
            f"{head}FROM {sealed.base}\n{setup}"
            "COPY build-root.crt /tmp/build-root.crt\n"
            + (
                f"RUN {roots} \\\n && {fetch} \\\n && chmod -R a+rX /tmp/download\n"
                if fetch
                else ""
            )
            + "USER dev\nWORKDIR /home/dev\n"
            f"RUN {roots} \\\n && {sealed.install}\n"
            + "USER root\n"
            + ("RUN rm -rf /tmp/download\n" if fetch else "")
            + f"ENV PATH=/home/dev/.local/bin:$PATH{env}\n{tail}"
        )
    return (
        f"{head}# The stage that downloads: nothing of it but /opt/tools reaches the image below.\n"
        f"FROM {sealed.base} AS download\n"
        "COPY build-root.crt /tmp/build-root.crt\n"
        "RUN mkdir -p /opt/tools \\\n"
        f" && {roots} \\\n" + (f" && {fetch} \\\n" if fetch else "") + f" && {sealed.install}\n\n"
        f"FROM {sealed.base}\n{setup}"
        "COPY --from=download /opt/tools /opt/tools\n"
        f"ENV PATH=/opt/tools/bin:$PATH{env}\n{tail}"
    )


def work_script(title: str, sealed: Sealed) -> str:
    run = "\n".join(line.removeprefix("    ") for line in sealed.run.rstrip().splitlines())
    return (
        "#!/bin/sh\n"
        "# SPDX-License-Identifier: Apache-2.0\n"
        f"# Started when work arrives: {title}, unattended, with the team's standing brief.\n"
        "set -eu\n"
        'cd "$HOME"\n'
        'ASSIST_BRIEF="${ASSIST_BRIEF:-/opt/assist/brief.md}"\n'
        "# Where it has a code host, commits carry its own name there.\n"
        'if [ -n "${GITEA_URL:-}" ]; then\n'
        '  who="$(curl -fsS -H "Authorization: token $GITEA_TOKEN" "$GITEA_URL/api/v1/user")"\n'
        "  git config --global user.name "
        "\"$(printf '%s' \"$who\" | jq -r '.full_name // .login')\"\n"
        '  git config --global user.email "$(printf \'%s\' "$who" | jq -r .email)"\n'
        "fi\n"
        f"{run}\n"
    )


def job_env(manifest: Manifest, job: str) -> dict[str, str]:
    """The variables a job's brief finds the company's systems by."""
    have = _systems(manifest)
    needs: list[str] = JOBS[job]["needs"] or [n for n in ("code", "chat", "desk") if n in have]
    env: dict[str, str] = {}
    if "code" in needs:
        env |= {
            "GITEA_URL": f"${{{have['code'].id}.url}}",
            "GITEA_TOKEN": f"${{{have['code'].id}.token}}",
        }
    if "chat" in needs:
        env |= {
            "MATTERMOST_URL": f"${{{have['chat'].id}.url}}",
            "MATTERMOST_TOKEN": f"${{{have['chat'].id}.token}}",
        }
    if "desk" in needs:
        from mirrordimensions.service import usecases

        desk = have["desk"]
        env |= {
            "DESK_URL": f"${{{desk.id}.url}}",
            "DESK_TOKEN": f"${{{desk.id}.token}}",
            "DESK_PATH": usecases.for_world(manifest).desk.path,
        }
    return env


def apply(
    project: Project,
    name: str,
    program: str,
    job: str = "engineer",
    *,
    brief: str | None = None,
    model: str | None = None,
    custom: Custom | None = None,
    terms: bool = False,
) -> dict[str, Any]:
    """Write the image files for `program`, doing `job`, into the world for the agent
    `name`, and return the start of its agent file. `model` is a model route of the world;
    without one, the first route the program can speak to. A closed program is written only
    with `terms`: the person accepted its maker's terms."""
    title, sealed = _spec(program, custom)
    closed = is_closed(program) if program != OTHER else None
    if job not in JOBS:
        raise MirrorError(f"There is no job called {job!r}.", "Jobs: " + ", ".join(JOBS) + ".", "")
    manifest = _manifest(project)
    chosen = next(j for j in list_jobs(project) if j.id == job)
    if not chosen.available:
        raise MirrorError(
            f"{title} cannot do that job in this world.",
            chosen.missing,
            "Add what is missing, or choose another job.",
        )
    text = brief if brief is not None and brief.strip() else brief_text(job)
    if not text.strip():
        raise MirrorError(
            "A brief of your own needs its text.",
            "It is what the agent is told each time work arrives.",
            "Give it: --brief <file>",
        )
    routes = [m for m in manifest.models if model is None or m.name == model]
    if model is not None and not routes:
        raise MirrorError(
            f"This world has no model route called {model!r}.", "", "Run: mirror model list"
        )
    speaks = [
        (m, p)
        for m in routes
        for p in (m.provider, *(a.provider for a in m.also))
        if p in sealed.providers
    ]
    if model is not None and not speaks:
        serves = sorted({p for m in routes for p in (m.provider, *(a.provider for a in m.also))})
        raise MirrorError(
            f"{title} cannot call {routes[0].name}.",
            f"It speaks to {', '.join(sealed.providers)}; that route serves {', '.join(serves)}.",
            "Choose another model route or another program.",
        )
    # A route whose own API it speaks comes before one that serves it as a second API.
    speaks.sort(key=lambda found: found[1] != found[0].provider)
    route, provider = speaks[0] if speaks else (None, sealed.providers[0])
    if closed is not None and not terms:
        raise MirrorError(
            f"{title} is closed source: it is built only when you accept its maker's terms.",
            terms_words(title, closed),
            "Accept them: --accept-terms (or tick the box in the portal).",
        )
    target = project.root / FOLDER / name
    make_dir(target)
    write_text(target / "Dockerfile", dockerfile(title, sealed, closed))
    write_text(target / "work.sh", work_script(title, sealed))
    (target / "work.sh").chmod(0o755)
    write_text(target / "brief.md", text if text.endswith("\n") else text + "\n")
    env = job_env(manifest, job)
    env["ASSIST_PROVIDER"] = provider
    if provider in sealed.model:
        env["ASSIST_MODEL"] = sealed.model[provider]
    # Node's own TLS stack does not read the system bundle, which holds the company's root.
    env["NODE_EXTRA_CA_CERTS"] = "/etc/ssl/certs/ca-certificates.crt"
    fields: dict[str, Any] = {
        "mode": "hosted",
        "program": program,
        "image": f"{name}:1",
        "build": Path(target).resolve().as_posix(),
        "acts_as": {"role": chosen.role},
        "wake": {"type": "command", "command": ["/opt/assist/work.sh"]},
        "env": env,
    }
    if route is not None:
        fields["model"] = route.name
    if closed is not None:
        fields["terms"] = "accepted"
    return fields


def mirror_command() -> str:
    """The mirror's own command as this computer runs it, for a desktop app to start."""
    # The one running now, so the app starts the same version; else the one on the path.
    running = Path(sys.argv[0])
    if running.is_file() and running.stem == "mirror":
        return str(running.resolve())
    found = shutil.which("mirror")
    return str(Path(found).resolve()) if found else str(running.resolve())


def connection(project: Project, name: str, program: str, app_id: str) -> Connection:
    """What to add to a desktop app so it reaches the MCP server `app_id` as the agent
    `name`. The mirror changes nothing in the app's own settings."""
    spec = catalogue().get(program)
    desktop = spec.desktop if spec else None
    title = desktop.title if desktop else "your app"
    status: Status = desktop.status if desktop else "yours"
    command = [
        mirror_command(),
        "--project",
        str(project.root),
        "world",
        "connect",
        app_id,
        "--agent",
        name,
    ]
    entry = {app_id: {"command": command[0], "args": command[1:]}}
    how = desktop.how if desktop else "command"
    file = (desktop.config.get(host_os(), "") if desktop else "") or ""
    if desktop and how == "config":
        snippet = json.dumps({desktop.key: entry}, indent=2)
    elif desktop and how == "yaml":
        args = "".join(f"\n      - {json.dumps(a)}" for a in command[1:])
        snippet = (
            f"{desktop.key}:\n  {app_id}:\n    command: {json.dumps(command[0])}\n    args:{args}"
        )
    else:
        snippet = " ".join(json.dumps(c) if " " in c else c for c in command)
        if desktop and desktop.add:  # its own command for adding one takes the rest
            snippet = f"{desktop.add.format(name=app_id)} {snippet}"
    steps: list[str] = []
    if desktop and desktop.open:
        steps.append(desktop.open)
    if how == "command" and desktop and desktop.add:
        steps.append("Run this in a terminal, then start it again.")
    elif how == "command":
        steps.append(
            f"Add a local MCP server named {app_id} that runs this command (a program with "
            "arguments, speaking over standard input and output)."
        )
    else:
        steps.append(
            f"Add this under {desktop.key if desktop else 'its MCP servers'}, beside any "
            "servers already there."
        )
    if desktop and desktop.after:
        steps.append(desktop.after)
    return Connection(
        program=program,
        app=app_id,
        title=title,
        status=status,
        command=command,
        file=file,
        snippet=snippet,
        steps=steps,
    )
