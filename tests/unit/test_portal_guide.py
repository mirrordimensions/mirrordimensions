# SPDX-License-Identifier: Apache-2.0
"""The portal's command guide says only what the program does: every command a job names
exists, with the options it is shown with."""

from __future__ import annotations

import re

from mirrordimensions.portal import guide

GLOBAL = {"--project", "--json", "--no-color", "--quiet", "--verbose"}


def _split(command: str, known: set[str]) -> tuple[str, list[str]]:
    """A shown command as the name of the command it runs and the options it uses."""
    words = command.split()
    assert words[0] == "mirror", command
    name = ""
    for count in (2, 1):
        candidate = " ".join(words[1 : 1 + count])
        if candidate in known:
            name = candidate
            break
    assert name, f"{command!r} names no command the program has"
    return name, [w for w in words if w.startswith("--")]


def test_every_command_the_program_has_is_listed_with_its_help() -> None:
    made = guide.guide()
    names = {c.name for c in made.commands}
    # A few from each part of the tree, and nothing hidden or empty.
    assert {"up", "run", "engine setup", "engine company-network", "world import"} <= names
    assert {"model add", "agent new", "set rule", "unset rule", "world expose"} <= names
    assert len(names) == len(made.commands) >= 70
    for command in made.commands:
        assert command.summary and command.usage.startswith(f"mirror {command.name}"), command.name
        assert command.where_words == guide.WHERE_WORDS[command.where]
    setup = next(c for c in made.commands if c.name == "engine company-network")
    assert {"--detect", "--host", "--proxy", "--off"} <= {
        o.flags.split(",")[0] for o in setup.options
    }
    assert all(o.help for o in setup.options)
    run = next(c for c in made.commands if c.name == "run")
    assert run.usage == "mirror run <scenario> [<target>] [options]"
    assert {o.flags for o in made.everywhere} >= {"--project", "--json"}


def test_where_each_command_runs_is_said() -> None:
    by_name = {c.name: c.where for c in guide.guide().commands}
    assert by_name["engine setup"] == "anywhere" and by_name["catalog search"] == "anywhere"
    assert by_name["model list"] == "anywhere" and by_name["model add"] == "world"
    assert by_name["world new"] == "new" and by_name["init"] == "new"
    assert by_name["world create"] == "world" and by_name["up"] == "world"
    # Every name the two lists hold is a command, or the start of some.
    for prefix in (*guide.ANYWHERE, *guide.MAKES_A_FOLDER):
        assert any(n == prefix or n.startswith(prefix + " ") for n in by_name), prefix


def test_every_job_names_only_commands_and_options_that_exist() -> None:
    commands = guide.tree()
    commands.pop("")
    known = set(commands)
    options = {
        name: {o for p in c.params if p.param_type_name == "option" for o in p.opts}
        for name, c in commands.items()
    }
    ids = [job.id for job in guide.JOBS]
    assert len(ids) == len(set(ids)) and all(re.fullmatch(r"[a-z][a-z-]*", i) for i in ids)
    used: set[str] = set()
    for job in guide.JOBS:
        assert job.steps and job.when.endswith("."), job.id
        for step in job.steps:
            name, flags = _split(step.command, known)
            used.add(name)
            for flag in flags:
                assert flag in options[name] | GLOBAL, f"{step.command!r}: {name} has no {flag}"
            assert step.why.endswith("."), step.command
    # The jobs between them reach most of what there is.
    assert len(used) >= 45


def test_a_world_without_an_mcp_server_is_told_how_to_get_one() -> None:
    setup = guide.mcp_setup("the notice", [])
    assert setup.servers == [] and setup.notice == "the notice"
    shown = [s.command for s in setup.steps]
    assert shown[0].startswith("mirror world import ") and "mirror world create" in shown
    assert not any("expose" in c for c in shown)  # that comes after the agent is onboarded
    assert guide.mcp_setup("n", ["tools"]).servers == ["tools"]
