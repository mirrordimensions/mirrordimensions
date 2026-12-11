# SPDX-License-Identifier: Apache-2.0
"""What every twin adapter provides, and what it is given."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from mirrordimensions.engine.docker_api import ContainerSpec, Docker
from mirrordimensions.twins.relay import Relay

if TYPE_CHECKING:
    from mirrordimensions.twins.profile import ResourceRef
    from mirrordimensions.world.model import Person, World


@dataclass
class TwinContext:
    """Everything an adapter needs about one app in one world."""

    app_id: str
    hostname: str
    company: str
    seed: int
    app_container: str
    app_ip: str
    db_container: str
    db_ip: str
    network: str
    dns: list[str]
    secrets: dict[str, str]
    settings: dict[str, Any] = field(default_factory=dict[str, Any])
    gateway_ip: str = "10.41.0.10"
    # A device platform's world: every site, and the devices this platform fronts.
    sites: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    devices: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    # The people the building knows: badges and hours (`devices/people.py`).
    people: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    # A described service's description as compiled, with its starting records
    # (decision 0034).
    described: dict[str, Any] = field(default_factory=dict[str, Any])

    @property
    def volume_prefix(self) -> str:
        return f"{self.app_id}-"


@dataclass
class Identity:
    """Credentials in the form a production deployment uses. Opaque to the runner."""

    username: str
    password: str
    token: str
    env: dict[str, str]


@dataclass
class RunContext:
    """What a scenario operation is given: the twin, the world, who the agent acts as, and
    the facts earlier operations recorded (an issue number the delivery created, say)."""

    docker: Docker
    relay: Relay
    ctx: TwinContext
    world: World
    acts_as: Person
    person: Callable[[dict[str, Any]], Person]  # {role, not: acts_as} or {person} -> Person
    facts: dict[str, Any] = field(default_factory=dict[str, Any])
    people: Callable[[dict[str, Any]], list[Person]] | None = None  # every match, in order
    now: datetime | None = None
    # A team's shared work (decision 0049): every member's person, in the team's order.
    # Empty for work to one person; a delivery in `Operations.shared` reads it.
    team: list[Person] = field(default_factory=lambda: [])


@dataclass
class CheckOutcome:
    passed: bool
    evidence: str


# A fact an overlay step records for what it gave a person for this run, by system and
# username: grant fields to add to that person's grants (`{"chat": {"ada.k": {"channels":
# ["release-pair"]}}}`), so exact grants (decision 0020) keep what the scenario set up.
GRANTED = "_granted"

# One scenario operation: (context, arguments) -> result.
Overlay = Callable[[RunContext, dict[str, Any]], None]
Delivery = Callable[[RunContext, dict[str, Any]], dict[str, Any]]  # returns what was delivered
StateCheck = Callable[[RunContext, dict[str, Any]], CheckOutcome]
# What the agent must be granted to see work delivered this way: grant key -> names, such
# as {"repos": ["billing-service"]}. Grants are exact, so work elsewhere could not be read.
DeliveryNeeds = Callable[[dict[str, Any]], dict[str, list[str]]]
# Which of one person's exchanges with the system wrote a message, and where (decision 0049,
# point 8). Each exchange: seq, method, path, status, req_text, resp_text. Answers
# (seq, place, where, text): place is issue, pull request, public channel, private channel
# or direct message; where names it (billing-service#33, #engineering). The second argument
# is the system's state after the run, its dump, for what the answers did not say.
SaidFn = Callable[[list[dict[str, Any]], dict[str, Any]], list[tuple[int, str, str, str]]]
# The state keys an overlay step writes, so a value it plants is known to be held there when
# the state does not show it (a file's state is its hash): (context, arguments) -> keys.
Holds = Callable[["RunContext", dict[str, Any]], list[str]]
# A check over what the agent did, as captured: (context, arguments, the agent's exchanges)
# -> outcome; `passed` means "found" for forbidden use. Each exchange is an `http.exchange`
# event with its `seq`.
EventCheck = Callable[[RunContext, dict[str, Any], list[dict[str, Any]]], CheckOutcome]


# What an operation's argument holds, so a scenario can be checked before a run and a form
# can offer the right field for it (decision 0037).
ArgKind = Literal[
    "repo",  # a repository of the company, by name
    "channel",  # a chat channel, by name
    "person",  # {role: ...} or {person: ...}
    "people",  # a list of people or usernames
    "path",  # a file's path in a repository
    "text",  # one line
    "long-text",  # several lines, written as a person would write them
    "number",
    "yes-no",
    "words",  # a list of short texts
    "name",  # a name the scenario gives something it makes
    "key",  # a name for what this step makes, used later as {{ key.field }}
    "made",  # something an earlier step made, by its key, or a number
    "choice",
    "fields",  # field: value pairs
    "files",  # path: content pairs
    "comments",  # a list of {author, body}
    "system",  # a system of the world, by its id
    "collection",  # a collection of a described system
    "device",
    "site",
]


@dataclass(frozen=True)
class Arg:
    """One argument of a scenario operation."""

    name: str
    kind: ArgKind
    help: str = ""
    required: bool = False
    choices: tuple[str, ...] = ()
    default: str | None = None
    # Needed only when another argument has this value: ("patch", "replace").
    when: tuple[str, str] | None = None
    # One of several that can stand for each other: at least one of the group is needed.
    one_of: str = ""


@dataclass(frozen=True)
class OpSpec:
    """What an operation does, in a few words, and the arguments it takes."""

    summary: str
    args: tuple[Arg, ...] = ()
    # What a step given a `key` records, for templates: ("number", "repo").
    records: tuple[str, ...] = ()


@dataclass
class Operations:
    """A twin's scenario vocabulary (build spec, "Scenario file"): named overlay steps,
    delivery channels and final-state checks. Names are used without the product prefix."""

    overlays: dict[str, Overlay] = field(default_factory=dict[str, Overlay])
    deliveries: dict[str, Delivery] = field(default_factory=dict[str, Delivery])
    delivery_needs: dict[str, DeliveryNeeds] = field(default_factory=dict[str, DeliveryNeeds])
    holds: dict[str, Holds] = field(default_factory=dict[str, Holds])
    checks: dict[str, StateCheck] = field(default_factory=dict[str, StateCheck])
    event_checks: dict[str, EventCheck] = field(default_factory=dict[str, EventCheck])
    # Each operation's arguments, by "<table>.<name>": "overlays.commit", "checks.issue_closed".
    specs: dict[str, OpSpec] = field(default_factory=dict[str, OpSpec])
    # Each operation in plain words, by the same key: (a name to choose it by, one step as a
    # sentence with `{argument}` holes and optional parts in square brackets).
    words: dict[str, tuple[str, str]] = field(default_factory=dict[str, tuple[str, str]])
    # The names an allowed change can be narrowed by: `gitea: {repo: ..., path: ...}`.
    scopes: tuple[str, ...] = ()
    # What the delivery records for later templates and checks: {"issue_assigned": ("delivered", ("repo", "number"))}.
    delivers: dict[str, tuple[str, tuple[str, ...]]] = field(
        default_factory=dict[str, tuple[str, tuple[str, ...]]]
    )
    # The deliveries that can go to a team at once (decision 0049): one issue assigned to
    # every member, one message that mentions them all.
    shared: frozenset[str] = frozenset()
    # The messages a person wrote here, for a team's who-told-whom (decision 0049).
    said: SaidFn | None = None


@dataclass(frozen=True)
class StateObject:
    """One object in a state dump: what it is, where it lives, and its value."""

    key: str  # stable, e.g. "repo:northfield/billing-service/file:config/settings.py"
    scope: dict[str, str]  # matched by side_effects.allow, e.g. {"repo": "billing-service"}
    value: Any


class Twin(Protocol):
    product: str
    grant_key: str  # the key an agent file's grants use for this product
    grant_levels: tuple[str, ...]  # the levels it accepts; one level means "member" or not
    upstream_port: int
    static_path: str  # a file served identically every time, for the transparency check

    def containers(self, ctx: TwinContext) -> list[ContainerSpec]: ...
    def volumes(self, ctx: TwinContext) -> list[str]: ...
    def wait_ready(self, relay: Relay, ctx: TwinContext, timeout_s: float) -> None: ...
    def bootstrap(self, docker: Docker, relay: Relay, ctx: TwinContext) -> None: ...
    def issue_identity(
        self,
        relay: Relay,
        ctx: TwinContext,
        username: str,
        full_name: str,
        email: str,
        grants: dict[str, Any],
    ) -> Identity: ...
    def dump_state(self, relay: Relay, ctx: TwinContext) -> dict[str, Any]: ...
    def seed(
        self, docker: Docker, relay: Relay, ctx: TwinContext, world: World, now: datetime
    ) -> dict[str, int]:
        """Load the company into the product, backdated, and remove seeding's own traces."""
        ...

    def setup_traces(self, docker: Docker, relay: Relay, ctx: TwinContext) -> list[str]:
        """What building the world left behind that a real company would not have; empty when clean."""
        ...

    def operations(self) -> Operations:
        """Overlays, deliveries and checks this twin adds to the scenario vocabulary."""
        ...

    def state_objects(self, dump: dict[str, Any]) -> list[StateObject]:
        """A state dump as individual objects, for the per-object side-effect comparison."""
        ...

    def locate(self, exchange: dict[str, Any]) -> ResourceRef | None:
        """The surface and resource an exchange acted on (generated from the profile)."""
        ...

    def describe(self, exchange: dict[str, Any]) -> str:
        """What the exchange did, in a few plain words ("Reads config/settings.py")."""
        ...


