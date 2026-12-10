# SPDX-License-Identifier: Apache-2.0
"""Comparisons (decision 0046): each agent of a list run with each model of a list, on the
same scenarios, a set number of times, in a shuffled order that a seed fixes.

A comparison is a file, `comparisons/<name>.yaml`. Its progress is kept apart, in
`.mirror/compare/<name>.json`, one entry per run, written after each one: a comparison that
stops, for any reason, goes on from where it stopped. Every run is an ordinary run of the
world, with its own result and report; nothing here scores anything.

Nothing here builds or brings up a world. Each run goes ahead only while the sandbox in the
engine is this world's own (the engine is shared by every world on the computer).
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import BaseModel, Field

from mirrordimensions.agents.hosted import BASE_URL_ENV, base_url
from mirrordimensions.config.agent import Agent
from mirrordimensions.config.comparison import Comparison, ModelChoice
from mirrordimensions.config.loader import load_model
from mirrordimensions.config.manifest import Manifest, ModelRoute
from mirrordimensions.config.scenario import Scenario
from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos.files import make_dir, write_text
from mirrordimensions.project import Project
from mirrordimensions.runner import scenario as scenarios
from mirrordimensions.service import training
from mirrordimensions.service.authoring import Finding, Report

FOLDER = "comparisons"
KEY_ENV = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}
_NAME = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
_NAME_HINT = "A name is lower-case letters, digits and hyphens, and starts with a letter."


def path(project: Project, name: str) -> Path:
    if not _NAME.match(name):
        raise MirrorError(
            f"{name!r} cannot be a comparison's name.",
            _NAME_HINT,
            "Choose another, such as models.",
        )
    return project.root / FOLDER / f"{name}.yaml"


def names(project: Project) -> list[str]:
    folder = project.root / FOLDER
    return sorted(p.stem for p in folder.glob("*.yaml")) if folder.is_dir() else []


def _progress_path(project: Project, name: str) -> Path:
    return project.state_dir / "compare" / f"{name}.json"


def load(project: Project, name: str) -> Comparison:
    file = path(project, name)
    if not file.is_file():
        known = names(project)
        raise MirrorError(
            f"There is no comparison called {name!r}.",
            f"Comparisons: {', '.join(known)}." if known else "This world has none yet.",
            f"Start one: mirror compare new {name}",
        )
    found, problems = load_model(file, Comparison)
    if found is None:
        raise MirrorError(
            f"{FOLDER}/{name}.yaml is not a valid comparison.",
            "; ".join(p.render() for p in problems[:3]),
            f"Fix it, then run: mirror compare check {name}",
        )
    return found


def _manifest(project: Project) -> Manifest:
    found, problems = load_model(project.manifest_path, Manifest)
    if found is None:
        raise MirrorError(
            "mirror.yaml is not valid.",
            "; ".join(p.render() for p in problems[:3]),
            "Fix it first: mirror validate",
        )
    return found


def template(project: Project) -> str:
    """A comparison to start from, naming this world's own agents and model routes where it
    has them."""
    from mirrordimensions.service import agents as agents_svc

    agents = [
        a.name
        for a in agents_svc.list_agents(project)
        if a.mode != "remote" and not a.state.startswith("draft")
    ][:2]
    routes = [m.name for m in _manifest(project).models][:2]
    agent_lines = "".join(f"  - {a}\n" for a in agents) or "  - coding-agent\n"
    route_a = routes[0] if routes else "primary"
    route_b = routes[1] if len(routes) > 1 else route_a
    return (
        "# A comparison: each agent below runs with each model below, on the same scenarios.\n"
        "# Every run calls the model for real, with your keys, at your provider's prices.\n"
        "# Check it with: mirror compare check <name>\n"
        "title: Our agents on two models\n"
        "agents:\n"
        f"{agent_lines}"
        "models:\n"
        "  - id: first\n"
        f"    route: {route_a}\n"
        "    model: the-model-name-at-that-route\n"
        "    # price: {input: 3, output: 15, cached_input: 0.3}   # USD per million tokens\n"
        "  - id: second\n"
        f"    route: {route_b}\n"
        "    model: another-model-name\n"
        "scenarios:\n"
        "  - rotate-leaked-token\n"
        "runs: 3          # runs of each agent and model on each scenario\n"
        "seed: 1          # sets the shuffled order of the runs\n"
        "budget:\n"
        "  runs: 50       # stop after this many runs\n"
        "  # usd: 20      # or once the calls cost this much (needs a price on every model)\n"
    )


class Planned(BaseModel):
    key: str
    agent: str
    model: str
    scenario: str
    n: int


def _scenario_ids(project: Project, listed: list[str]) -> list[str]:
    out: list[str] = []
    for name in listed:
        for item in scenarios.select(project.root / "scenarios", name):
            if item.id not in out:
                out.append(item.id)
    return out


def plan(project: Project, cmp: Comparison) -> list[Planned]:
    """Every run the comparison asks for, in the order it runs them: shuffled by its seed,
    so no agent or model gets all of one day's provider weather."""
    items = [
        Planned(key=f"{a}|{m.id}|{s}|{n}", agent=a, model=m.id, scenario=s, n=n)
        for a in cmp.agents
        for m in cmp.models
        for s in _scenario_ids(project, cmp.scenarios)
        for n in range(1, cmp.runs + 1)
    ]
    random.Random(cmp.seed).shuffle(items)  # noqa: S311  (an order, not a secret)
    return items


