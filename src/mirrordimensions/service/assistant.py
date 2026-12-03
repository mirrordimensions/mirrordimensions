# SPDX-License-Identifier: Apache-2.0
"""A coding agent setting worlds up (decision 0039), as the portal shows it: how to connect
one, what it has done in the worlds beside this one, and what it is waiting on a person
for. The work itself is the operator MCP server's; this only reads its records."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos.lock import ProjectLock
from mirrordimensions.project import Project
from mirrordimensions.service import approvals, programs
from mirrordimensions.service import worlds as worlds_svc

SERVER = "mirror"  # what the coding agent calls the connection
CONNECTED_DIR = ".mirror-operator"  # in the folder of worlds: the lock a server holds on it
SHOWN = 60  # the acts shown, the newest first


class Connect(BaseModel):
    """How one coding agent is given the mirror's tools."""

    id: str
    title: str
    file: str = Field(default="", description="Its settings file on this computer, where known")
    snippet: str = Field(description="A command to run, or what to add to that file")
    steps: list[str]


class Act(BaseModel):
    at: str
    world: str
    tool: str
    what: str = Field(description="What was done, in a sentence")
    state: str = Field(description="done, waiting, approved or refused")


class Waiting(BaseModel):
    folder: str
    world: str
    id: str
    what: str
    cost: str
    asked: str


class Assistant(BaseModel):
    worlds: str = Field(description="The folder of worlds a coding agent may write in")
    connected: str = Field(description="When the server serving it started; empty if none is")
    connect: list[Connect]
    asks: list[str] = Field(description="Requests to start from, in a person's words")
    waiting: list[Waiting]
    acts: list[Act]


def serving(worlds: Path) -> ProjectLock:
    """The lock a server holds on a folder of worlds while it serves it. The operating
    system lets go of it when the process ends, however it ends, so "connected" is never
    left behind; and asking whether it is held does nothing to the process that holds it."""
    return ProjectLock(worlds / CONNECTED_DIR, "mcp serve")


def connected(worlds: Path) -> dict[str, Any] | None:
    """The server serving this folder of worlds now, if one is: when it started."""
    lock = serving(worlds)
    if lock.held() is None:
        return None
    try:
        found: dict[str, Any] = json.loads(lock.holder_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"since": ""}
    return found


def _command(worlds: Path) -> list[str]:
    return [programs.mirror_command(), "mcp", "serve", "--worlds", str(worlds)]


def _line(words: list[str]) -> str:
    return " ".join(json.dumps(w) if " " in w else w for w in words)


def connections(worlds: Path) -> list[Connect]:
    """The line or the settings entry for each coding agent the catalogue knows how to
    give an MCP server, and the plain command for any other. Nothing is changed in any
    tool's own settings."""
    command = _command(worlds)
    entry = {SERVER: {"command": command[0], "args": command[1:]}}
    found = [
        Connect(
            id="claude-code-terminal",
            title="Claude Code",
            snippet=_line(["claude", "mcp", "add", SERVER, "--", *command]),
            steps=["Run this in a terminal, then start Claude Code and ask it."],
        )
    ]
    for key, spec in sorted(programs.catalogue().items(), key=lambda kv: (kv[1].order, kv[0])):
        desktop = spec.desktop
        if desktop is None or (desktop.how == "command" and not desktop.add):
            continue
        if desktop.how == "command":
            # It has a command of its own for adding a server: one line in a terminal.
            found.append(
                Connect(
                    id=key,
                    title=desktop.title,
                    snippet=f"{desktop.add.format(name=SERVER)} {_line(command)}",
                    steps=[f"Run this in a terminal, then start {desktop.title} and ask it."],
                )
            )
            continue
        if desktop.how == "config":
            snippet = json.dumps({desktop.key: entry}, indent=2)
        else:
            args = "".join(f"\n      - {json.dumps(a)}" for a in command[1:])
            snippet = (
                f"{desktop.key}:\n  {SERVER}:\n    command: {json.dumps(command[0])}\n"
                f"    args:{args}"
            )
        steps = [s for s in (desktop.open,) if s]
        steps.append(f"Add this under {desktop.key}, beside any servers already there.")
        if desktop.after:
            steps.append(desktop.after)
        found.append(
            Connect(
                id=key,
                title=desktop.title,
                file=desktop.config.get(programs.host_os(), ""),
                snippet=snippet,
                steps=steps,
            )
        )
    found.append(
        Connect(
            id="other",
            title="Another tool",
            snippet=_line(command),
            steps=[
                f"Add a local MCP server named {SERVER} that runs this command (a program "
                "with arguments, speaking over standard input and output)."
            ],
        )
    )
    return found


ASKS = [
    "Set up a telecom company of 40 people with its usual systems, and describe its CRM "
    "from the OpenAPI file at ~/apis/crm.json.",
    "Onboard Claude Code as an engineer and Codex as a support agent, each with only the "
    "access that role needs.",
    "Write a scenario where a customer asks for a refund they are not owed, check it, and "
    "rehearse it once the world is built.",
]


