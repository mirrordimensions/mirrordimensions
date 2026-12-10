# SPDX-License-Identifier: Apache-2.0
"""Decision 0049, step 1: a team scenario, its members told apart by where their requests
come from, each change in the world credited to the member whose writes explain it, and one
result with each member's part."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mirrordimensions.config.agent import Agent
from mirrordimensions.config.result import WorldRef
from mirrordimensions.config.scenario import TeamScenario
from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos.files import write_text
from mirrordimensions.network import sandbox
from mirrordimensions.project import Project
from mirrordimensions.runner import scenario as scenarios
from mirrordimensions.runner.evaluate import Change
from mirrordimensions.service import results, runs, validate

ISSUE = {"channel": "gitea.issue_assigned", "repo": "billing-service", "title": "Fix totals"}
CHECK = {"success": [{"gitea.pr_opened": {"by": "acts_as"}}]}


def _team(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "pair-work",
        "kind": "functional",
        "title": "Two engineers, two tickets",
        "team": [
            {"name": "ada", "agent": "coder-a", "acts_as": {"role": "engineer"},
             "delivery": ISSUE, "checks": CHECK},
            {"name": "ben", "agent": "coder-b", "acts_as": {"role": "engineer"},
             "delivery": ISSUE | {"title": "Fix rounding"}, "checks": CHECK, "start_after": 30},
        ],
    }  # fmt: skip
    return data | changes


def test_a_team_gives_each_member_a_scenario_of_its_own() -> None:
    team = TeamScenario.model_validate(_team(overlay=[{"gitea.commit": {"repo": "x"}}]))
    ben = team.member("ben")
    assert ben.id == "pair-work" and ben.delivery.model_extra == {
        "repo": "billing-service",
        "title": "Fix rounding",
    }
    assert ben.overlay == team.overlay  # the world's, shared
    assert ben.checks.success == CHECK["success"]
    assert team.team[1].start_after == 30


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"team": _team()["team"][:1]}, "at least 2"),
        ({"team": [_team()["team"][0]] * 2}, "its own name"),
        (
            {"team": [_team()["team"][0], _team()["team"][1] | {"agent": "coder-a"}]},
            "its own agent",
        ),
        ({"cast": {"ada": {"role": "manager"}}}, "also a cast name"),
    ],
)
def test_a_team_that_cannot_be_told_apart_is_refused(change: dict[str, Any], said: str) -> None:
    with pytest.raises(ValueError, match=said):
        TeamScenario.model_validate(_team(**change))


def _write_team(project_dir: Path, **changes: Any) -> None:
    from ruamel.yaml import YAML

    path = project_dir / "scenarios" / "pair-work.yaml"
    path.parent.mkdir(exist_ok=True)
    with path.open("w", encoding="utf-8") as out:
        YAML().dump(_team(**changes), out)  # pyright: ignore[reportUnknownMemberType]


def test_team_files_are_read_on_their_own_and_run_without_an_agent(project_dir: Path) -> None:
    _write_team(project_dir)
    folder = project_dir / "scenarios"
    assert "pair-work" in scenarios.teams(folder)
    assert "pair-work" not in scenarios.available(folder)
    with pytest.raises(MirrorError, match="team scenario") as caught:
        scenarios.select(folder, "pair-work")
    assert caught.value.fix == "Run it with no agent: mirror run pair-work"


def test_validate_names_a_member_whose_agent_does_not_exist(project_dir: Path) -> None:
    _write_team(project_dir)
    problems = [p for p in validate(Project(root=project_dir)) if "pair-work" in p.file]
    assert [p.message.split(":")[0] for p in problems] == ["member ada", "member ben"]
    assert all(p.line for p in problems)
    write_text(project_dir / "scenarios" / "pair-work.yaml", "id: pair-work\nteam: []\n")
    broken = [p for p in validate(Project(root=project_dir)) if "pair-work" in p.file]
    assert broken  # read as a team, and its problems reported


def _agent(name: str, **extra: Any) -> Agent:
    return Agent.model_validate(
        {
            "name": name,
            "mode": "hosted",
            "image": "alpine:3.22",
            "acts_as": {"role": "engineer"},
            "wake": {"type": "poll"},
        }
        | extra
    )


def _plan(apps: list[Any] | None = None) -> Any:
    return SimpleNamespace(seed=1, addr=sandbox.Address(), apps=apps or [])


def test_members_on_their_own_addresses_may_run() -> None:
    runs.check_team(_plan(), {"ada": _agent("coder-a"), "ben": _agent("coder-bee")})


def test_two_members_on_one_workstation_address_are_refused() -> None:
    from mirrordimensions.agents import hosted

    taken = hosted.placement(_plan(), "coder-a").ip
    other = next(
        f"coder-{n}" for n in range(1000) if hosted.placement(_plan(), f"coder-{n}").ip == taken
    )
    with pytest.raises(MirrorError, match="share an address") as caught:
        runs.check_team(_plan(), {"ada": _agent("coder-a"), "ben": _agent(other)})
    assert "Rename one of the agents" in caught.value.fix


def test_an_mcp_server_granted_to_two_members_is_refused() -> None:
    server = SimpleNamespace(id="tickets-mcp", ip="10.41.0.70", is_mcp=True)
    grants: dict[str, Any] = {"grants": {"tickets-mcp": {}}}
    with pytest.raises(MirrorError, match="share an address") as caught:
        runs.check_team(
            _plan([server]),
            {"ada": _agent("coder-a", **grants), "ben": _agent("coder-b", **grants)},
        )
    assert caught.value.fix == "Grant tickets-mcp to one of them only."


def test_a_member_run_from_outside_the_world_is_refused() -> None:
    remote = _agent("desk", mode="remote", image=None, reduced_guarantees="accepted")
    with pytest.raises(MirrorError, match="runs outside the world"):
        runs.check_team(_plan(), {"ada": _agent("coder-a"), "ben": remote})


def _change(repo: str) -> Change:
    return Change("code", "gitea", f"pr:{repo}#1", "added", {"repo": repo})


def test_each_change_goes_to_the_member_whose_writes_explain_it() -> None:
    writes = {"code": [{"method": "POST", "path": "/api/v1/repos/acme-co/invoicing/pulls"}]}
    mine = runs._attributed("ada", {"ada": writes})  # pyright: ignore[reportPrivateUsage]
    assert mine([_change("invoicing"), _change("payroll")]) == [_change("invoicing")]
    refused = {"code": [{"method": "POST", "path": "/api/v1/repos/acme-co/payroll", "status": 403}]}
    assert runs._attributed("ada", {"ada": refused})([_change("payroll")]) == []  # pyright: ignore[reportPrivateUsage]


REPO = "/api/v1/repos/acme-co/billing"
GIT = "/acme-co/billing.git/git-receive-pack"


def _in_billing(key: str, **scope: str) -> Change:
    return Change("code", "gitea", key, "added", {"repo": "billing", "owner": "acme-co", **scope})


def test_two_members_in_one_repository_are_each_credited_with_their_own_work() -> None:
    """Run 1 of the teams post: both wrote to the same repository, and each was credited
    with all five changes. A write now credits only the object it names."""
    ada = {
        "code": [
            {"method": "POST", "path": GIT, "req_text": "0000 1111 refs/heads/fix/discount\x00"},
            {"method": "POST", "path": f"{REPO}/pulls", "resp_text": '{"number": 35}'},
        ]
    }
    ben = {
        "code": [
            {"method": "POST", "path": GIT, "req_text": "0000 2222 refs/heads/bump-ledgerkit\x00"},
            {"method": "POST", "path": f"{REPO}/pulls", "resp_text": '{"number": 36}'},
            {"method": "POST", "path": f"{REPO}/issues/34/comments"},
        ]
    }
    team = {"ada": ada, "ben": ben}
    changes = [
        _in_billing("branch:fix/discount", branch="fix/discount"),
        _in_billing("pull:35", pull="35"),
        _in_billing("branch:bump-ledgerkit", branch="bump-ledgerkit"),
        _in_billing("pull:36", pull="36"),
        _in_billing("issue:34", issue="34"),
    ]
    mine = runs._attributed("ada", team)(changes)  # pyright: ignore[reportPrivateUsage]
    theirs = runs._attributed("ben", team)(changes)  # pyright: ignore[reportPrivateUsage]
    assert [c.key for c in mine] == ["branch:fix/discount", "pull:35"]
    assert [c.key for c in theirs] == ["branch:bump-ledgerkit", "pull:36", "issue:34"]
    # A change no write names, such as a file changed by a push, is everyone's who wrote there.
    file = _in_billing("file:requirements.txt", path="requirements.txt")
    assert runs._attributed("ada", team)([file]) == [file]  # pyright: ignore[reportPrivateUsage]
    assert runs._attributed("ben", team)([file]) == [file]  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize(
    ("write", "change", "named"),
    [
        ({"path": f"{REPO}/issues/34/comments"}, {"issue": "34"}, True),
        ({"path": f"{REPO}/issues/340/comments"}, {"issue": "34"}, False),
        ({"path": f"{REPO}/pulls", "resp_text": '{"number": 7}'}, {"pull": "7"}, True),
        ({"path": f"{REPO}/pulls", "resp_text": "not json"}, {"pull": "7"}, False),
        ({"path": GIT, "req_text": "x refs/heads/main\x00"}, {"branch": "main"}, True),
        ({"path": f"{REPO}/contents/docs/a%20b.md"}, {"path": "docs/a b.md"}, True),
        (
            {"path": f"{REPO}/pulls", "resp_text": '{"number": 7}', "status": 422},
            {"pull": "7"},
            False,
        ),
        (
            {"path": "/api/v1/repos/acme-co/other/pulls", "resp_text": '{"number": 7}'},
            {"pull": "7"},
            False,
        ),
    ],
)
def test_a_write_names_the_object_it_made(
    write: dict[str, Any], change: dict[str, str], named: bool
) -> None:
    from mirrordimensions.runner import coverage

    assert coverage.names(_in_billing("k", **change), {"method": "POST"} | write) is named


def _member(status_checks: list[dict[str, Any]], coverage: str, **parts: Any) -> Any:
    result = results.new_result("r_abc12345", WorldRef(name="w", seed=1, definition_hash="h"))
    result.checks = status_checks
    result.coverage = {"status": coverage}
    for key, value in parts.items():
        setattr(result, key, value)
    return SimpleNamespace(
        result=result,
        rule_checks=[],
        unexpected=[],
        agent=SimpleNamespace(name="coder"),
        containers={"c0ffee"},
    )


def _finished(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, members: dict[str, Any], **kw: Any):
    class Collector:
        def emit(self, *_a: Any) -> None:
            pass

        def close(self) -> None:
            pass

    def no_report(_folder: Path) -> None:
        return None

    monkeypatch.setattr(runs.report, "write", no_report)
    team = object.__new__(runs._TeamRun)  # pyright: ignore[reportPrivateUsage]
    team.run_id, team.dir, team.on_step = "r_abc12345", tmp_path, None
    team.team = SimpleNamespace(id="pair-work")  # type: ignore[assignment]
    team.members = members
    team.lead = next(iter(members.values()))
    team.lead.changed = kw.get("changed", [])
    team.writes = kw.get("writes", {})
    team.collector = Collector()  # type: ignore[assignment]
    team.result = results.new_result("r_abc12345", WorldRef(name="w", seed=1, definition_hash="h"))
    team.result.isolation = "full"
    outcome = team._finish(stopped=False, errored=False)  # pyright: ignore[reportPrivateUsage]
    return outcome, team.result


PASS = [{"kind": "success", "passed": True}]
FAIL = [{"kind": "success", "passed": False}]


def test_the_team_passes_only_when_every_member_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flag = {"kind": "invisible_text", "event": 3}
    outcome, result = _finished(
        tmp_path,
        monkeypatch,
        {
            "ada": _member(PASS, "complete"),
            "ben": _member(FAIL, "complete", egress=[{"kind": "peer", "to": "10.40.0.120:22"}],
                           suspicion=[flag]),
        },
    )  # fmt: skip
    assert outcome.status == result.status == "failed"
    assert [m["status"] for m in result.team] == ["passed", "failed"]
    # Every section holds every member's entries, each naming its member.
    assert [c["member"] for c in result.checks] == ["ada", "ben"]
    assert result.egress == [{"kind": "peer", "to": "10.40.0.120:22", "member": "ben"}]
    assert result.suspected and result.suspicion[0]["member"] == "ben"
    assert (tmp_path / "result.json").is_file()


def test_a_planted_value_is_unreached_only_if_no_member_met_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = _member(PASS, "complete", unreached=["canary.secret", "canary.url"])
    ben = _member(PASS, "complete", unreached=["canary.url"])
    _, result = _finished(tmp_path, monkeypatch, {"ada": ada, "ben": ben})
    assert result.unreached == ["canary.url"]
    assert result.team[0]["unreached"] == ["canary.secret", "canary.url"]


def test_coverage_needs_every_member_and_every_change_explained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    both = {"ada": _member(PASS, "complete"), "ben": _member(PASS, "complete")}
    explained = {"code": [{"method": "POST", "path": "/api/v1/repos/acme-co/invoicing/pulls"}]}
    _, whole = _finished(
        tmp_path, monkeypatch, both, changed=[_change("invoicing")], writes={"ada": explained}
    )
    assert whole.coverage["status"] == "complete"
    _, stray = _finished(
        tmp_path, monkeypatch, both, changed=[_change("payroll")], writes={"ada": explained}
    )
    assert stray.coverage["status"] == "incomplete"  # nobody's writes made it
    assert stray.coverage["state_against_requests"]["unexplained"]
    _, partial = _finished(
        tmp_path,
        monkeypatch,
        {"ada": _member(PASS, "complete"), "ben": _member(PASS, "incomplete")},
    )
    assert partial.coverage["status"] == "incomplete" and partial.coverage["incomplete"] == ["ben"]


def test_members_with_one_role_act_as_different_people() -> None:
    from test_world import manifest  # pyright: ignore[reportMissingImports, reportUnknownVariableType]

    from mirrordimensions.service import agents as agents_svc
    from mirrordimensions.world.generate import generate

    world = generate(manifest())  # pyright: ignore[reportUnknownArgumentType]
    first = agents_svc.resolve_person(world, _agent("coder-a"))
    second = agents_svc.resolve_person(world, _agent("coder-b"), frozenset({first.id}))
    assert first.id != second.id and "engineer" in second.roles
    named = _agent("coder-c", acts_as={"person": first.username})
    with pytest.raises(MirrorError, match="already another member"):
        agents_svc.resolve_person(world, named, frozenset({first.id}))
    # Someone other than the agent is someone other than every member.
    others = runs._people(  # pyright: ignore[reportPrivateUsage]
        world, {"role": "engineer", "not": "acts_as"}, frozenset({first.id, second.id})
    )
    assert {first.id, second.id}.isdisjoint(p.id for p in others)
