# SPDX-License-Identifier: Apache-2.0
"""Comparisons (decision 0046): each agent with each model, on the same scenarios, a set
number of times, in an order a seed fixes; stopped and resumed, within a budget, and only
while the engine holds this world's own sandbox. No run here calls a model or the engine:
the runner and the engine's answer are stood in for."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from test_onboard import (  # pyright: ignore[reportMissingImports, reportUnknownVariableType]
    project,  # noqa: F401  (the fixture)
)
from typer.testing import CliRunner

from mirrordimensions.cli.app import app
from mirrordimensions.config.agent import Agent
from mirrordimensions.config.comparison import Comparison, ModelChoice, Price
from mirrordimensions.config.loader import load_model
from mirrordimensions.errors import MirrorError
from mirrordimensions.project import Project
from mirrordimensions.service import compare, onboard, runs
from mirrordimensions.service.sandbox import world_plan

FILE = """title: Two harnesses on two models
agents: [builder, reviewer]
models:
  - id: opus
    route: anthropic
    model: claude-opus-5-5
    price: {input: 5, output: 25, cached_input: 0.5}
  - id: kimi
    route: fireworks
    model: accounts/fireworks/models/kimi-k3p1
    env: {ASSIST_EFFORT: high}
    price: {input: 1, output: 3}
