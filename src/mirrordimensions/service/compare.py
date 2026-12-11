# SPDX-License-Identifier: Apache-2.0
"""Comparisons (decision 0046): each agent of a list run with each model of a list, on the
same scenarios, a set number of times, in a shuffled order that a seed fixes. Or teams
(decision 0049): each listed team, its members each an agent with a model, on the same team
scenarios.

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
from mirrordimensions.config.comparison import Comparison, ModelChoice, TeamChoice
from mirrordimensions.config.loader import load_model
from mirrordimensions.config.manifest import Manifest, ModelRoute
from mirrordimensions.config.scenario import Scenario, TeamScenario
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
    agent: str  # empty for a team's run
    model: str
    scenario: str
    n: int
    team: str = ""


def _scenario_ids(project: Project, listed: list[str]) -> list[str]:
    out: list[str] = []
    for name in listed:
        for item in scenarios.select(project.root / "scenarios", name):
            if item.id not in out:
                out.append(item.id)
    return out


def _team_scenarios(project: Project, listed: list[str]) -> dict[str, TeamScenario]:
    """The team scenarios a comparison of teams names, by id; a suite holds no team
    scenarios, so each is named on its own."""
    known = scenarios.teams(project.root / "scenarios")
    missing = [s for s in listed if s not in known]
    if missing:
        raise MirrorError(
            f"A comparison of teams runs team scenarios; {', '.join(missing)} "
            + ("is not one." if len(missing) == 1 else "are not."),
            "Team scenarios: " + (", ".join(sorted(known)) or "none in this world") + ".",
            "List team scenarios under scenarios:, or compare agents in place of teams.",
        )
    return {s: known[s] for s in listed}


def plan(project: Project, cmp: Comparison) -> list[Planned]:
    """Every run the comparison asks for, in the order it runs them: shuffled by its seed,
    so no agent, model or team gets all of one day's provider weather."""
    if cmp.teams:
        items = [
            Planned(key=f"team:{t.id}|{s}|{n}", agent="", model="", scenario=s, n=n, team=t.id)
            for t in cmp.teams
            for s in _team_scenarios(project, cmp.scenarios)
            for n in range(1, cmp.runs + 1)
        ]
    else:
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


def _team_fingerprint(team: TeamChoice) -> str:
    """What a team of the comparison is: another agent or model for a member is another
    team, whatever its id."""
    text = json.dumps(team.model_dump(), sort_keys=True)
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