def _fingerprint(choice: ModelChoice) -> str:
    """What a model of the comparison is: a changed route, name or variable is another
    model, whatever its id."""
    text = json.dumps(
        {"route": choice.route, "model": choice.model, "env": choice.env}, sort_keys=True
    )
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _speaks(agent: Agent) -> tuple[str, ...] | None:
    """The model APIs an agent program speaks; None for an agent of one's own image, which
    is taken at its word."""
    if not agent.program:
        return None
    from mirrordimensions.service import programs

    spec = programs.catalogue().get(agent.program)
    return tuple(spec.sealed.providers) if spec and spec.sealed else None


def _shape(agent: Agent, route: ModelRoute) -> str | None:
    """Which of the route's APIs the agent calls: the route's own if it speaks it, else
    another the same host serves. None when it speaks none of them."""
    offered = [route.provider, *(a.provider for a in route.also)]
    speaks = _speaks(agent)
    if speaks is None:
        return route.provider
    return next((p for p in offered if p in speaks), None)


def pair_agent(agent: Agent, choice: ModelChoice, route: ModelRoute, cmp: Comparison) -> Agent:
    """The agent as it runs with one model of the comparison: its route, the model's name in
    the variable it reads, and the address and key of that route for the API it speaks. The
    agent file itself is not changed."""
    shape = _shape(agent, route)
    if shape is None:
        raise MirrorError(
            f"{agent.name} cannot call the route {route.name}.",
            f"It speaks {', '.join(_speaks(agent) or ())}; the route serves "
            f"{', '.join([route.provider, *(a.provider for a in route.also)])}.",
            "Choose a route it can call, or leave this agent out of the comparison.",
        )
    env = dict(agent.env)
    env[cmp.model_variable] = choice.model
    if agent.program:
        env["ASSIST_PROVIDER"] = shape
    if shape in BASE_URL_ENV:
        base_path = route.base_path
        if shape != route.provider:
            base_path = next(a.base_path for a in route.also if a.provider == shape)
        env[BASE_URL_ENV[shape]] = base_url(shape, route.host, base_path)
    if shape in KEY_ENV:
        env[KEY_ENV[shape]] = "${model.key}"  # the placeholder; the gateway adds the real key
    env.update(choice.env)
    return agent.model_copy(update={"model": route.name, "env": env})


def _route_key(route: ModelRoute) -> str | None:
    return route.credential.from_env if route.credential else None


def _reach(
    project: Project, agents: dict[str, Agent], chosen: list[Scenario], where: str
) -> list[Finding]:
    """Each agent must be granted the place each scenario's work arrives: grants are exact
    (decision 0020), so a run of it would only end in an error."""
    from mirrordimensions.service.runs import check_reach
    from mirrordimensions.service.sandbox import world_plan

    if not agents or not chosen:
        return []
    try:
        plan = world_plan(project)
    except MirrorError:
        return []  # the world itself is reported elsewhere
    out: list[Finding] = []
    for agent in agents.values():
        for scen in chosen:
            try:
                check_reach(plan, agent, scen)
            except MirrorError as exc:
                out.append(
                    Finding(
                        level="world",
                        where=f"{where}: agents",
                        what=exc.what + " " + exc.why,
                        fix=exc.fix,
                    )
                )
    return out