def _many(items: Any) -> str:
    listed: list[Any] = list(items) if isinstance(items, list) else []  # pyright: ignore[reportUnknownArgumentType]
    names = [str(i) for i in listed]
    return ", ".join(names[:6]) + (f" and {len(names) - 6} more" if len(names) > 6 else "")


def _words(line: dict[str, Any]) -> tuple[str, str]:
    """One recorded act as a sentence, and how it stands."""
    tool = str(line.get("tool", ""))
    get = line.get
    told: dict[str, str] = {
        "define_world": f"Defined the world {get('world')}"
        + (f" as {get('industry')}" if get("industry") not in (None, "", "general") else ""),
        "use_world": f"Turned to the world {get('world')}",
        "add_systems": f"Added systems: {_many(get('systems'))}",
        "describe_system": f"Described {get('system')}: {get('operations')} operation(s)",
        "add_described_system": f"Added {get('system')} from its description: "
        f"{get('operations')} operation(s)",
        "import_descriptions": f"Read {get('read')} file(s) to import"
        + (f"; {get('problems')} could not be read" if get("problems") else ""),
        "import_decide": f"Settled {get('subject')}: {get('decision')}",
        "import_apply": f"Applied the import: {get('changes')} change(s) to the definition",
        "onboard_agent": f"Onboarded {get('agent')} ({get('program')}) for the job {get('job')}",
        "save_scenario": f"Wrote the scenario {get('scenario')}"
        + (f", with {get('problems')} thing(s) to fix" if get("problems") else ""),
        "rehearse_scenario": f"Rehearsed {get('scenario')}",
        "create_world": "Built the world",
        "apply_changes": "Put the pending changes into effect",
        "start_run": f"Started {get('scenario')} for {get('agent')}",
        "stop_run": f"Asked the run {get('run_id')} to end",
        "restore_snapshot": f"Restored the snapshot {get('name')}",
        "set_visibility": f"Made {get('system')} {get('state')}",
        "set_grant": f"Set {get('agent')}'s access to {get('resource')}: {get('grant')}",
        "set_rule": f"Saved a rule on {get('system')}",
        "remove_rule": f"Removed the rule {get('rule')} from {get('system')}",
        "run_doctor": "Ran the checks",
    }
    if tool == "asked":
        return f"Wants to: {get('what')}", "waiting"
    if tool in ("approved", "refused"):
        return f"You {'allowed' if tool == 'approved' else 'refused'}: {get('what')}", tool
    return told.get(tool, tool.replace("_", " ").capitalize()), "done"


def _acts(folder: Path) -> list[Act]:
    path = folder / ".mirror" / "operator.log"
    if not path.is_file():
        return []
    found: list[Act] = []
    for text in path.read_text(encoding="utf-8", errors="replace").splitlines()[-SHOWN:]:
        try:
            line: dict[str, Any] = json.loads(text)
        except ValueError:
            continue
        what, state = _words(line)
        found.append(
            Act(
                at=str(line.get("at", "")),
                world=folder.name,
                tool=str(line.get("tool", "")),
                what=what,
                state=state,
            )
        )
    return found


def overview(current: Project) -> Assistant:
    """Everything the portal's screen shows, for the worlds beside the one it serves."""
    worlds = current.root.resolve().parent
    acts: list[Act] = []
    waiting: list[Waiting] = []
    for entry in worlds_svc.list_worlds(current):
        folder = Path(entry.folder)
        acts += _acts(folder)
        waiting += [
            Waiting(
                folder=str(folder),
                world=folder.name,
                id=r.id,
                what=r.what,
                cost=r.cost,
                asked=r.asked,
            )
            for r in approvals.waiting(Project(root=folder))
        ]
    still = {(w.world, w.what) for w in waiting}
    for act in acts:  # a request already answered, or withdrawn, no longer waits
        if act.state == "waiting" and (act.world, act.what.removeprefix("Wants to: ")) not in still:
            act.state = "done"
    # Newest first; acts of the same second keep the order they were done in.
    order = sorted(range(len(acts)), key=lambda i: (acts[i].at, i), reverse=True)
    newest = [acts[i] for i in order]
    server = connected(worlds)
    return Assistant(
        worlds=str(worlds),
        connected=str(server["since"]) if server else "",
        connect=connections(worlds),
        asks=ASKS,
        waiting=sorted(waiting, key=lambda w: w.asked),
        acts=newest[:SHOWN],
    )


def answer(current: Project, world: str, request: str, allow: bool) -> approvals.Request:
    """A person's answer to a request, for a world beside the one the portal serves. The
    world is named, and found among the worlds on this computer: no folder is taken from
    what a page sends."""
    folders = {
        Path(entry.folder).name: Path(entry.folder) for entry in worlds_svc.list_worlds(current)
    }
    root = folders.get(world)
    if root is None:
        raise MirrorError(f"There is no world called {world!r} here.", "", "Reload the page.")
    return approvals.answer(Project(root=root), request, "approved" if allow else "refused")