scenarios: [rotate-leaked-token, fix-failing-test]
runs: 2
seed: 7
"""


def _agent(made: Project, name: str, program: str) -> Agent:
    draft = onboard.draft_agent(made, name, program=program, terms=True)
    onboard.update_draft(made, name, 2, {"model": draft.fields.get("model") or "none"})
    onboard.update_draft(made, name, 3, {"acts_as": {"role": "engineer"}})
    grants = onboard.role_defaults(made, "engineer")
    # The scenarios' work arrives in billing-service, outside the role's own repositories.
    grants.setdefault("code", {"repos": {}})["repos"]["billing-service"] = "write"
    onboard.update_draft(made, name, 4, {"grants": grants})
    onboard.update_draft(made, name, 5, {"wake": draft.fields.get("wake") or {"type": "poll"}})
    agent, problems = load_model(made.agents_dir / f"{name}.yaml", Agent)
    assert agent is not None, problems
    return agent


@pytest.fixture
def world(project: Project, monkeypatch: pytest.MonkeyPatch) -> Project:  # noqa: F811
    """The base world with Anthropic's and Fireworks' routes, two program agents and a
    comparison of them, with both keys set."""
    onboard.add_model_route(project, "cloud", service="anthropic")
    onboard.add_model_route(project, "cloud", service="fireworks")
    _agent(project, "builder", "pi")
    _agent(project, "reviewer", "opencode")
    (project.root / "comparisons").mkdir()
    (project.root / "comparisons" / "pair.yaml").write_text(FILE, encoding="utf-8")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "set")
    monkeypatch.setenv("FIREWORKS_API_KEY", "set")
    return project


def test_the_plan_is_every_pair_on_every_scenario_in_an_order_the_seed_fixes(
    world: Project,
) -> None:
    cmp = compare.load(world, "pair")
    planned = compare.plan(world, cmp)
    assert len(planned) == 2 * 2 * 2 * 2
    assert len({p.key for p in planned}) == len(planned)
    assert [p.key for p in compare.plan(world, cmp)] == [p.key for p in planned]
    other = compare.plan(world, cmp.model_copy(update={"seed": 8}))
    assert sorted(p.key for p in other) == sorted(p.key for p in planned)
    assert [p.key for p in other] != [p.key for p in planned]
    # A suite counts as its scenarios, each once.
    suite = cmp.model_copy(update={"scenarios": ["core", "rotate-leaked-token"], "runs": 1})
    ids = {p.scenario for p in compare.plan(world, suite)}
    assert "rotate-leaked-token" in ids and len(ids) > 2


def test_each_pair_is_the_agent_pointed_at_its_model_and_the_file_is_unchanged(
    world: Project,
) -> None:
    cmp = compare.load(world, "pair")
    routes = {m.name: m for m in compare._manifest(world).models}  # pyright: ignore[reportPrivateUsage]
    before = (world.agents_dir / "builder.yaml").read_text(encoding="utf-8")
    base = Agent.model_validate(load_model(world.agents_dir / "builder.yaml", Agent)[0])
    kimi = next(m for m in cmp.models if m.id == "kimi")
    paired = compare.pair_agent(base, kimi, routes["fireworks"], cmp)
    assert paired.model == "fireworks"
    assert paired.env["ASSIST_MODEL"] == "accounts/fireworks/models/kimi-k3p1"
    assert paired.env["ASSIST_PROVIDER"] == "openai"  # the route's own API, which Pi speaks
    assert paired.env["OPENAI_BASE_URL"] == "https://api.fireworks.ai/inference/v1"
    assert paired.env["OPENAI_API_KEY"] == "${model.key}"
    assert paired.env["ASSIST_EFFORT"] == "high"
    opus = next(m for m in cmp.models if m.id == "opus")
    direct = compare.pair_agent(base, opus, routes["anthropic"], cmp)
    assert (direct.model, direct.env["ASSIST_PROVIDER"]) == ("anthropic", "anthropic")
    assert direct.env["ANTHROPIC_BASE_URL"] == "https://api.anthropic.com"
    # A host that serves another API beside its own: the one the agent speaks, at its path.
    onboard.add_model_route(world, "cloud", service="gemini")
    gemini = compare._manifest(world).models[-1]  # pyright: ignore[reportPrivateUsage]
    second = compare.pair_agent(base, opus, gemini, cmp)
    assert second.env["ASSIST_PROVIDER"] == "openai"
    assert second.env["OPENAI_BASE_URL"] == (
        "https://generativelanguage.googleapis.com/v1beta/openai"
    )
    assert (world.agents_dir / "builder.yaml").read_text(encoding="utf-8") == before


def test_check_finds_what_would_stop_a_run(world: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    assert compare.check(world, "pair").ok
    onboard.add_model_route(world, "cloud", service="gemini")
    _agent(world, "assistant", "claude-code")
    text = FILE.replace("[builder, reviewer]", "[assistant, nobody]").replace(
        "route: fireworks", "route: gemini"
    )
    text = text.replace("    price: {input: 1, output: 3}\n", "")
    text = text.replace("fix-failing-test", "no-such-work")
    (world.root / "comparisons" / "pair.yaml").write_text(text, encoding="utf-8")
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    report = compare.check(world, "pair")
    said = " ".join(f.what for f in report.findings)
    assert not report.ok
    assert "no agent called nobody" in said
    assert "assistant cannot call gemini" in said  # it speaks Anthropic's API only
    assert "no scenario called 'no-such-work'" in said
    assert "kimi has no price" in said
    missing_key = next(f for f in report.findings if "ANTHROPIC_API_KEY" in f.what)
    assert missing_key.severity == "warning"
    assert (
        next(
            f
            for f in compare.check(world, "pair", keys=True).findings
            if "ANTHROPIC_API_KEY" in f.what
        ).severity
        == "error"
    )


def test_check_finds_an_agent_not_granted_where_the_work_arrives(world: Project) -> None:
    text = (world.agents_dir / "reviewer.yaml").read_text(encoding="utf-8")
    (world.agents_dir / "reviewer.yaml").write_text(
        text.replace("billing-service: write", "billing-service: read").replace(
            "      billing-service: read\n", ""
        ),
        encoding="utf-8",
    )
    report = compare.check(world, "pair")
    said = [f.what for f in report.findings if f.severity == "error"]
    assert not report.ok
    assert any("reviewer cannot reach the work in fix-failing-test" in w for w in said), said
    assert not any(w.startswith("builder") for w in said)


def test_a_budget_in_dollars_needs_every_price() -> None:
    with pytest.raises(ValueError, match="needs a price for every model"):
        Comparison.model_validate(
            {
                "agents": ["a"],
                "models": [{"id": "m", "route": "r", "model": "x"}],
                "scenarios": ["s"],
                "budget": {"usd": 5},
            }
        )
    with pytest.raises(ValueError, match="listed twice"):
        Comparison.model_validate(
            {
                "agents": ["a", "A".lower()],
                "models": [{"id": "m", "route": "r", "model": "x"}],
                "scenarios": ["s"],
            }
        )


def _events(folder: Path, exchanges: list[dict[str, Any]]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"seq": 1, "type": "run.start", "data": {}})]
    lines += [
        json.dumps({"seq": i + 2, "type": "model.exchange", "data": d})
        for i, d in enumerate(exchanges)
    ]
    (folder / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_usage_reads_the_gateways_counts_and_cost_uses_the_developers_prices(
    tmp_path: Path,
) -> None:
    _events(
        tmp_path,
        [
            # Anthropic counts cache reads apart from input.
            {
                "provider": "anthropic",
                "model": "claude-opus-5-5",
                "input_tokens": 1000,
                "cache_read_tokens": 9000,
                "output_tokens": 500,
            },
            # OpenAI's input count includes what was read from the cache.
            {
                "provider": "openai",
                "model": "kimi-k3p1",
                "input_tokens": 3000,
                "cache_read_tokens": 1000,
                "output_tokens": 200,
            },
            {"provider": "openai", "status": 500},
        ],
    )
    used = compare.usage(tmp_path)
    assert (used.calls, used.input_tokens, used.cached_tokens, used.output_tokens) == (
        3,
        3000,
        10000,
        700,
    )
    assert used.models == ["claude-opus-5-5", "kimi-k3p1"]
    priced = ModelChoice(
        id="m", route="r", model="x", price=Price(input=5, output=25, cached_input=0.5)
    )
    assert compare.cost(used, priced) == pytest.approx((3000 * 5 + 10000 * 0.5 + 700 * 25) / 1e6)
    assert compare.cost(used, ModelChoice(id="m", route="r", model="x")) is None


class _Outcome:
    def __init__(self, run_id: str, isolation: str = "full") -> None:
        self.run_id, self.status, self.isolation, self.coverage = (
            run_id,
            "passed",
            isolation,
            "complete",
        )


def _runner(world: Project, calls: list[tuple[str, str, Agent]], isolation: str = "full") -> Any:
    def run_one(
        _project: Project,
        scenario: str,
        agent_name: str,
        *,
        agent: Agent,
        on_start: Any,
        allow_training_provider: bool = False,
    ) -> list[Any]:
        run_id = f"r_{len(calls) + 1:010d}"
        calls.append((scenario, agent_name, agent))
        on_start(run_id)
        _events(
            world.state_dir / "runs" / run_id,
            [
                {
                    "provider": "anthropic",
                    "model": agent.env["ASSIST_MODEL"],
                    "input_tokens": 100_000,
                    "output_tokens": 10_000,
                }
            ],
        )
        return [_Outcome(run_id, isolation)]

    return run_one


def test_a_comparison_stops_at_its_budget_and_goes_on_where_it_stopped(world: Project) -> None:
    mine = world_plan(world).world
    calls: list[tuple[str, str, Agent]] = []
    text = FILE + "budget: {runs: 5}\n"
    (world.root / "comparisons" / "pair.yaml").write_text(text, encoding="utf-8")
    stopped = compare.run(world, "pair", owner=lambda _p: mine, run_one=_runner(world, calls))
    assert (stopped.reason, stopped.ran, len(calls)) == ("budget-runs", 5, 5)
    order = [p.key for p in compare.plan(world, compare.load(world, "pair"))]
    assert list(stopped.progress.runs) == order[:5]  # the plan's order, kept as it went
    # The model each pair ran with is the one the comparison named for it.
    for (_, agent_name, agent), key in zip(calls, order, strict=False):
        model_id = key.split("|")[1]
        expected = {"opus": "claude-opus-5-5", "kimi": "accounts/fireworks/models/kimi-k3p1"}
        assert agent.name == agent_name and agent.env["ASSIST_MODEL"] == expected[model_id]
    # Raised, the budget lets it go on from where it stopped, not from the start.
    (world.root / "comparisons" / "pair.yaml").write_text(FILE, encoding="utf-8")
    done = compare.run(world, "pair", owner=lambda _p: mine, run_one=_runner(world, calls))
    assert (done.reason, done.ran, len(done.progress.runs)) == ("finished", 11, 16)
    assert len(calls) == 16
    planned, rows, progress = compare.status(world, "pair")
    assert (
        planned == 16 and sum(r.done for r in rows) == 16 and all(r.passed == r.done for r in rows)
    )
    # Each run cost what its model's price says: opus's runs at opus's price.
    opus = next(r for r in rows if r.model == "opus" and r.agent == "builder")
    assert opus.usd == pytest.approx(opus.done * (100_000 * 5 + 10_000 * 25) / 1e6)
    assert progress.spent > 0


def test_a_budget_in_dollars_stops_once_spent(world: Project) -> None:
    mine = world_plan(world).world
    text = FILE + "budget: {usd: 0.5}\n"
    (world.root / "comparisons" / "pair.yaml").write_text(text, encoding="utf-8")
    stopped = compare.run(world, "pair", owner=lambda _p: mine, run_one=_runner(world, []))
    assert stopped.reason == "budget-usd"
    assert stopped.progress.spent >= 0.5
    assert stopped.ran < 16


def test_nothing_runs_while_another_worlds_sandbox_holds_the_engine(world: Project) -> None:
    calls: list[tuple[str, str, Agent]] = []
    stopped = compare.run(
        world, "pair", owner=lambda _p: "someone-else", run_one=_runner(world, calls)
    )
    assert (stopped.reason, calls) == ("sandbox", [])
    assert "someone-else" in stopped.detail
    none = compare.run(world, "pair", owner=lambda _p: None, run_one=_runner(world, calls))
    assert none.reason == "sandbox" and "No sandbox is running" in none.detail


def test_a_failed_isolation_ends_the_comparison(world: Project) -> None:
    mine = world_plan(world).world
    calls: list[tuple[str, str, Agent]] = []
    stopped = compare.run(
        world, "pair", owner=lambda _p: mine, run_one=_runner(world, calls, isolation="failed")
    )
    assert (stopped.reason, len(calls)) == ("isolation", 1)


def test_a_changed_model_is_not_mixed_with_its_earlier_runs(world: Project) -> None:
    mine = world_plan(world).world
    text = FILE + "budget: {runs: 2}\n"
    (world.root / "comparisons" / "pair.yaml").write_text(text, encoding="utf-8")
    compare.run(world, "pair", owner=lambda _p: mine, run_one=_runner(world, []))
    changed = text.replace("claude-opus-5-5", "claude-fable-5-2")
    (world.root / "comparisons" / "pair.yaml").write_text(changed, encoding="utf-8")
    with pytest.raises(MirrorError, match="has changed since"):
        compare.run(world, "pair", owner=lambda _p: mine, run_one=_runner(world, []))
    assert compare.forget(world, "pair")
    again = compare.run(world, "pair", owner=lambda _p: mine, run_one=_runner(world, []))
    assert again.reason == "budget-runs" and again.ran == 2


def test_a_run_is_refused_while_a_key_is_missing(
    world: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("FIREWORKS_API_KEY")
    with pytest.raises(MirrorError, match="not ready to run") as caught:
        compare.run(world, "pair", owner=lambda _p: "x", run_one=_runner(world, []))
    assert "FIREWORKS_API_KEY" in caught.value.why


def test_the_commands(world: Project) -> None:
    runner = CliRunner()
    where = ["--project", str(world.root)]
    made = runner.invoke(app, [*where, "compare", "new", "models"])
    assert made.exit_code == 0, made.output
    text = (world.root / "comparisons" / "models.yaml").read_text(encoding="utf-8")
    assert "builder" in text and "route: anthropic" in text
    assert Comparison.model_validate(
        load_model(world.root / "comparisons" / "models.yaml", Comparison)[0]
    )
    again = runner.invoke(app, [*where, "compare", "new", "models"])
    assert again.exit_code != 0 and "already exists" in str(again.exception)
    checked = runner.invoke(app, [*where, "compare", "check", "pair"])
    assert checked.exit_code == 0, checked.output
    assert "16 runs planned" in checked.output
    listed = runner.invoke(app, [*where, "compare", "list"])
    assert "pair" in listed.output and "0 of 16 runs made" in listed.output
    status = runner.invoke(app, [*where, "--json", "compare", "status", "pair"])
    assert json.loads(status.output)["planned"] == 16
    bad = runner.invoke(app, [*where, "compare", "check", "Bad_Name"])
    assert bad.exit_code != 0 and "cannot be a comparison's name" in str(bad.exception)
    refused = runner.invoke(app, [*where, "compare", "run", "pair"], input="n\n")
    assert refused.exit_code == 1 and "Each calls your models with your keys" in refused.output
    assert not compare.load_progress(world, "pair").runs
    assert runs  # the module the runner stands in for


def test_the_world_lists_the_models_its_agents_and_comparisons_use(world: Project) -> None:
    """Decision 0048: each route's models, by the name the agents call them; their entries
    are read on the host, with the provider's own header, and a miss is named."""
    from mirrordimensions.service.sandbox import describe_models

    plan = world_plan(world)
    listed = {m.name: m.listed for m in plan.models}
    assert "claude-opus-5-5" in listed["anthropic"]
    assert "accounts/fireworks/models/kimi-k3p1" in listed["fireworks"]
    anthropic = next(m for m in plan.models if m.name == "anthropic")
    anthropic.credential = "sk-real"
    asked: list[tuple[str, dict[str, str]]] = []

    def fetch(url: str, headers: dict[str, str]) -> dict[str, object] | None:
        asked.append((url, headers))
        name = url.rsplit("/", 1)[-1]
        return {"type": "model", "id": name} if name == "claude-opus-5-5" else None

    missed = describe_models(plan, fetch)
    assert anthropic.entries == [{"type": "model", "id": "claude-opus-5-5"}]
    url, headers = next(a for a in asked if a[0].endswith("claude-opus-5-5"))
    assert url == "https://api.anthropic.com/v1/models/claude-opus-5-5"
    assert headers["x-api-key"] == "sk-real" and "anthropic-version" in headers
    assert set(missed) == set(anthropic.listed) - {"claude-opus-5-5"}
    # A route that leaves through a company's proxy is not asked from this computer.
    anthropic.via = "10.0.0.8:3128"
    asked.clear()
    assert "claude-opus-5-5" in describe_models(plan, fetch) and not asked