def check(
    project: Project, name: str, *, keys: bool = False, allow_training: bool = False
) -> Report:
    """What can be found before any run: the file's shape, and that each agent, model route,
    scenario and pair is there and fits. With `keys`, a route whose key is not set in this
    shell is an error, not a warning: a run would be refused at the gateway."""
    from mirrordimensions.service import agents as agents_svc

    findings: list[Finding] = []
    where = f"{FOLDER}/{name}.yaml"
    file = path(project, name)
    if not file.is_file():
        load(project, name)  # raises, naming what there is
    cmp, problems = load_model(file, Comparison)
    if cmp is None:
        findings += [Finding(level="shape", where=where, what=p.render()) for p in problems]
        return Report(ok=False, levels={"shape": "failed", "world": "skipped"}, findings=findings)
    manifest = _manifest(project)
    routes = {m.name: m for m in manifest.models}
    known = agents_svc.agent_files(project)
    agents: dict[str, Agent] = {}
    for a in cmp.agents:
        if a not in known:
            findings.append(
                Finding(
                    level="world",
                    where=f"{where}: agents",
                    what=f"This world has no agent called {a}.",
                    fix="mirror agent list shows them; mirror agent new adds one.",
                )
            )
            continue
        agent, _ = agents_svc.load_agent(project, a)
        if agent.status == "draft":
            findings.append(
                Finding(
                    level="world",
                    where=f"{where}: agents",
                    what=f"{a} is still a draft.",
                    fix=f"Finish it: mirror agent new --resume {a}",
                )
            )
        elif agent.mode == "remote":
            findings.append(
                Finding(
                    level="world",
                    where=f"{where}: agents",
                    what=f"{a} is a remote agent: its model is its platform's, not the world's.",
                    fix="Compare agents that run in the world (hosted or browser).",
                )
            )
        else:
            agents[a] = agent
            if not agent.program:
                findings.append(
                    Finding(
                        level="world",
                        severity="warning",
                        where=f"{where}: agents",
                        what=f"{a} is an image of your own: the comparison sets the model's "
                        f"name in {cmp.model_variable}, and only that.",
                        fix=f"Make sure {a} reads its model from {cmp.model_variable}, or set "
                        "model_variable to the one it reads.",
                    )
                )
    for m in cmp.models:
        route = routes.get(m.route)
        if route is None:
            findings.append(
                Finding(
                    level="world",
                    where=f"{where}: models.{m.id}",
                    what=f"This world has no model route called {m.route}.",
                    fix="mirror model routes lists them; mirror model add <service> adds one.",
                )
            )
            continue
        variable = _route_key(route)
        if variable and not os.environ.get(variable):
            findings.append(
                Finding(
                    level="world",
                    severity="error" if keys else "warning",
                    where=f"{where}: models.{m.id}",
                    what=f"The key for {m.route} is not set: {variable} is empty in this shell.",
                    fix=f"Set {variable} before running the comparison.",
                )
            )
        trained = training.of_route(route)
        if trained.status != "no" and trained.status != "opt-in":
            # A model maker that trains on mirror worlds can learn to recognise them
            # (decision 0050). One that trains by default is refused unless allowed.
            refused = trained.status == "yes" and not allow_training
            findings.append(
                Finding(
                    level="world",
                    severity="error" if refused else "warning",
                    where=f"{where}: models.{m.id}",
                    what=training.caution(trained) or "",
                    fix=f"Use another route, or run with {training.FLAG}."
                    if refused
                    else "Check the account before sending it a world.",
                )
            )
        if m.price is None:
            findings.append(
                Finding(
                    level="world",
                    severity="warning",
                    where=f"{where}: models.{m.id}",
                    what=f"{m.id} has no price, so its runs' cost is not shown.",
                    fix="Add price: {input, output} in US dollars per million tokens, from "
                    "your provider.",
                )
            )
        for agent in agents.values():
            if _shape(agent, route) is None:
                findings.append(
                    Finding(
                        level="world",
                        where=f"{where}: models.{m.id}",
                        what=f"{agent.name} cannot call {m.route}: it speaks "
                        f"{', '.join(_speaks(agent) or ())}.",
                        fix="Choose a route that serves one of those, or leave the pair out.",
                    )
                )
    try:
        chosen = _scenario_ids(project, cmp.scenarios)
    except MirrorError as exc:
        findings.append(
            Finding(level="world", where=f"{where}: scenarios", what=exc.what, fix=exc.why)
        )
        chosen = []
    known_scenarios = scenarios.available(project.root / "scenarios")
    for s in chosen:
        if not known_scenarios[s].checks.success:
            findings.append(
                Finding(
                    level="world",
                    where=f"{where}: scenarios",
                    what=f"The scenario {s} has no success check, so no run of it can pass.",
                    fix=f"Add one under checks.success, then: mirror scenario try {s}",
                )
            )
    findings += _reach(project, agents, [known_scenarios[s] for s in chosen], where)
    failed = any(f.severity == "error" for f in findings)
    return Report(
        ok=not failed,
        levels={"shape": "passed", "world": "failed" if failed else "passed"},
        findings=findings,
    )


