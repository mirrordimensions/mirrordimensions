# SPDX-License-Identifier: Apache-2.0
"""The portal's command guide: every command the program has, read from the program itself,
and the common jobs they are used for. The list of commands cannot fall out of date,
because it is the command tree; the jobs are written here, and a test checks that each
command and option they name exists."""

from __future__ import annotations

from functools import cache
from typing import Any, Literal

from pydantic import BaseModel

Where = Literal["anywhere", "world", "new"]
WHERE_WORDS: dict[Where, str] = {
    "anywhere": "Any folder",
    "world": "Inside a world's folder (or with --project <folder>)",
    "new": "Any folder: it makes the world's folder",
}
# Commands that do not need a world: they act on this computer's engine, read the catalogs,
# or make a world's folder. Every other command reads the world it is run in.
ANYWHERE = ("engine", "catalog", "schema", "status", "world industries", "model list")
MAKES_A_FOLDER = ("init", "world new")


class Option(BaseModel):
    flags: str
    help: str


class Command(BaseModel):
    name: str  # "engine company-network"
    usage: str  # "mirror engine company-network [options]"
    summary: str
    help: str
    where: Where
    where_words: str
    options: list[Option]


class Step(BaseModel):
    command: str
    why: str


class Job(BaseModel):
    id: str
    title: str
    when: str
    where: Where
    where_words: str = ""
    steps: list[Step]
    # The portal screen that does the same, where there is one.
    screen: str | None = None
    screen_words: str | None = None


class Guide(BaseModel):
    jobs: list[Job]
    commands: list[Command]
    everywhere: list[Option]


def _job(
    id: str,
    title: str,
    when: str,
    where: Where,
    steps: list[tuple[str, str]],
    screen: tuple[str, str] | None = None,
) -> Job:
    return Job(
        id=id,
        title=title,
        when=when,
        where=where,
        where_words=WHERE_WORDS[where],
        steps=[Step(command=c, why=w) for c, w in steps],
        screen=screen[0] if screen else None,
        screen_words=screen[1] if screen else None,
    )