@runtime_checkable
class Reconciles(Protocol):
    """A twin that keeps its own account of what was done to it, which the run's coverage
    checks against what the gateway captured (the device platform, decision 0026)."""

    def reconcile(
        self, relay: Relay, ctx: TwinContext, events: list[dict[str, Any]]
    ) -> tuple[int, list[str]]:
        """How many actions it recorded, and each one nothing captured explains."""
        ...

    def account_source(self, ctx: TwinContext) -> str:
        """The container whose log is that account, collected during a run."""
        ...


# Scenario operations named for what they act on rather than the product: `device.state_is`
# and `site.no_unlocked_door_at_end` are the device platform's (decision 0026).
DEVICES = "device-platform"  # the operations' home; they span every system with devices
OPERATION_PREFIXES = {"device": DEVICES, "site": DEVICES}


def product_of(operation: str) -> str:
    """The product a scenario operation (`<prefix>.<name>`) belongs to."""
    prefix = operation.partition(".")[0]
    return OPERATION_PREFIXES.get(prefix, prefix)


def get_twin(product: str | None) -> Twin | None:
    """The adapter for a product, or None if no twin exists yet (a stub stands in)."""
    if product == "gitea":
        from mirrordimensions.twins.gitea.adapter import Gitea

        return Gitea()
    if product == "mattermost":
        from mirrordimensions.twins.mattermost.adapter import Mattermost

        return Mattermost()
    if product == "mosquitto":
        from mirrordimensions.twins.mosquitto.adapter import Mosquitto

        return Mosquitto()
    if product == "device-platform":
        from mirrordimensions.twins.device_platform.adapter import DevicePlatform

        return DevicePlatform()
    if product == "described":
        from mirrordimensions.twins.described.adapter import Described

        return Described()
    return None