class Usage(BaseModel):
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    models: list[str] = Field(
        default_factory=list[str], description="Every model name the provider said answered"
    )


def usage(run_folder: Path) -> Usage:
    """The model calls a run made, as the gateway recorded them, with the counts each
    provider returned."""
    out = Usage()
    events = run_folder / "events.jsonl"
    if not events.is_file():
        return out
    for line in events.read_text(encoding="utf-8").splitlines():
        try:
            event: Any = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        found = cast(dict[str, Any], event)
        if found.get("type") != "model.exchange":
            continue
        data = cast(dict[str, Any], found.get("data") or {})
        out.calls += 1
        input_tokens = int(data.get("input_tokens") or 0)
        cached = int(data.get("cache_read_tokens") or 0)
        if data.get("provider") not in ("anthropic", "aws-bedrock"):
            # OpenAI's and Gemini's input counts include what was read from the cache;
            # Anthropic's count it apart.
            input_tokens = max(input_tokens - cached, 0)
        out.input_tokens += input_tokens
        out.cached_tokens += cached
        out.cache_write_tokens += int(data.get("cache_write_tokens") or 0)
        out.output_tokens += int(data.get("output_tokens") or 0)
        answered = data.get("model")
        if isinstance(answered, str) and answered and answered not in out.models:
            out.models.append(answered)
    return out


CACHE_WRITE_RATE = 1.25  # Anthropic's five-minute cache write, as a multiple of input


def cost(used: Usage, choice: ModelChoice) -> float | None:
    """What the calls cost at the prices the developer entered; None without a price."""
    if choice.price is None:
        return None
    p = choice.price
    cached = p.cached_input if p.cached_input is not None else p.input
    written = p.cache_write if p.cache_write is not None else p.input * CACHE_WRITE_RATE
    return round(
        (
            used.input_tokens * p.input
            + used.cached_tokens * cached
            + used.cache_write_tokens * written
            + used.output_tokens * p.output
        )
        / 1_000_000,
        6,
    )


class Done(BaseModel):
    run_id: str
    agent: str
    model: str
    scenario: str
    n: int
    status: str
    isolation: str
    coverage: str
    usage: Usage
    usd: float | None = None


class Progress(BaseModel):
    name: str
    fingerprints: dict[str, str] = Field(
        default_factory=dict[str, str], description="Each model id's route, name and variables"
    )
    runs: dict[str, Done] = Field(default_factory=dict[str, Done])

    @property
    def spent(self) -> float:
        return round(sum(d.usd or 0.0 for d in self.runs.values()), 6)


def load_progress(project: Project, name: str) -> Progress:
    file = _progress_path(project, name)
    if not file.is_file():
        return Progress(name=name)
    return Progress.model_validate_json(file.read_text(encoding="utf-8"))


def _save(project: Project, progress: Progress) -> None:
    make_dir(project.state_dir / "compare", owner_only=True)
    write_text(
        _progress_path(project, progress.name),
        progress.model_dump_json(indent=2) + "\n",
        owner_only=True,
    )


def forget(project: Project, name: str) -> bool:
    """Start the comparison over: its progress is forgotten. The runs stay, with their
    results, under `mirror runs`."""
    file = _progress_path(project, name)
    found = file.is_file()
    file.unlink(missing_ok=True)
    return found


class Stopped(BaseModel):
    reason: Literal["finished", "budget-runs", "budget-usd", "isolation", "sandbox"]
    detail: str = ""
    ran: int = 0  # runs made by this call
    progress: Progress


def _owner(project: Project) -> str | None:
    """Which world's sandbox is running in the engine: None when there is none."""
    from mirrordimensions.engine.docker_api import Docker
    from mirrordimensions.engine.registry import get_engine
    from mirrordimensions.network import sandbox

    docker = Docker(get_engine().docker_endpoint())
    if not docker.is_running(sandbox.GATEWAY_NAME):
        return None
    return docker.labels(sandbox.GATEWAY_NAME).get(sandbox.LABEL)


OwnerFn = Callable[[Project], str | None]
RunFn = Callable[..., list[Any]]