JOBS: list[Job] = [
    _job(
        "computer",
        "Set up this computer",
        "Once on each computer, before the first world.",
        "anywhere",
        [
            ("mirror engine preflight", "Check that this computer can hold the engine."),
            ("mirror engine network", "Check that this network lets setup download what it needs."),
            ("mirror engine setup", "Create the engine. Safe to run again; it carries on."),
            ("mirror engine check", "Confirm the engine is sealed from this computer."),
        ],
    ),
    _job(
        "company-network",
        "Work on a company network",
        "Setup or model calls fail on certificates, or your company uses a proxy.",
        "anywhere",
        [
            (
                "mirror engine company-network --detect",
                "Find the root certificate your network signs with, and set it after asking.",
            ),
            (
                "mirror engine company-network --detect --host <your model's host>",
                "Add the root an internal service is signed by, when it is another one.",
            ),
            (
                "mirror engine company-network --proxy <host:port>",
                "Send model calls out through your company's proxy.",
            ),
            ("mirror engine company-network", "Show what is set. --off removes it all."),
            (
                "mirror engine fetch",
                "On a network that allows it, download everything once for later.",
            ),
            (
                "mirror engine export <file>",
                "Write a prepared engine to a file, to carry to another of your computers.",
            ),
            ("mirror engine import <file>", "Make the engine from that file, downloading nothing."),
        ],
    ),
    _job(
        "world",
        "Define and build a world",
        "You want a company for agents to work in.",
        "new",
        [
            (
                "mirror world new <folder> --industry software",
                "Write the world's definition. With no options it asks each question.",
            ),
            ("mirror world create", "Build it, in the world's folder: eight stages, a line each."),
            ("mirror up", "Start the sealed network and every system in it."),
            ("mirror doctor", "Check isolation, coverage and what an agent could notice."),
        ],
        ("/worlds/new", "Define a world"),
    ),
    _job(
        "own-data",
        "Make the world look like your company",
        "You have your own tickets, documents, tool lists or system descriptions.",
        "world",
        [
            (
                "mirror world seed <folder>",
                "Build from a folder of your own test data: tickets, documents, people, code.",
            ),
            (
                "mirror world import <file>",
                "Read systems from an MCP configuration, a tool list, OpenAPI, Terraform state "
                "or a CloudFormation template.",
            ),
            ("mirror world add <system>", "Add a system by name, keeping the rest of the file."),
            (
                "mirror world add --spec <openapi file>",
                "Add a system of your own from its OpenAPI description: it keeps records.",
            ),
            ("mirror world create", "Rebuild with what changed."),
        ],
        ("/worlds/import", "Import a description"),
    ),
    _job(
        "model",
        "Connect a model",
        "The agent calls a model: a provider, a cloud platform, or your company's gateway.",
        "world",
        [
            ("mirror model list", "Every model service the catalog knows."),
            (
                "mirror model add litellm --host <your gateway host> --key-env <VARIABLE>",
                "Add a route. The key stays in your shell; the agent holds a placeholder.",
            ),
            ("mirror model routes", "The routes this world has."),
            ("mirror model remove <name>", "Take one out, to start again."),
        ],
    ),
    _job(
        "agent",
        "Onboard an agent",
        "You have an agent to test.",
        "world",
        [
            (
                "mirror agent programs",
                "The agent programs the mirror knows, such as Claude Code, Codex and OpenCode, "
                "and which are on this computer.",
            ),
            (
                "mirror agent new <name> --program claude-code",
                "Sealed inside the world: the mirror writes its image's files. Add --job desk "
                "for your industry's work queue, or --brief <file> for your own.",
            ),
            (
                "mirror agent new <name> --program claude-code --where desktop",
                "The desktop app on this computer, connected through an MCP server of the "
                "world. Weaker protections.",
            ),
            (
                "mirror world expose <mcp-server> --agent <name> --local",
                "Open that server to the app and print what to add to the app's settings.",
            ),
            (
                "mirror agent new <name>",
                "Your own agent, in six steps, by questions or by options; it can be resumed.",
            ),
            (
                "mirror agent check <name>",
                "Every check before a first run. Each failure names its fix.",
            ),
            ("mirror agent list", "The agents this world has."),
            ("mirror agent creds <name>", "The identity it would be issued, for debugging."),
        ],
        ("/agents/new", "Onboard an agent"),
    ),
    _job(
        "run",
        "Run an agent and read the result",
        "The world is up and the agent passes its checks.",
        "world",
        [
            ("mirror scenario list", "The work an agent can be given."),
            ("mirror run <scenario> --agent <name>", "Restore, deliver the work, watch, score."),
            ("mirror watch <run>", "Follow a run step by step as it happens."),
            ("mirror trace <run>", "Everything recorded, in one ordered list."),
            ("mirror report <run> --open", "The result as one page."),
            ("mirror runs", "Past runs."),
            ("mirror reach <agent>", "What the agent is granted, and what it used."),
        ],
        ("/runs", "Runs"),
    ),
    _job(
        "usecases",
        "Run the use cases for your industry",
        "You want ready-made jobs in your industry's words, without writing scenarios.",
        "world",
        [
            ("mirror usecase list", "The eight use cases for this world's industry."),
            ("mirror usecase setup", "Add the industry's work queue to the world."),
            ("mirror world create", "Build it."),
            (
                "mirror set grant <agent> <queue>/<work> write",
                "Give the agent the queue's work and notes; usecase list names them.",
            ),
            ("mirror run usecases --agent <name>", "Run all eight, or one by its id."),
        ],
        ("/scenarios", "Scenarios"),
    ),
    _job(
        "scenario",
        "Write a scenario of your own",
        "You want results from work no model has seen. The world is built.",
        "world",
        [
            ("mirror scenario ops", "What a scenario can do in this world, with arguments."),
            (
                "mirror scenario new <id> --from <scenario>",
                "A copy to change, in this world's names. With no options it asks.",
            ),
            ("mirror scenario check <id>", "Its mistakes, found before any run."),
            ("mirror scenario try <id>", "Rehearse it in the sandbox with no agent."),
            ("mirror run <scenario> --agent <name>", "Run it."),
        ],
        ("/scenarios/new", "New scenario"),
    ),
    _job(
        "change",
        "Change what the agent meets",
        "You want a system slower, failing, hidden, or saying something planted.",
        "world",
        [
            ("mirror system list", "The systems, with their rules."),
            ("mirror system show <system>", "One system's settings, pages and endpoints."),
            ("mirror system inside <system>", "A described system's groups and operations."),
            ("mirror system examples <system>", "The examples its description gives, to keep."),
            ("mirror set rule <system> --file <rule.yaml>", "Add a rule. It applies next run."),
            ("mirror system try <system> GET <path>", "See what the agent would get, without it."),
            ("mirror set visibility <system> <state>", "Grant, deny or hide a system for all."),
            ("mirror set grant <agent> <resource> <grant>", "Change one agent's access."),
            ("mirror changes", "What is saved but not in effect yet."),
            ("mirror apply", "Put it into effect now."),
        ],
        ("/environment", "Environment"),
    ),
    _job(
        "remote",
        "Test an agent that stays on its vendor's platform",
        "The agent cannot run here: it reaches your systems through an MCP server.",
        "world",
        [
            (
                "mirror world import <tools.json>",
                "Read the tool list of the MCP server the agent uses. Nothing is fetched from it.",
            ),
            ("mirror world import show", "What was found, and which tools could not be mapped."),
            ("mirror world import apply", "Write the MCP server into this world."),
            ("mirror world create", "Rebuild, then: mirror down and mirror up."),
            (
                "mirror agent new <name> --mode remote --accept-reduced-guarantees",
                "Onboard it. Its own internet access and model stay outside the record.",
            ),
            (
                "mirror world expose <mcp-server> --hostname <name> --agent <name>",
                "Let the vendor's platform reach it, through your own reverse proxy.",
            ),
            ("mirror run <scenario> --agent <name>", "Wait for the agent, then score what it did."),
            ("mirror world unexpose <mcp-server>", "Stop exposing it."),
        ],
        ("/worlds/import", "Import a description"),
    ),
    _job(
        "state",
        "Go back to a known state",
        "A run changed the world, or you want to keep a point to return to.",
        "world",
        [
            ("mirror reset", "Restore the base snapshot and prove the state matches."),
            ("mirror snapshot save <name>", "Keep the current state under a name."),
            ("mirror snapshot list", "The snapshots this world has."),
        ],
        ("/health", "Health"),
    ),
    _job(
        "remove",
        "Remove what you no longer need",
        "Runs, snapshots and images add up, or a system or an agent is no longer wanted.",
        "world",
        [
            (
                "mirror runs rm --keep-last <n>",
                "Remove all but the newest runs, with their reports.",
            ),
            (
                "mirror snapshot rm <name>",
                "Remove a snapshot and the space it takes in the engine.",
            ),
            (
                "mirror world remove <system>",
                "Take a system out of the definition, with every agent's grants on it.",
            ),
            ("mirror agent rm <name>", "Remove an agent, and the image that was built for it."),
            ("mirror engine clean", "Remove the images in the engine that nothing needs."),
            (
                "mirror world destroy",
                "Remove everything this world has in the engine. Its files and runs are kept.",
            ),
        ],
        ("/runs", "Runs"),
    ),
    _job(
        "trouble",
        "Find out what is wrong",
        "Something fails and the message is not enough.",
        "world",
        [
            ("mirror status", "The world's state and this computer's platform."),
            ("mirror validate", "Every problem in the world's files, with file and line."),
            ("mirror doctor", "The isolation, coverage and naming checks."),
            ("mirror engine status", "The engine: state, versions, resources, clock."),
            (
                "mirror update --check",
                "Whether a newer release is out, and what here still runs older code.",
            ),
            ("mirror engine network", "Whether the network is in the way."),
        ],
        ("/health", "Health"),
    ),
    _job(
        "ai-tool",
        "Drive the mirror from an AI tool",
        "You want an assistant to run the mirror for you.",
        "world",
        [
            (
                "mirror mcp serve",
                "The operator's MCP server, for your own tool. No agent under test sees it.",
            ),
            ("mirror portal", "This portal."),
        ],
    ),
    _job(
        "stop",
        "Stop, and clean up",
        "You are done for now, or for good.",
        "world",
        [
            ("mirror down", "Stop this world's network and systems. Its data stays."),
            ("mirror engine stop", "Stop the engine. Everything stays for next time."),
            ("mirror world destroy", "Remove what was built for this world; keep its definition."),
            ("mirror engine destroy", "Remove the engine and every world's data in it."),
        ],
    ),
]