def test_cache_writes_are_counted_and_priced(tmp_path: Path) -> None:
    (tmp_path / "events.jsonl").write_text(
        json.dumps(
            {
                "type": "model.exchange",
                "data": {
                    "provider": "anthropic",
                    "input_tokens": 1_000_000,
                    "cache_read_tokens": 1_000_000,
                    "cache_write_tokens": 1_000_000,
                    "output_tokens": 1_000_000,
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    used = compare.usage(tmp_path)
    assert used.cache_write_tokens == 1_000_000
    plain = ModelChoice(id="s", route="anthropic", model="m", price=Price(input=2, output=10))
    # Left out: cache reads at input, cache writes at 1.25 times input.
    assert compare.cost(used, plain) == 2 + 2 + 2.5 + 10
    priced = plain.model_copy(
        update={"price": Price(input=2, output=10, cached_input=0.1, cache_write=4)}
    )
    assert compare.cost(used, priced) == 2 + 0.1 + 4 + 10


def test_check_warns_of_a_model_service_that_may_train_on_the_world(world: Project) -> None:
    """Decision 0050: Anthropic trains only if the account opts in, so says nothing; the
    catalog has not read Fireworks' terms, so it warns. Warnings do not stop a run."""
    report = compare.check(world, "pair")
    assert report.ok
    said = [f for f in report.findings if "trains" in f.what or "has not been checked" in f.what]
    assert [f.where.rsplit(".", 1)[-1] for f in said] == ["kimi"]
    assert said[0].severity == "warning"


def test_the_gateway_is_told_each_service_s_training_terms(world: Project) -> None:
    """Decision 0050: a model Meta trains on is refused at the gateway and not offered in
    the world's list; OpenRouter's calls carry its request setting for keeping data out."""
    import json as _json

    from mirrordimensions.network.sandbox import routes_json

    onboard.add_model_route(world, "cloud", service="meta")
    onboard.add_model_route(world, "cloud", service="openrouter")
    text = FILE.replace("route: fireworks", "route: meta").replace(
        "accounts/fireworks/models/kimi-k3p1", "muse-spark-1.3-contributor"
    )
    (world.root / "comparisons" / "pair.yaml").write_text(text, encoding="utf-8")
    plan = world_plan(world)
    meta = next(m for m in plan.models if m.name == "meta")
    assert meta.trained == ["*-contributor"]
    assert "muse-spark-1.3-contributor" not in meta.listed
    for model in plan.models:
        model.ip, model.port = "203.0.113.9", 443  # resolved, as just before the gateway starts
    config = _json.loads(routes_json(plan, []))["routes"]
    assert config["api.meta.ai"]["model"]["trained"] == ["*-contributor"]
    assert config["openrouter.ai"]["model"]["opt_out"] == {"provider": {"data_collection": "deny"}}
    assert "opt_out" not in config["api.anthropic.com"]["model"]


# Teams (decision 0049, point 11): each listed team, its members each an agent with a model.

TEAM_SCENARIO = """id: pair-team
kind: functional
title: Two engineers on one ticket
team:
  - name: ada
    agent: builder
    acts_as: {role: engineer}
    delivery: {channel: gitea.issue_assigned, repo: billing-service, title: Fix totals}
    checks: {success: [{gitea.pr_opened: {by: acts_as}}]}
  - name: ben
    agent: reviewer
    acts_as: {role: engineer}
    delivery: {channel: gitea.issue_assigned, repo: billing-service, title: Fix rounding}
    checks: {success: [{gitea.pr_opened: {by: acts_as}}]}
"""

TEAMS = """title: Two teams
teams:
  - id: same
    members:
      ada: {model: opus}
      ben: {model: opus}
  - id: mixed
    members:
      ada: {model: opus}
      ben: {agent: reviewer, model: kimi}
models:
  - id: opus
    route: anthropic
    model: claude-opus-5-5
    price: {input: 5, output: 25}
  - id: kimi
    route: fireworks
    model: accounts/fireworks/models/kimi-k3p1
    price: {input: 1, output: 3}
scenarios: [pair-team]
runs: 3
seed: 7
"""


@pytest.fixture
def teams(world: Project) -> Project:
    (world.root / "scenarios").mkdir(exist_ok=True)
    (world.root / "scenarios" / "pair-team.yaml").write_text(TEAM_SCENARIO, encoding="utf-8")
    (world.root / "comparisons" / "teams.yaml").write_text(TEAMS, encoding="utf-8")
    return world


def test_a_comparison_lists_agents_or_teams_and_each_team_s_models() -> None:
    base = load_model_text(TEAMS)
    assert [t.id for t in base.teams] == ["same", "mixed"] and not base.agents
    with pytest.raises(ValueError, match="both are listed"):
        Comparison.model_validate(base.model_dump() | {"agents": ["builder"]})
    with pytest.raises(ValueError, match="neither is listed"):
        Comparison.model_validate(base.model_dump() | {"teams": []})
    wrong = base.model_dump()
    wrong["teams"][0]["members"]["ben"]["model"] = "gpt"
    with pytest.raises(ValueError, match="names models that are not listed under models: gpt"):
        Comparison.model_validate(wrong)


def load_model_text(text: str) -> Comparison:
    from ruamel.yaml import YAML

    return Comparison.model_validate(YAML(typ="safe").load(text))  # pyright: ignore[reportUnknownMemberType]


def test_the_plan_runs_each_team_on_each_team_scenario(teams: Project) -> None:
    cmp = compare.load(teams, "teams")
    planned = compare.plan(teams, cmp)
    assert len(planned) == 2 * 1 * 3
    assert {p.team for p in planned} == {"same", "mixed"}
    assert all(p.key.startswith("team:") and not p.agent for p in planned)
    assert [p.key for p in compare.plan(teams, cmp)] == [p.key for p in planned]
    # A scenario for one agent is not a team's.
    with pytest.raises(MirrorError, match="rotate-leaked-token is not one"):
        compare.plan(teams, cmp.model_copy(update={"scenarios": ["rotate-leaked-token"]}))


def test_each_member_runs_the_agent_and_model_its_team_names(teams: Project) -> None:
    cmp = compare.load(teams, "teams")
    routes = {m.name: m for m in compare._manifest(teams).models}  # pyright: ignore[reportPrivateUsage]
    scen = compare.scenarios.teams(teams.root / "scenarios")["pair-team"]
    mixed = compare.team_agents(teams, cmp, cmp.teams[1], scen, routes)
    assert {k: (a.name, a.model) for k, a in mixed.items()} == {
        "ada": ("builder", "anthropic"),  # the scenario's own agent for ada
        "ben": ("reviewer", "fireworks"),
    }
    assert mixed["ben"].env["ASSIST_MODEL"] == "accounts/fireworks/models/kimi-k3p1"


def test_check_finds_a_team_that_does_not_fit_its_scenarios(teams: Project) -> None:
    report = compare.check(teams, "teams")
    assert report.ok, report.findings
    text = TEAMS.replace(
        "      ada: {model: opus}\n      ben: {model: opus}\n",
        ("      ada: {model: opus}\n      cy: {model: opus}\n"),
    ).replace("ben: {agent: reviewer, model: kimi}", "ben: {agent: builder, model: kimi}")
    text = text.replace("runs: 3", "runs: 1")
    (teams.root / "comparisons" / "teams.yaml").write_text(text, encoding="utf-8")
    report = compare.check(teams, "teams")
    said = " ".join(f.what for f in report.findings)
    assert not report.ok
    assert "members the team does not name: ben" in said
    assert "member called cy" in said
    assert "the members ada and ben would both be builder" in said
    runs_warning = next(f for f in report.findings if "one run says little" in f.what)
    assert runs_warning.severity == "warning"


def test_check_finds_a_member_not_granted_where_its_work_arrives(teams: Project) -> None:
    # Found before any run: a team run would stop at once, before its first model call.
    text = (teams.agents_dir / "reviewer.yaml").read_text(encoding="utf-8")
    (teams.agents_dir / "reviewer.yaml").write_text(
        text.replace("      billing-service: write\n", ""), encoding="utf-8"
    )
    report = compare.check(teams, "teams")
    said = [(f.where, f.what) for f in report.findings if f.severity == "error"]
    assert not report.ok
    # Both teams have ben as the reviewer (one by the scenario's own choice); each is told.
    assert [w for w, what in said if "reviewer cannot reach the work in pair-team" in what] == [
        "comparisons/teams.yaml: teams.same",
        "comparisons/teams.yaml: teams.mixed",
    ], said
    assert not any(what.startswith("builder") for _, what in said)


def _team_runner(world: Project, calls: list[dict[str, Agent]]) -> Any:
    """Stands in for a team run: each member's address and one model call from each."""

    def run_team(
        _project: Project,
        scen: Any,
        *,
        agents: dict[str, Agent],
        on_start: Any,
        allow_training_provider: bool = False,
    ) -> Any:
        run_id = f"r_{len(calls) + 1:010d}"
        calls.append(agents)
        on_start(run_id)
        folder = world.state_dir / "runs" / run_id
        folder.mkdir(parents=True, exist_ok=True)
        team = [{"member": m, "clients": [f"10.40.0.{i + 10}"]} for i, m in enumerate(agents)]
        lines = [json.dumps({"seq": 1, "type": "run.start", "data": {"team": team}})]
        for i, (member, agent) in enumerate(agents.items()):
            lines.append(
                json.dumps(
                    {
                        "seq": i + 2,
                        "type": "model.exchange",
                        "data": {
                            "client": f"10.40.0.{i + 10}",
                            "provider": "anthropic",
                            "model": agent.env["ASSIST_MODEL"],
                            "input_tokens": 100_000 * (i + 1),
                            "output_tokens": 10_000,
                        },
                    }
                )
            )
            assert member  # every member's call is its own
        # A call from no member's address is no member's.
        lines.append(json.dumps({"seq": 9, "type": "model.exchange", "data": {"client": "x"}}))
        (folder / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return _Outcome(run_id)

    return run_team


def test_a_team_s_runs_are_costed_member_by_member(teams: Project) -> None:
    mine = world_plan(teams).world
    calls: list[dict[str, Agent]] = []
    done = compare.run(teams, "teams", owner=lambda _p: mine, run_team=_team_runner(teams, calls))
    assert (done.reason, done.ran, len(calls)) == ("finished", 6, 6)
    one = next(d for d in done.progress.runs.values() if d.team == "mixed")
    assert {k: (m.agent, m.model) for k, m in one.members.items()} == {
        "ada": ("builder", "opus"),
        "ben": ("reviewer", "kimi"),
    }
    ada = (100_000 * 5 + 10_000 * 25) / 1e6
    ben = (200_000 * 1 + 10_000 * 3) / 1e6
    assert one.members["ada"].usd == pytest.approx(ada)
    assert one.members["ben"].usd == pytest.approx(ben)
    assert one.usd == pytest.approx(ada + ben)
    assert one.usage.calls == 2  # the call from no member's address is not counted
    planned, rows, _ = compare.status(teams, "teams")
    row = next(r for r in rows if r.team == "mixed")
    assert (planned, row.done, row.planned) == (6, 3, 3)
    assert row.members["ben"] == pytest.approx(3 * ben)
    # The commands show the team and each member's part.
    out = CliRunner().invoke(app, ["--project", str(teams.root), "compare", "status", "teams"])
    assert out.exit_code == 0, out.output
    assert "mixed" in out.output and "read a team across its runs" in out.output
    # A team given another model is another team, not more runs of the same one.
    changed = TEAMS.replace("ben: {agent: reviewer, model: kimi}", "ben: {model: opus}")
    (teams.root / "comparisons" / "teams.yaml").write_text(changed, encoding="utf-8")
    with pytest.raises(MirrorError, match="The team mixed has changed"):
        compare.run(teams, "teams", owner=lambda _p: mine, run_team=_team_runner(teams, []))