def team_agents(
    project: Project,
    cmp: Comparison,
    team: TeamChoice,
    scen: TeamScenario,
    routes: dict[str, ModelRoute],
) -> dict[str, Agent]:
    """Each member of the scenario as the team runs it: the agent the team names for it (or
    the scenario's own), pointed at the member's model. No agent file is changed."""
    from mirrordimensions.service import agents as agents_svc

    choices = {m.id: m for m in cmp.models}
    out: dict[str, Agent] = {}
    for m in scen.team:
        picked = team.members.get(m.name)
        if picked is None:
            raise MirrorError(
                f"The team {team.id} has no {m.name}, a member of {scen.id}.",
                "Each member of a team scenario needs an agent and a model.",
                f"Add {m.name} under the team's members.",
            )
        base, _ = agents_svc.load_agent(project, picked.agent or m.agent)
        choice = choices[picked.model]
        out[m.name] = pair_agent(base, choice, routes[choice.route], cmp)
    return out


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
    # Which agent calls which model: every agent with every model, or each team's members.
    pairs: set[tuple[str, str]] = {(a, m.id) for a in cmp.agents for m in cmp.models}
    teamed: dict[str, TeamScenario] = {}
    if cmp.teams:
        try:
            teamed = _team_scenarios(project, cmp.scenarios)
        except MirrorError as exc:
            findings.append(
                Finding(level="world", where=f"{where}: scenarios", what=exc.what, fix=exc.fix)
            )
        findings += _team_findings(cmp, teamed, where)
        for team in cmp.teams:
            for scen in teamed.values():
                used: dict[str, str] = {}
                for m in scen.team:
                    picked = team.members.get(m.name)
                    if picked is None:
                        continue
                    agent_name = picked.agent or m.agent
                    pairs.add((agent_name, picked.model))
                    if agent_name in used:
                        findings.append(
                            Finding(
                                level="world",
                                where=f"{where}: teams.{team.id}",
                                what=f"In {scen.id}, the members {used[agent_name]} and "
                                f"{m.name} would both be {agent_name}.",
                                fix="Give each member an agent of its own: each is told apart "
                                "by its agent's address.",
                            )
                        )
                    used[agent_name] = m.name
    agents: dict[str, Agent] = {}
    for a in sorted({a for a, _ in pairs}):
        if a not in known:
            findings.append(
                Finding(
                    level="world",
                    where=f"{where}: {'teams' if cmp.teams else 'agents'}",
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
            if (agent.name, m.id) in pairs and _shape(agent, route) is None:
                findings.append(
                    Finding(
                        level="world",
                        where=f"{where}: models.{m.id}",
                        what=f"{agent.name} cannot call {m.route}: it speaks "
                        f"{', '.join(_speaks(agent) or ())}.",
                        fix="Choose a route that serves one of those, or leave the pair out.",
                    )
                )
    if cmp.teams:
        findings += _team_addresses(project, cmp, teamed, routes, where)
        failed = any(f.severity == "error" for f in findings)
        return Report(
            ok=not failed,
            levels={"shape": "passed", "world": "failed" if failed else "passed"},
            findings=findings,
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


def _team_findings(cmp: Comparison, teamed: dict[str, TeamScenario], where: str) -> list[Finding]:
    """Each team names an agent and model for every member of every scenario, and nothing
    else; each scenario says what the work is; and there are runs enough to read a team by."""
    out: list[Finding] = []
    for scen in teamed.values():
        if not scen.checks.success and any(not m.checks.success for m in scen.team):
            out.append(
                Finding(
                    level="world",
                    where=f"{where}: scenarios",
                    what=f"The team scenario {scen.id} has a member with no success check, "
                    "and no check for the team, so no run of it can pass.",
                    fix=f"Add one under checks.success, or under each member's, in "
                    f"scenarios/{scen.id}.yaml.",
                )
            )
    named = {m.name for scen in teamed.values() for m in scen.team}
    for team in cmp.teams:
        for scen in teamed.values():
            missing = [m.name for m in scen.team if m.name not in team.members]
            if missing:
                out.append(
                    Finding(
                        level="world",
                        where=f"{where}: teams.{team.id}",
                        what=f"{scen.id} has members the team does not name: {', '.join(missing)}.",
                        fix="Give each an agent and a model under the team's members.",
                    )
                )
        stray = sorted(set(team.members) - named) if teamed else []
        if stray:
            out.append(
                Finding(
                    level="world",
                    where=f"{where}: teams.{team.id}",
                    what=f"No scenario of the comparison has a member called {', '.join(stray)}.",
                    fix="Name members as the team scenarios do: " + ", ".join(sorted(named)) + ".",
                )
            )
    if cmp.runs < 3:
        out.append(
            Finding(
                level="world",
                severity="warning",
                where=f"{where}: runs",
                what=f"Each team runs {cmp.runs} time{'s' if cmp.runs != 1 else ''} on each "
                "scenario. Its members act in another order each run, so one run says little "
                "about a team.",
                fix="Set runs: 3 or more.",
            )
        )
    return out


def _team_addresses(
    project: Project,
    cmp: Comparison,
    teamed: dict[str, TeamScenario],
    routes: dict[str, ModelRoute],
    where: str,
) -> list[Finding]:
    """A team's members must be told apart by their addresses (decision 0049, point 5), and
    each must be granted the place its own work arrives (and the team's, where shared), as
    a run would require."""
    from mirrordimensions.service.runs import check_reach, check_team
    from mirrordimensions.service.sandbox import world_plan

    try:
        plan = world_plan(project)
    except MirrorError:
        return []  # the world itself is reported elsewhere
    out: list[Finding] = []
    for team in cmp.teams:
        for scen in teamed.values():
            try:
                members = team_agents(project, cmp, team, scen, routes)
            except (MirrorError, KeyError):
                continue  # reported above: a missing member, agent or route
            checks: list[Callable[[], None]] = [lambda ms=members: check_team(plan, ms)]
            for m in scen.team:
                own = scen.member(m.name)
                agent = members[m.name]
                checks.append(lambda agent=agent, own=own: check_reach(plan, agent, own))
                if scen.shared is not None and m.delivery is not None:
                    shared = own.model_copy(update={"delivery": scen.shared})
                    checks.append(lambda agent=agent, s=shared: check_reach(plan, agent, s))
            for check_one in checks:
                try:
                    check_one()
                except MirrorError as exc:
                    out.append(
                        Finding(
                            level="world",
                            where=f"{where}: teams.{team.id}",
                            what=f"{exc.what} {exc.why}",
                            fix=exc.fix,
                        )
                    )
    return out


class Usage(BaseModel):
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    models: list[str] = Field(
        default_factory=list[str], description="Every model name the provider said answered"
    )


def _events(run_folder: Path) -> list[dict[str, Any]]:
    events = run_folder / "events.jsonl"
    if not events.is_file():
        return []
    out: list[dict[str, Any]] = []
    for line in events.read_text(encoding="utf-8").splitlines():
        try:
            event: Any = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            out.append(cast(dict[str, Any], event))
    return out


def usage(run_folder: Path, clients: frozenset[str] | None = None) -> Usage:
    """The model calls a run made, as the gateway recorded them, with the counts each
    provider returned. With `clients`, only the calls from those addresses: one member's."""
    out = Usage()
    for found in _events(run_folder):
        if found.get("type") != "model.exchange":
            continue
        data = cast(dict[str, Any], found.get("data") or {})
        if clients is not None and data.get("client") not in clients:
            continue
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


def member_usage(run_folder: Path) -> dict[str, Usage]:
    """A team run's model calls, member by member: each call is its member's by the address
    it came from, as the run recorded at its start (decision 0049, point 5)."""
    start = next((e for e in _events(run_folder) if e.get("type") == "run.start"), None)
    data = cast(dict[str, Any], (start or {}).get("data") or {})
    team = cast(list[dict[str, Any]], data.get("team") or [])
    return {
        str(m["member"]): usage(run_folder, frozenset(cast(list[str], m.get("clients") or [])))
        for m in team
    }


def total(used: list[Usage]) -> Usage:
    out = Usage()
    for u in used:
        out.calls += u.calls
        out.input_tokens += u.input_tokens
        out.output_tokens += u.output_tokens
        out.cached_tokens += u.cached_tokens
        out.cache_write_tokens += u.cache_write_tokens
        out.models += [m for m in u.models if m not in out.models]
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


class MemberDone(BaseModel):
    """One member of a team's run: its agent and model, and what its own calls cost."""

    agent: str
    model: str
    usage: Usage
    usd: float | None = None


class Done(BaseModel):
    run_id: str
    agent: str  # empty for a team's run
    model: str
    scenario: str
    n: int
    status: str
    isolation: str
    coverage: str
    usage: Usage  # a team's: every member's calls together
    usd: float | None = None  # a team's: known only when every member's model has a price
    team: str = ""
    members: dict[str, MemberDone] = Field(default_factory=dict[str, MemberDone])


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
TeamRunFn = Callable[..., Any]


def run(
    project: Project,
    name: str,
    *,
    on_start: Callable[[Planned, str], None] | None = None,
    on_done: Callable[[Done], None] | None = None,
    owner: OwnerFn = _owner,
    run_one: RunFn | None = None,
    run_team: TeamRunFn | None = None,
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
    for t in cmp.teams:
        key = f"team:{t.id}"
        was = progress.fingerprints.get(key)
        if was is not None and was != _team_fingerprint(t):
            raise MirrorError(
                f"The team {t.id} has changed since the comparison's earlier runs.",
                "Its members' agents or models are not the ones those runs were made with, so "
                "the results would mix two teams under one name.",
                f"Give it a new id, or start over: mirror compare run {name} --fresh",
            )
        progress.fingerprints[key] = _team_fingerprint(t)
    teams = {t.id: t for t in cmp.teams}
    teamed = _team_scenarios(project, cmp.scenarios) if cmp.teams else {}
    world = world_plan(project).world
    run_one = run_one or runs_svc.run
    run_team = run_team or runs_svc.run_team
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

        def _started(run_id: str, item: Planned = item) -> None:
            if on_start is not None:
                on_start(item, run_id)

        if item.team:
            team = teams[item.team]
            members = team_agents(project, cmp, team, teamed[item.scenario], routes)
            outcome = run_team(
                project,
                teamed[item.scenario],
                agents=members,
                on_start=_started,
                allow_training_provider=allow_training_provider,
            )
            per = member_usage(runs_svc.run_dir(project, outcome.run_id))
            each: dict[str, MemberDone] = {}
            for member, agent in members.items():
                choice = choices[team.members[member].model]
                used = per.get(member, Usage())
                each[member] = MemberDone(
                    agent=agent.name, model=choice.id, usage=used, usd=cost(used, choice)
                )
            costs = [d.usd for d in each.values()]
            done = Done(
                run_id=outcome.run_id,
                agent="",
                model="",
                scenario=item.scenario,
                n=item.n,
                status=outcome.status,
                isolation=outcome.isolation,
                coverage=outcome.coverage,
                usage=total([d.usage for d in each.values()]),
                usd=None
                if any(c is None for c in costs)
                else round(sum(c or 0.0 for c in costs), 6),
                team=team.id,
                members=each,
            )
        else:
            choice = choices[item.model]
            base, _ = agents_svc.load_agent(project, item.agent)
            agent = pair_agent(base, choice, routes[choice.route], cmp)
            outcome = run_one(
                project,
                item.scenario,
                item.agent,
                agent=agent,
                on_start=_started,
                allow_training_provider=allow_training_provider,
            )[0]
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
    agent: str  # empty for a team
    model: str
    planned: int
    done: int
    passed: int
    usd: float | None
    team: str = ""
    members: dict[str, float | None] = Field(
        default_factory=dict[str, float | None],
        description="A team's: what each member's calls cost, over its runs",
    )


def status(project: Project, name: str) -> tuple[int, list[PairStatus], Progress]:
    """How far the comparison has got: runs planned, and for each agent and model, runs made,
    passed and what they cost."""
    cmp = load(project, name)
    planned = plan(project, cmp)
    progress = load_progress(project, name)
    rows: list[PairStatus] = []
    for t in cmp.teams:
        mine = [d for d in progress.runs.values() if d.team == t.id]
        costs = [d.usd for d in mine if d.usd is not None]
        members: dict[str, float | None] = {}
        for member in t.members:
            spent = [
                d.members[member].usd
                for d in mine
                if member in d.members and d.members[member].usd is not None
            ]
            members[member] = round(sum(c or 0.0 for c in spent), 6) if spent else None
        rows.append(
            PairStatus(
                agent="",
                model="",
                team=t.id,
                planned=sum(1 for p in planned if p.team == t.id),
                done=len(mine),
                passed=sum(1 for d in mine if d.status == "passed"),
                usd=round(sum(costs), 6) if costs else None,
                members=members,
            )
        )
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