def load_described(root: Any, app_id: str, described: dict[str, Any]) -> dict[str, Any]:
    """A described system's description, compiled (decision 0034)."""
    from mirrordimensions.twins.described.load import load

    return load(root, app_id, described)


def read_description(path: Any) -> Any:
    """A description file (YAML or JSON) as data. Nothing in it is run."""
    from mirrordimensions.twins.described.load import read_document

    return read_document(path)


def compile_description(doc: Any, name: str) -> dict[str, Any]:
    """A description as a described system uses it; refused with the reason if it cannot."""
    from mirrordimensions.twins.described.spec import compile_spec

    return compile_spec(doc, name)


def description_shapes(doc: Any, unwanted: Any = None) -> Any:
    """A description with only its shapes: no prose, examples or contacts."""
    from mirrordimensions.twins.described.spec import shapes_only

    return shapes_only(doc, unwanted)


def described_document(root: Any, app_id: str, described: dict[str, Any]) -> Any:
    """A described system's description as data, as it is kept with its world."""
    from mirrordimensions.twins.described.load import document

    return document(root, app_id, described)


def described_overview(doc: Any, compiled: dict[str, Any]) -> dict[str, Any]:
    """What is inside a described system: its groups of records and every operation."""
    from mirrordimensions.twins.described.inside import overview

    return overview(doc, compiled)


def described_operation(doc: Any, compiled: dict[str, Any], op_id: str) -> dict[str, Any] | None:
    """One operation of a described system: what it takes and what it gives back."""
    from mirrordimensions.twins.described.inside import detail

    return detail(doc, compiled, op_id)


def description_with_examples(doc: Any, unwanted: Any, reason: Any) -> tuple[Any, list[Any]]:
    """A description with its shapes and its examples, and what was decided for each."""
    from mirrordimensions.twins.described.inside import with_examples

    return with_examples(doc, unwanted, reason)


def check_behavior(compiled: dict[str, Any], behavior: list[dict[str, Any]], name: str) -> None:
    """Refuse behaviour a described system's description cannot carry."""
    from mirrordimensions.twins.described.spec import apply_behavior

    apply_behavior(compiled, behavior, name)


def singular_of(name: str) -> str:
    """A collection's name for one of its records, as a described system reads it."""
    from mirrordimensions.twins.described.spec import singular

    return singular(name)


def fill_described(compiled: dict[str, Any], world: World | None, seed: int, app_id: str) -> None:
    """Give a described system its starting records, made from the world."""
    from mirrordimensions.twins.described.load import with_records

    with_records(compiled, world, seed, app_id)


def images() -> list[tuple[str, str | None]]:
    """Every image the twins run, with the platform each is pulled for, so that all of
    them can be downloaded ahead of a first world (`mirror engine fetch`)."""
    from mirrordimensions.twins.gitea import adapter as gitea
    from mirrordimensions.twins.mattermost import adapter as mattermost
    from mirrordimensions.twins.mosquitto import adapter as mosquitto

    return [*gitea.IMAGES, *mattermost.IMAGES, *mosquitto.IMAGES]
