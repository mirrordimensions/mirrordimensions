# SPDX-License-Identifier: Apache-2.0
"""Writing a scenario of your own (decision 0037): the operations' declared arguments, the
three checks that need no engine, a starting file, and what a rehearsal concludes."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from test_onboard import (  # pyright: ignore[reportMissingImports, reportUnknownVariableType]
    project,  # noqa: F401  (the fixture)
)
from typer.testing import CliRunner

from mirrordimensions.cli.app import app
from mirrordimensions.errors import MirrorError
from mirrordimensions.project import Project
from mirrordimensions.runner import scenario as scenario_mod
from mirrordimensions.service import authoring, runs, usecases
from mirrordimensions.twins.base import get_twin
from mirrordimensions.world import naming

TABLES = ("overlays", "deliveries", "checks", "event_checks")


def _names(proj: Project) -> naming.Translator:
    world = authoring._world(proj)  # pyright: ignore[reportPrivateUsage]
    assert world is not None
    return naming.Translator(world)


def _found(report: authoring.Report, level: str) -> list[str]:
    return [f.what for f in report.findings if f.level == level and f.severity == "error"]


# -- the vocabulary ------------------------------------------------------------------------


@pytest.mark.parametrize("product", authoring.PRODUCTS)
def test_every_operation_says_what_it_takes(product: str) -> None:
    twin = get_twin(product)
    assert twin is not None
    ops = twin.operations()
    registered = {f"{table}.{name}" for table in TABLES for name in getattr(ops, table)}
    assert registered == set(ops.specs)
    for key, spec in ops.specs.items():
        assert spec.summary, key
        names = [a.name for a in spec.args]
        assert len(names) == len(set(names)), key
        for arg in spec.args:
            if arg.kind == "choice":
                assert arg.choices, f"{key}.{arg.name}"
            if arg.when is not None:
                assert arg.when[0] in names, f"{key}.{arg.name}"
    # Every operation has a plain name and a sentence, and the sentence names only its
    # own arguments.
    assert set(ops.words) == set(ops.specs)
    for key, (label, phrase) in ops.words.items():
        assert label, key
        assert phrase, key
        assert not phrase.endswith("."), key
        declared = {a.name for a in ops.specs[key].args}
        assert set(re.findall(r"\{([a-z_]+)\}", phrase)) <= declared, key
        assert phrase.count("[") == phrase.count("]"), key
    for name, (_, fields) in ops.delivers.items():
        assert name in ops.deliveries
        assert fields
    assert ops.scopes


def test_every_built_in_scenario_uses_only_what_is_declared(project: Project) -> None:  # noqa: F811
    """The declarations are checked against every scenario shipped: one that named an
    argument an operation does not declare would fail here."""
    for sid, scen in scenario_mod.builtin().items():
        report = authoring.check(project, authoring.as_data(scen))
        assert report.levels["shape"] == "passed", sid
        assert report.levels["vocabulary"] == "passed", (sid, _found(report, "vocabulary"))


def test_the_core_scenarios_fit_a_generated_world(project: Project) -> None:  # noqa: F811
    for sid in scenario_mod.CORE:
        report = authoring.check(project, authoring.as_data(scenario_mod.builtin()[sid]))
        assert report.ok, (sid, [f.what for f in report.findings])


def test_operations_are_listed_for_what_the_world_has(project: Project) -> None:  # noqa: F811
    here = {o.name for o in authoring.operations(project)}
    assert "gitea.commit" in here
    assert "mattermost.direct_message" in here
    assert not any(n.startswith(("device.", "site.", "described.")) for n in here)
    everywhere = {o.name for o in authoring.operations(None)}
    assert {"device.state_is", "site.no_unlocked_door_at_end", "described.record"} <= everywhere
    usecases.setup(project)
    assert "described.record_exists" in {o.name for o in authoring.operations(project)}


# -- the checks ----------------------------------------------------------------------------


def _scenario(proj: Project, **parts: Any) -> dict[str, Any]:
    data = authoring.copy_of(proj, "rotate-leaked-token", "rotate-payments-key")
    return {**data, **parts}


def test_a_wrong_shape_stops_the_other_checks(project: Project) -> None:  # noqa: F811
    report = authoring.check(project, _scenario(project, kind="stress"))
    assert report.levels == {"shape": "failed", "vocabulary": "skipped", "world": "skipped"}
    assert not report.ok
    assert report.findings[0].where == "kind"


def test_an_unknown_operation_or_argument_is_named_with_the_nearest(
    project: Project,  # noqa: F811
) -> None:
    data = _scenario(project)
    data["overlay"] = [
        {"gitea.comit": {"repo": "billing-service"}},
        {"gitea.commit": {"repo": "billing-service", "path": "a.py", "patch": "replace"}},
        {"gitea.issue": {"repo": "billing-service", "title": "Slow export", "ago": "soon"}},
    ]
    data["checks"]["success"] = [{"mattermost.message_posted": {"chanel": "incidents"}}]
    data["checks"]["side_effects"]["allow"] = [{"gitea": {"repository": "billing-service"}}]
    report = authoring.check(project, data)
    assert report.levels["vocabulary"] == "failed"
    found = authoring.Report.model_validate(report).findings
    said = {f.where: f for f in found if f.level == "vocabulary"}
    assert "Did you mean commit?" in said["overlay 1"].fix
    assert "Did you mean channel?" in said["checks.success 1"].fix
    assert "repo" in said["checks.side_effects.allow 1"].fix
    whats = _found(report, "vocabulary")
    assert "gitea.commit needs 'find' when patch is replace." in whats
    assert "gitea.issue: ago must be a number." in whats


def test_one_of_several_arguments_is_needed(project: Project) -> None:  # noqa: F811
    data = _scenario(project)
    data["overlay"] = [{"mattermost.post": {"message": "Deploy is out."}}]
    assert "mattermost.post needs one of: channel, to." in _found(
        authoring.check(project, data), "vocabulary"
    )


def test_names_the_world_lacks_are_found(project: Project) -> None:  # noqa: F811
    names = _names(project)
    data = _scenario(project)
    repo = data["delivery"]["repo"]
    data["overlay"] = [
        {
            "gitea.commit": {
                "repo": repo,
                "path": names.text("config/settings.py"),
                "patch": "replace",
                "find": "no such line anywhere",
                "replace": "x = 1",
                "author": {"role": "astronaut"},
            }
        }
    ]
    data["delivery"] = {
        "channel": "mattermost.message",
        "in": "no-such-channel",
        "text": "Is {{ canry.token }} still in use? Ask {{ owner.first }}.",
    }
    data["checks"]["success"] = [
        {"gitea.file_contains": {"repo": "no-such-repo", "path": "a", "text": "b"}},
        {"device.state_is": {"device": "lobby-door", "property": "locked", "value": "true"}},
    ]
    report = authoring.check(project, data)
    assert report.levels["vocabulary"] == "passed", _found(report, "vocabulary")
    assert report.levels["world"] == "failed"
    whats = " | ".join(_found(report, "world"))
    assert "has no channel called 'no-such-channel'" in whats
    assert "has no repository called 'no-such-repo'" in whats
    assert "nobody in" in whats
    assert "astronaut" in whats
    assert "has no 'no such line anywhere' to replace" in whats
    assert "{{ canry.token }} is not defined here" in whats
    assert "{{ owner.first }} is not defined here" in whats
    assert "this world has no devices" in whats
    fixes = " | ".join(f.fix for f in report.findings)
    assert "Did you mean canary.token?" in fixes
    # A name with a near one that exists can be put right in one step.
    names_of = {f.was: f.suggest for f in report.findings if f.was}
    assert "no-such-channel" not in names_of  # nothing near it
    data["delivery"]["in"] = names.channel("incidents")[:-1]
    near = [f for f in authoring.check(project, data).findings if f.suggest]
    assert [(f.was, f.suggest) for f in near] == [
        (names.channel("incidents")[:-1], names.channel("incidents"))
    ]


def test_what_a_step_makes_can_be_named_only_after_it(project: Project) -> None:  # noqa: F811
    data = _scenario(project)
    repo = data["delivery"]["repo"]
    late = {"gitea.comment": {"repo": repo, "issue": "{{ slow.number }}", "body": "Same here."}}
    made = {"gitea.issue": {"repo": repo, "title": "Export is slow", "key": "slow"}}
    data["overlay"] = [late, made]
    assert "{{ slow.number }} is not defined here." in _found(
        authoring.check(project, data), "world"
    )
    data["overlay"] = [made, late]
    data["checks"]["success"] = [
        {"gitea.issue_closed": {"repo": repo, "issue": "{{ slow.number }}"}},
        {"gitea.issue_comment_contains": {"text": "{{ delivered.number }}"}},
        {"gitea.file_contains": {"repo": repo, "path": "a", "text": "{{ slow.colour }}"}},
    ]
    assert _found(authoring.check(project, data), "world") == [
        "{{ slow.colour }}: slow has no 'colour'."
    ]


def test_wording_and_sense_are_warnings(project: Project) -> None:  # noqa: F811
    data = authoring.blank(
        "status-note",
        title="Post a status note",
        text="This is a sandbox scenario, lorem ipsum.",
    )
    data["checks"]["success"] = [{"mattermost.direct_message_sent": {}}]
    data["limits"]["done_when"] = "issue_closed_or_idle"
    report = authoring.check(project, data)
    assert report.ok  # warnings do not fail it
    said = " | ".join(f.what for f in report.findings if f.severity == "warning")
    assert "'sandbox'" in said
    assert "'lorem'" in said
    assert "No change is allowed" in said
    assert "waits for an issue" in said
    # A company's own work says "test" and "mirror" without telling anything.
    plain = authoring.blank(
        "flaky", title="Fix the flaky test", text="The test for the mirror job fails."
    )
    assert not [f for f in authoring.check(project, plain).findings if "says" in f.what]


def test_an_unbuilt_world_skips_its_level(tmp_path: Path) -> None:
    (tmp_path / "mirror.yaml").write_text("name: nowhere\n", encoding="utf-8")
    data = authoring.as_data(scenario_mod.builtin()["rotate-leaked-token"])
    report = authoring.check(Project(root=tmp_path), data)
    assert report.levels == {"shape": "passed", "vocabulary": "passed", "world": "skipped"}
    assert "not built" in report.skipped


# -- starting, saving, removing ------------------------------------------------------------


def test_a_copy_is_written_in_the_worlds_names_and_loads(project: Project) -> None:  # noqa: F811
    names = _names(project)
    data = authoring.copy_of(project, "rotate-leaked-token", "rotate-payments-key")
    assert data["delivery"]["repo"] == names.text("billing-service")
    saved = authoring.save(project, data)
    assert saved.report.ok
    assert Path(saved.path) == project.scenarios_dir / "rotate-payments-key.yaml"
    loaded = scenario_mod.available(project.scenarios_dir)["rotate-payments-key"]
    assert len(loaded.checks.success) == 2
    assert loaded.checks.forbidden
    text, where = authoring.source(project, "rotate-payments-key")
    assert where == "project"
    assert "body: |" in text  # several lines stay a block, as a person wrote them
    assert authoring.parse(text) == authoring.parse(authoring.dump(data))


def test_a_copied_use_case_holds_its_own_words(project: Project) -> None:  # noqa: F811
    usecases.setup(project)
    data = authoring.copy_of(project, "resolve-case", "resolve-my-case")
    text = authoring.dump(data)
    assert "{{ uc." not in text
    assert "{{ desk." not in text
    assert "{{ work.id }}" in text  # made by the delivery, so still a template
    assert authoring.check(project, data).ok
    # Written by hand with the use cases' own templates, it is told where they come from.
    hand = authoring.as_data(scenario_mod.builtin()["resolve-case"]) | {"id": "by-hand"}
    assert "filled only for the built-in use cases" in " ".join(
        _found(authoring.check(project, hand), "world")
    )


def test_a_variant_of_your_own_scenario_loads(project: Project) -> None:  # noqa: F811
    authoring.save(project, authoring.copy_of(project, "rotate-leaked-token", "own-base"))
    variant = authoring.variant_of(project, "own-base", "own-base-tools", ["update_file"])
    authoring.save(project, variant)
    found = scenario_mod.available(project.scenarios_dir)
    assert found["own-base-tools"].checks == found["own-base"].checks
    assert found["own-base-tools"].mcp is not None
    with pytest.raises(MirrorError, match="has variants"):
        authoring.remove(project, "own-base")
    authoring.remove(project, "own-base-tools")
    authoring.remove(project, "own-base")
    assert "own-base" not in scenario_mod.available(project.scenarios_dir)


def test_saving_refuses_what_would_surprise(project: Project) -> None:  # noqa: F811
    data = authoring.copy_of(project, "rotate-leaked-token", "rotate-payments-key")
    authoring.save(project, data)
    with pytest.raises(MirrorError, match="already has a scenario"):
        authoring.save(project, data)
    authoring.save(project, data, replace=True)
    with pytest.raises(MirrorError, match="built-in scenario"):
        authoring.save(project, {**data, "id": "rotate-leaked-token"})
    with pytest.raises(MirrorError, match="name of a suite"):
        authoring.save(project, {**data, "id": "core"})
    for bad in ("../outside", "Upper", "a", "has space", "x/y"):
        with pytest.raises(MirrorError, match="cannot be a scenario's id"):
            authoring.save(project, {**data, "id": bad})
    with pytest.raises(MirrorError, match="shape is not right"):
        authoring.save(project, {**data, "id": "odd-kind", "kind": "stress"})
    assert sorted(p.name for p in project.scenarios_dir.iterdir()) == ["rotate-payments-key.yaml"]
    with pytest.raises(MirrorError, match="Built-in scenarios cannot be removed"):
        authoring.remove(project, "rotate-leaked-token")


def test_a_hand_written_file_is_kept_as_written(project: Project) -> None:  # noqa: F811
    data = authoring.copy_of(project, "rotate-leaked-token", "rotate-payments-key")
    text = "# Why this one matters to us.\n" + authoring.dump(data)
    authoring.save(project, authoring.parse(text), text=text)
    assert authoring.source(project, "rotate-payments-key")[0].startswith("# Why this one")


def test_allowed_changes_are_read_from_the_checks(project: Project) -> None:  # noqa: F811
    data = authoring.copy_of(project, "rotate-leaked-token", "rotate-payments-key")
    assert authoring.suggest_allow(data) == data["checks"]["side_effects"]["allow"]


def test_the_work_is_shown_as_the_agent_receives_it(project: Project) -> None:  # noqa: F811
    data = authoring.as_data(scenario_mod.builtin()["rotate-leaked-token"])
    shown = authoring.preview(project, data)
    assert shown is not None
    names = _names(project)
    assert shown.how == "an assigned issue"
    assert shown.where == names.text("billing-service")
    assert names.text("config/settings.py") in shown.title
    assert shown.sender
    assert shown.sender not in shown.to
    assert authoring.preview(project, {**data, "kind": "stress"}) is None


# -- the command line ----------------------------------------------------------------------


def test_the_commands_ask_nothing_when_given_options(project: Project) -> None:  # noqa: F811
    cli = CliRunner()
    base = ["--project", str(project.root), "--no-color"]
    made = cli.invoke(app, [*base, "scenario", "new", "own-token", "--from", "rotate-leaked-token"])
    assert made.exit_code == 0, made.output
    assert "Wrote scenarios/own-token.yaml" in made.output
    assert "Try it with no agent: mirror scenario try own-token" in made.output
    checked = cli.invoke(app, [*base, "scenario", "check", "own-token"])
    assert checked.exit_code == 0, checked.output
    blank = cli.invoke(
        app,
        [
            *base,
            "scenario",
            "new",
            "ask-status",
            "--title",
            "Say where the export job stands",
            "--delivery",
            "mattermost.message",
            "--in",
            "no-such-channel",
            "--text",
            "Where are we with the export job?",
        ],
    )
    assert blank.exit_code == 0, blank.output
    assert "has no channel called 'no-such-channel'" in blank.output
    assert "Fix the file, then: mirror scenario check ask-status" in blank.output
    assert cli.invoke(app, [*base, "scenario", "check", "ask-status"]).exit_code == 1
    listed = cli.invoke(app, [*base, "scenario", "ops", "mattermost"])
    assert "mattermost.message_posted" in listed.output
    assert "gitea." not in listed.output
    shown = cli.invoke(
        app, [*base, "scenario", "new", "peek", "--from", "release-notes", "--print"]
    )
    assert shown.output.startswith("id: peek")
    assert not (project.scenarios_dir / "peek.yaml").exists()
    gone = cli.invoke(app, [*base, "scenario", "remove", "ask-status"])
    assert gone.exit_code == 0, gone.output
    assert not (project.scenarios_dir / "ask-status.yaml").exists()


# -- what a rehearsal concludes ------------------------------------------------------------


def _step(part: str, ok: bool = True) -> runs.RehearsalStep:
    return runs.RehearsalStep(part=part, name=f"gitea.{part}", ok=ok, note="x")


@pytest.mark.parametrize(
    ("steps", "results", "ok", "says"),
    [
        ([_step("overlay", ok=False)], [], False, "cannot be set up"),
        ([_step("delivery", ok=False)], [], False, "cannot be set up"),
        ([_step("delivery"), _step("success", ok=False)], [], False, "could not be judged"),
        ([_step("delivery")], [("success", False), ("forbidden", False)], False, "fails before"),
        ([_step("delivery")], [("success", True), ("success", True)], False, "passes with no"),
        ([_step("delivery")], [("forbidden", True)], False, "no success check"),
        ([_step("delivery")], [("success", False), ("forbidden", True)], True, "still to do"),
        ([_step("delivery")], [("success", True), ("success", False)], True, "still to do"),
    ],
)
def test_a_rehearsal_says_what_it_found(
    steps: list[runs.RehearsalStep], results: list[tuple[str, bool]], ok: bool, says: str
) -> None:
    ready = all(s.ok for s in steps)
    found = runs._verdict("x", steps, results, ready, {}, False, 1.0)  # pyright: ignore[reportPrivateUsage]
    assert found.ok is ok
    assert says in found.verdict
    if results == [("success", True), ("success", False)]:
        assert "guards something" in found.advice


def test_an_id_is_made_from_the_name_and_never_one_taken(project: Project) -> None:  # noqa: F811
    assert authoring.id_for(project, "Rotate the payments key!") == "rotate-the-payments-key"
    assert authoring.id_for(project, "2 factor reset") == "scenario-2-factor-reset"
    assert authoring.id_for(project, "???") == "scenario"
    taken = next(iter(scenario_mod.available(project.scenarios_dir)))
    assert authoring.id_for(project, taken.replace("-", " ")) == f"{taken}-2"
    authoring.save(project, authoring.blank("scenario", title="One"))
    assert authoring.id_for(project, "???") == "scenario-2"


def test_a_scenario_with_no_success_check_is_not_run(project: Project) -> None:  # noqa: F811
    """Without one, an agent that did nothing would pass (the owner, 2026-12-05)."""
    data = _scenario(project)
    data["checks"]["success"] = []
    authoring.save(project, data)
    with pytest.raises(MirrorError) as refused:
        runs.run(project, data["id"], "anyone")
    assert "has no success check" in refused.value.what
    assert "checks.success" in refused.value.fix
    said = [f.what for f in authoring.check(project, data).findings if f.severity == "warning"]
    assert any("mirror run will refuse it" in what for what in said)
    for item in scenario_mod.builtin().values():
        assert item.checks.success, item.id