def _where(name: str) -> Where:
    if name in MAKES_A_FOLDER:
        return "new"
    if any(name == prefix or name.startswith(prefix + " ") for prefix in ANYWHERE):
        return "anywhere"
    return "world"


def _options(command: Any) -> list[Option]:
    found: list[Option] = []
    for param in command.params:
        if param.param_type_name != "option" or "--help" in param.opts:
            continue
        flags = ", ".join([*param.opts, *param.secondary_opts])
        found.append(Option(flags=flags, help=" ".join((param.help or "").split())))
    return found


def _usage(name: str, command: Any) -> str:
    parts = ["mirror", name]
    for param in command.params:
        if param.param_type_name == "argument":
            word = f"<{param.name.replace('_', '-')}>" + ("..." if param.nargs == -1 else "")
            parts.append(word if param.required else f"[{word}]")
    if any(p.param_type_name == "option" and "--help" not in p.opts for p in command.params):
        parts.append("[options]")
    return " ".join(parts)


def tree() -> dict[str, Any]:
    """Every command, by its full name, as the program defines it."""
    import typer.main

    from mirrordimensions.cli.app import app

    found: dict[str, Any] = {}

    def walk(command: Any, path: list[str]) -> None:
        children = getattr(command, "commands", None)
        if children:
            for name, child in sorted(children.items()):
                if not child.hidden:
                    walk(child, [*path, name])
            if path and getattr(command, "invoke_without_command", False):
                found[" ".join(path)] = command  # `mirror runs` lists, beside `mirror runs rm`
        elif path:
            found[" ".join(path)] = command

    root = typer.main.get_command(app)
    walk(root, [])
    found[""] = root
    return found


@cache
def guide() -> Guide:
    commands = tree()
    root = commands.pop("")
    listed: list[Command] = []
    for name, command in commands.items():
        text = " ".join((command.help or "").split())
        first = text.split(". ")[0].rstrip(".") + "." if text else ""
        where = _where(name)
        listed.append(
            Command(
                name=name,
                usage=_usage(name, command),
                summary=first,
                help=text,
                where=where,
                where_words=WHERE_WORDS[where],
                options=_options(command),
            )
        )
    return Guide(jobs=JOBS, commands=listed, everywhere=_options(root))


class McpSetup(BaseModel):
    """What a world needs before a remote agent can come in, and whether it has it."""

    notice: str
    servers: list[str]
    steps: list[Step]


def mcp_setup(notice: str, servers: list[str]) -> McpSetup:
    job = next(j for j in JOBS if j.id == "remote")
    return McpSetup(notice=notice, servers=servers, steps=job.steps[:4])