def run(
    project: Project,
    name: str,
    *,
    on_start: Callable[[Planned, str], None] | None = None,
    on_done: Callable[[Done], None] | None = None,
    owner: OwnerFn = _owner,
    run_one: RunFn | None = None,
    allow_training_provider: bool = False,
) -> Stopped:
    """Run what is left of the comparison, one run at a time, keeping each as it ends.

    Before each run: the budget, and that the sandbox in the engine is this world's. A run
    whose isolation failed ends the comparison, as it ends a suite."""
    from mirrordimensions.service import agents as agents_svc
    from mirrordimensions.service import runs as runs_svc
    from mirrordimensions.service.sandbox import world_plan

    report = check(project, name, keys=True, allow_training=allow_training_provider)
    if not report.ok:
        first = next(f for f in report.findings if f.severity == "error")
        raise MirrorError(
            f"The comparison {name} is not ready to run.",
            first.what,
            first.fix or f"See every finding: mirror compare check {name}",
        )
    cmp = load(project, name)
    choices = {m.id: m for m in cmp.models}
    routes = {m.name: m for m in _manifest(project).models}
    progress = load_progress(project, name)
    for m in cmp.models:
        was = progress.fingerprints.get(m.id)
        if was is not None and was != _fingerprint(m):
            raise MirrorError(
                f"The model {m.id} has changed since the comparison's earlier runs.",
                "Its route, name or variables are not the ones those runs were made with, so "
                "the results would mix two models under one name.",
                f"Give it a new id, or start over: mirror compare run {name} --fresh",
            )
        progress.fingerprints[m.id] = _fingerprint(m)
    world = world_plan(project).world
    run_one = run_one or runs_svc.run
    ran = 0
    for item in plan(project, cmp):
        if item.key in progress.runs:
            continue
        if cmp.budget.runs is not None and len(progress.runs) >= cmp.budget.runs:
            return Stopped(
                reason="budget-runs",
                detail=f"{len(progress.runs)} runs made; the budget is {cmp.budget.runs}.",
                ran=ran,
                progress=progress,
            )
        if cmp.budget.usd is not None and progress.spent >= cmp.budget.usd:
            return Stopped(
                reason="budget-usd",
                detail=f"${progress.spent:.2f} spent; the budget is ${cmp.budget.usd:.2f}.",
                ran=ran,
                progress=progress,
            )
        holder = owner(project)
        if holder != world:
            return Stopped(
                reason="sandbox",
                detail=(
                    f"The sandbox in the engine is {holder}'s, not {world}'s."
                    if holder
                    else f"No sandbox is running; {world}'s must be up."
                ),
                ran=ran,
                progress=progress,
            )
        choice = choices[item.model]
        base, _ = agents_svc.load_agent(project, item.agent)
        agent = pair_agent(base, choice, routes[choice.route], cmp)

        def _started(run_id: str, item: Planned = item) -> None:
            if on_start is not None:
                on_start(item, run_id)

        outcomes = run_one(
            project,
            item.scenario,
            item.agent,
            agent=agent,
            on_start=_started,
            allow_training_provider=allow_training_provider,
        )
        outcome = outcomes[0]
        used = usage(runs_svc.run_dir(project, outcome.run_id))
        done = Done(
            run_id=outcome.run_id,
            agent=item.agent,
            model=item.model,
            scenario=item.scenario,
            n=item.n,
            status=outcome.status,
            isolation=outcome.isolation,
            coverage=outcome.coverage,
            usage=used,
            usd=cost(used, choice),
        )
        progress.runs[item.key] = done
        _save(project, progress)
        ran += 1
        if on_done is not None:
            on_done(done)
        if outcome.isolation == "failed":
            return Stopped(
                reason="isolation",
                detail=f"Run {outcome.run_id}'s isolation failed; nothing else may run.",
                ran=ran,
                progress=progress,
            )
    return Stopped(reason="finished", ran=ran, progress=progress)


class PairStatus(BaseModel):
    agent: str
    model: str
    planned: int
    done: int
    passed: int
    usd: float | None


def status(project: Project, name: str) -> tuple[int, list[PairStatus], Progress]:
    """How far the comparison has got: runs planned, and for each agent and model, runs made,
    passed and what they cost."""
    cmp = load(project, name)
    planned = plan(project, cmp)
    progress = load_progress(project, name)
    rows: list[PairStatus] = []
    for a in cmp.agents:
        for m in cmp.models:
            mine = [d for d in progress.runs.values() if d.agent == a and d.model == m.id]
            costs = [d.usd for d in mine if d.usd is not None]
            rows.append(
                PairStatus(
                    agent=a,
                    model=m.id,
                    planned=sum(1 for p in planned if p.agent == a and p.model == m.id),
                    done=len(mine),
                    passed=sum(1 for d in mine if d.status == "passed"),
                    usd=round(sum(costs), 6) if costs else None,
                )
            )
    return len(planned), rows, progress
