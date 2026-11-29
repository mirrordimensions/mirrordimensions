# SPDX-License-Identifier: Apache-2.0
"""The discriminator test for a project: what it would compare and send, then the run.

Opt-in, and in two steps on purpose (decision 0029, point 8). `prepare` reads the world,
gets the material to compare with and works out what would be sent and what it would cost;
nothing reaches a model until `run`, which the command calls only after the user agrees.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from mirrordimensions.config.manifest import ModelRoute
from mirrordimensions.discriminator import model as judge
from mirrordimensions.discriminator import sources
from mirrordimensions.discriminator.excerpts import clean, mask, world_pages
from mirrordimensions.discriminator.trial import (
    KINDS,
    WHY,
    Other,
    Report,
    Tally,
    Trial,
    build,
    read,
)
from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos.dirs import data_dir
from mirrordimensions.hostos.files import write_text
from mirrordimensions.project import Project
from mirrordimensions.service import seed as seed_svc
from mirrordimensions.service.sandbox import _manifest  # pyright: ignore[reportPrivateUsage]
from mirrordimensions.world.generate import generate
from mirrordimensions.world.model import World
from mirrordimensions.world.rng import Rng

REPORT_FILE = "discriminator.json"
ANSWER_TOKENS = judge.ANSWER_TOKENS
OWN_SUFFIXES = (".md", ".txt")
OWN_LIMIT = 200_000


@dataclass
class Plan:
    route: ModelRoute
    model: str
    key: str | None
    trials: list[Trial]
    compared_with: list[str]
    downloaded: int
    own: Path | None
    why: int
    kinds: list[str] = field(default_factory=list[str])

    @property
    def calls(self) -> int:
        return len(self.trials) + self.why

    @property
    def input_tokens(self) -> int:
        """A rough count, at four characters a token, for the cost shown beforehand."""
        return sum(len(t.prompt) for t in self.trials) // 4 + self.why * 300


def _world(project: Project) -> World:
    built = project.state_dir / "world.json"
    if built.is_file():
        return World.model_validate_json(built.read_text(encoding="utf-8"))
    return generate(_manifest(project), seed_svc.load_content(project))


def own_material(folder: Path, names: tuple[str, ...]) -> list[Other]:
    """The user's own real material: text files under `docs/`, `issues/` and `chat/`, one
    item a file; files elsewhere in the folder count as documents. Links are not followed
    and nothing is run."""
    root = folder.expanduser()
    if not root.is_dir():
        raise MirrorError(
            f"{folder} is not a folder.",
            "--own names a folder of your own material to compare the world with.",
            "Give a folder with text files in docs/, issues/ or chat/.",
        )
    found: list[Other] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file() or path.suffix.lower() not in OWN_SUFFIXES:
            continue
        if path.stat().st_size > OWN_LIMIT:
            continue
        top = path.relative_to(root).parts[0]
        kind = top if top in KINDS and len(path.relative_to(root).parts) > 1 else "docs"
        text = path.read_text(encoding="utf-8", errors="replace")
        text = mask(clean(text) if kind == "docs" else text.strip(), names)
        if text:
            found.append(Other(kind=kind, text=text, origin="your own files"))
    if not found:
        raise MirrorError(
            f"{folder} holds nothing to compare with.",
            "It has no .md or .txt files of up to 200 kB.",
            "Put text files in docs/, issues/ or chat/ under it, one item a file.",
        )
    return found


def _route(routes: list[ModelRoute], name: str | None) -> ModelRoute:
    if not routes:
        raise MirrorError(
            "The discriminator needs a model to ask, and this world names none.",
            "mirror.yaml has no models: section.",
            "Add a model route (docs/your-agent.md shows one), then run this again.",
        )
    if name is None:
        return routes[0]
    for route in routes:
        if route.name == name:
            return route
    raise MirrorError(
        f"There is no model route called {name!r}.",
        f"mirror.yaml has: {', '.join(r.name for r in routes)}.",
        "Name one of those with --route.",
    )


def prepare(
    project: Project,
    trials: int = 60,
    own: Path | None = None,
    public: bool = True,
    route_name: str | None = None,
    model: str | None = None,
    why: int = 3,
    environ: Mapping[str, str] = os.environ,
    fetch: sources.Fetch | None = None,
    cache: Path | None = None,
) -> Plan:
    manifest = _manifest(project)
    route = _route(list(manifest.models), route_name)
    chosen = judge.check(route, model)
    key = None
    if route.credential is not None:
        key = environ.get(route.credential.from_env)
        if not key:
            raise MirrorError(
                f"Model route {route.name!r} needs {route.credential.from_env}, which is unset.",
                "The discriminator asks the model from this computer, with that key.",
                f"Set {route.credential.from_env} in this shell, then try again.",
            )
    world = _world(project)
    names = (world.company, world.domain, world.org)
    others: list[Other] = []
    compared: list[str] = []
    downloaded = 0
    if public:
        folder = cache or data_dir() / "discriminator"
        pages, downloaded = (
            sources.load(folder, fetch) if fetch is not None else sources.load(folder)
        )
        for source, text in pages:
            others.append(Other("docs", mask(clean(text), source.names), source.name))
        compared += [f"{s.name} ({s.licence})" for s in sources.SOURCES]
    if own is not None:
        others += own_material(own, names)
        compared.append(f"your own files in {own}")
    if not others:
        raise MirrorError(
            "There is nothing to compare the world with.",
            "--no-public was given without --own.",
            "Give --own <folder>, or leave out --no-public.",
        )
    built = build(world_pages(world), others, trials, Rng(world.seed, "discriminator"))
    return Plan(
        route=route,
        model=chosen,
        key=key,
        trials=built,
        compared_with=compared,
        downloaded=downloaded,
        own=own,
        why=why,
        kinds=[k for k in KINDS if any(t.kind == k for t in built)],
    )


def run(
    project: Project,
    plan: Plan,
    on_step: Callable[[int, int], None] | None = None,
    send: judge.Send | None = None,
) -> Report:
    def ask(prompt: str, limit: int) -> tuple[str, int | None]:
        if send is None:
            return judge.ask(plan.route, plan.key, plan.model, prompt, limit)
        return judge.ask(plan.route, plan.key, plan.model, prompt, limit, send)

    tally = Tally(plan.trials)
    counted = 0
    for n, trial in enumerate(plan.trials, start=1):
        reply, tokens = ask(trial.prompt, judge.ANSWER_TOKENS)
        tally.answers.append(read(reply))
        counted += tokens or 0
        if on_step is not None:
            on_step(n, len(plan.trials))
    report = tally.report(plan.model, plan.route.name, plan.compared_with)
    report.input_tokens = counted or None
    if report.verdict == "tells them apart":
        for trial in tally.right()[: plan.why]:
            reason, _ = ask(WHY.format(text=trial.generated), judge.ANSWER_TOKENS)
            report.reasons.append(f"{trial.kind}: {' '.join(reason.split())[:240]}")
    write_text(
        project.state_dir / REPORT_FILE, report.model_dump_json(indent=2) + "\n", owner_only=True
    )
    return report
