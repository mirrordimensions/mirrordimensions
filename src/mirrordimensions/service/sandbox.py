# SPDX-License-Identifier: Apache-2.0
"""Bring a project's sealed network up and down, and prove it with doctor (M1).

Until twins exist (M2), each app is served by a stub web server behind the gateway.
"""

from __future__ import annotations

import ipaddress
import json
import os
import secrets as secrets_module
import socket
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, cast

from mirrordimensions.config.loader import load_model
from mirrordimensions.config.manifest import Manifest
from mirrordimensions.engine import outbound
from mirrordimensions.engine.base import LanSeal, ModelFront, update_note
from mirrordimensions.engine.docker_api import Docker
from mirrordimensions.engine.registry import get_engine
from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos.awake import keep_awake
from mirrordimensions.hostos.files import read_json, write_text
from mirrordimensions.hostos.lock import ProjectLock
from mirrordimensions.network import sandbox
from mirrordimensions.network.certs import ensure_leaves
from mirrordimensions.network.egress_check import Check, DoctorReport, run_doctor
from mirrordimensions.network.events import Collector
from mirrordimensions.project import Project
from mirrordimensions.service.engine_use import engine_in_use
from mirrordimensions.twins.base import get_twin
from mirrordimensions.twins.relay import Relay
from mirrordimensions.world import publictext
from mirrordimensions.world.model import World

StepFn = Callable[[str], None] | None


def _manifest(project: Project) -> Manifest:
    manifest, problems = load_model(project.manifest_path, Manifest)
    if manifest is None:
        first = problems[0].render() if problems else "unknown problem"
        raise MirrorError("mirror.yaml is not valid.", first, "Run: mirror validate")
    return manifest


def _read_world(path: Path) -> World:
    """The generated company, or a refusal if its file was cut short."""
    try:
        return World.model_validate_json(path.read_text(encoding="utf-8"))
    except ValueError as exc:  # pydantic's ValidationError is one
        raise MirrorError(
            "world.json cannot be read.",
            f"{path} is not a complete world ({str(exc).splitlines()[0][:120]}).",
            "Generate it again: mirror world create",
        ) from exc


def world_plan(project: Project, manifest: Manifest | None = None) -> sandbox.Plan:
    """The world's plan, with MCP servers' tools loaded and the install root known."""
    result = sandbox.plan_from(manifest or _manifest(project), project.root)
    ca = project.state_dir / "ca" / "root-ca.crt"
    if ca.is_file():
        result.ca_pem = ca.read_bytes()
    world = project.state_dir / "world.json"
    if result.devices and world.is_file():  # the building knows the company's people
        from mirrordimensions.devices.people import badge_holders

        found = _read_world(world)
        result.people = badge_holders(found, result.sites)
    _list_models(project, result)
    described = [a for a in result.apps if a.described is not None]
    if described:  # their records are made from the company's people and history
        from mirrordimensions.twins.base import fill_described

        known = _read_world(world) if world.is_file() else None
        for app in described:
            assert app.described is not None  # noqa: S101
            fill_described(app.described, known, result.seed, app.id)
    return result


MODEL_VARIABLE = "ASSIST_MODEL"  # where agent programs read their model's name


def _list_models(project: Project, plan: sandbox.Plan) -> None:
    """The models this world uses at each route, by the name the agents call them: each
    agent's own, and each a comparison pairs with an agent (decision 0048)."""
    from mirrordimensions.service import agents, compare

    used: dict[str, set[str]] = {m.name: set() for m in plan.models}
    for name in agents.agent_files(project):
        try:
            agent, _ = agents.load_agent(project, name)
        except MirrorError:
            continue  # `mirror validate` names it; a world still comes up without it
        value = agent.env.get(MODEL_VARIABLE, "")
        if agent.model in used and value and "${" not in value:
            used[agent.model].add(value)
    for name in compare.names(project):
        try:
            found = compare.load(project, name)
        except MirrorError:
            continue
        for choice in found.models:
            if choice.route in used:
                used[choice.route].add(choice.model)
    for model in plan.models:
        # A model its maker trains on is refused at the gateway, so it is not offered
        # either (decision 0050).
        model.listed = sorted(
            n
            for n in used[model.name]
            if not any(fnmatchcase(n.lower(), p.lower()) for p in model.trained)
        )


ANTHROPIC_VERSION = "2023-06-01"
Fetch = Callable[[str, dict[str, str]], dict[str, object] | None]


def _fetch_json(url: str, headers: dict[str, str]) -> dict[str, object] | None:
    import urllib.error
    import urllib.request

    request = urllib.request.Request(url, headers=headers)  # noqa: S310 (https, fixed host)
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:  # noqa: S310
            found = json.loads(answer.read())
    except (urllib.error.URLError, TimeoutError, ValueError):
        return None
    return found if isinstance(found, dict) else None  # pyright: ignore[reportUnknownVariableType]


def describe_models(plan: sandbox.Plan, fetch: Fetch = _fetch_json) -> list[str]:
    """Read, on this computer, each listed model's entry from its provider's model API, so
    the gateway can answer a request for the list with the provider's own words, never
    from inside the world (decision 0048). Returns the models it could not read."""
    missed: list[str] = []
    for model in plan.models:
        model.entries = []
        if model.provider not in ("anthropic", "openai") or not model.credential:
            continue
        if model.via:  # on a company network this computer may not reach the provider
            missed += model.listed
            continue
        if model.provider == "anthropic" and model.key_scheme in (None, "x-api-key"):
            headers = {"x-api-key": model.credential, "anthropic-version": ANTHROPIC_VERSION}
        else:
            headers = {"Authorization": f"Bearer {model.credential}"}
        base = model.base_path if model.base_path is not None else "/v1"
        for name in model.listed:
            entry = fetch(f"https://{model.host}{base}/models/{name}", headers)
            if entry is not None and entry.get("id") == name:
                model.entries.append(entry)
            else:
                missed.append(name)
    return missed


def _docker() -> tuple[Docker, str, str, float]:
    engine = get_engine()
    status = engine.status()
    if status.state != "running":
        raise MirrorError(
            "The engine is not running.",
            f"Its state is {status.state}.",
            "Run: mirror engine start",
        )
    return (
        Docker(engine.docker_endpoint()),
        engine.name,
        status.boundary or "",
        status.clock_offset_s or 0.0,
    )


SECRET_KEYS = ("db_password", "admin_password", "user_password", "secret_key", "internal_token")


def app_secrets(project: Project, manifest: Manifest) -> dict[str, str]:
    """Per-install secrets for each twin, generated once and kept owner-only on the host."""
    path = project.state_dir / "secrets.json"
    current: dict[str, str] = (
        read_json(
            path,
            f"Restore it from a copy, or remove {path} and build the world again: "
            "mirror world create",
        )
        if path.is_file()
        else {}
    )
    changed = False
    for app in manifest.apps:
        for key in SECRET_KEYS:
            name = f"{app.id}:{key}"
            if name not in current:
                current[name] = secrets_module.token_urlsafe(24)
                changed = True
    if changed:
        write_text(path, json.dumps(current, indent=2, sort_keys=True) + "\n", owner_only=True)
    return current


Resolver = Callable[[str, int], str]


def _resolve_ipv4(host: str, port: int) -> str:
    """The provider's address, looked up on the host (never from inside the sandbox)."""
    try:
        infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    except OSError as exc:
        raise MirrorError(
            f"Cannot look up the model host {host}.",
            str(exc),
            "Check the host name in mirror.yaml and this machine's network.",
        ) from exc
    return str(infos[0][4][0])


def _proxy_address(proxy: str, resolve: Resolver) -> str:
    """The company proxy's one address, looked up on the host, as the firewall holds it."""
    name, _, port = proxy.rpartition(":")
    try:
        address = name if _is_ipv4(name) else resolve(name, int(port))
    except MirrorError as exc:
        raise MirrorError(
            f"Cannot look up the company proxy {name}.",
            exc.why,
            f"Check this computer is on the company network, or change the proxy: "
            f"{outbound.COMMAND} --proxy <host:port>. To call the model directly: "
            f"{outbound.COMMAND} --off.",
        ) from exc
    if not outbound.reachable_from_gateway(address):
        raise MirrorError(
            f"The company proxy {proxy} is on this computer, where the gateway cannot go.",
            "Nothing in the sandbox has a route to this computer: that is part of the seal. "
            "A proxy that runs on the computer itself (a local agent, or one that only a "
            "proxy script names) cannot carry the gateway's calls.",
            "Give the address of the proxy on the network, the one your proxy script or "
            "your network team names. See docs/restricted-networks.md.",
        )
    return f"{address}:{port}"


def open_model_routes(
    plan: sandbox.Plan,
    environ: Mapping[str, str],
    resolve: Resolver = _resolve_ipv4,
    company: outbound.Outbound | None = None,
    only: set[str] | None = None,
) -> list[tuple[str, str, int]]:
    """Fill each model route's one upstream and real credential, and return the firewall
    entries that let exactly those out. The credential is read from the host's environment;
    it is given to the gateway only, never to anything the agent can reach.

    On a company network (decision 0032) the gateway is also given the company's root, and
    a cloud route leaves through the company's proxy: the firewall then holds the proxy's
    one address in place of the model's.

    `only` names the routes whose credential must be there: a check of one agent does not
    fail for the key of a route it never calls."""
    company = outbound.load() if company is None else company
    plan.outbound_root = company.pem.encode()
    proxy = _proxy_address(company.proxy, resolve) if company.proxy and plan.models else ""
    plan.proxy_sign_in = outbound.sign_in(environ) if proxy else None
    for model in plan.models:
        model.via = ""
        if model.upstream:
            # A server on the company's own network is reached directly, as configured.
            address, _, port = model.upstream.rpartition(":")
            model.port = int(port)
            model.ip = address if _is_ipv4(address) else resolve(address, model.port)
        elif proxy:
            # The proxy looks the model's host up; this computer may not be able to.
            model.port, model.ip, model.via = 443, "", proxy
        else:
            model.port = 443
            model.ip = resolve(model.host, model.port)
        if model.credential_env:
            value = environ.get(model.credential_env)
            if not value and only is not None and model.name not in only:
                continue  # a route this agent does not call: its key is not asked for
            if not value:
                raise MirrorError(
                    f"Model route {model.name!r} needs {model.credential_env}, which is unset.",
                    "The gateway adds the real credential; the agent holds only a placeholder.",
                    f"Set {model.credential_env} in this shell, then try again.",
                )
            model.credential = value
    return sandbox.egress_entries(plan)


def _is_ipv4(text: str) -> bool:
    try:
        return isinstance(ipaddress.ip_address(text), ipaddress.IPv4Address)
    except ValueError:
        return False


def apply_model_routes(plan: sandbox.Plan, *, need_keys: bool = True) -> list[str]:
    """Resolve the model routes and set the engine firewall to exactly their upstreams.

    Building a world calls no model, so it passes `need_keys=False`: a route whose key is
    not set is built without one and named in what is returned. The key is asked for when
    the sandbox is started for a run."""
    only = None if need_keys else set[str]()
    entries = open_model_routes(plan, os.environ, only=only) if plan.models else []
    get_engine().set_egress_allow(entries)
    if need_keys:
        describe_models(plan)
    return [m.name for m in plan.models if m.credential_env and not m.credential]


def apply_lan_seal(project: Project, docker: Docker, plan: sandbox.Plan) -> None:
    """Keep the workstations on the agents' network apart (decision 0049): each reaches the
    gateway and the resolver, and a browser agent its own browser; none reaches another, so
    agents meet only through the company's systems, where everything is recorded. Called
    once the networks exist, and again before each run, so a browser agent defined since
    `mirror up` has its pair."""
    from mirrordimensions.agents import browser, hosted
    from mirrordimensions.config.agent import Agent
    from mirrordimensions.service.agents import agent_files

    pairs: list[tuple[str, str]] = []
    for name, path in agent_files(project).items():
        agent, _ = load_model(path, Agent)
        if agent is not None and agent.mode == "browser":
            pairs.append(
                (
                    hosted.placement(plan, name).ip,
                    browser.placement(plan, name).ip,
                )
            )
    macs = docker.network_macs(sandbox.LAN)
    missing = [ip for ip in (plan.addr.gw_lan, plan.addr.dns_ip) if ip not in macs]
    if missing:
        raise MirrorError(
            "The sandbox is not up.",
            f"Nothing answers at {', '.join(missing)} on the office network.",
            "Run: mirror up",
        )
    get_engine().set_lan_seal(
        LanSeal(
            bridge=f"br-{docker.network_id(sandbox.LAN)[:12]}",
            infrastructure=[macs[plan.addr.gw_lan], macs[plan.addr.dns_ip]],
            pairs=pairs,
        )
    )


FRONTS_FILE = "fronts.json"  # model host -> the public address `mirror up` delivered


def model_fronts(project: Project) -> dict[str, str]:
    """The model hosts' public addresses the engine delivers to the gateway, as the last
    `mirror up` set them (decision 0047); empty before one."""
    path = project.state_dir / FRONTS_FILE
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(found, dict):
        return {}
    return {str(k): str(v) for k, v in cast(dict[str, Any], found).items()}


def seal_and_front(project: Project, docker: Docker, plan: sandbox.Plan) -> list[str]:
    """The engine's rules for a sandbox just started, by `mirror up` or a build: workstations
    kept apart (decision 0049) and model hosts delivered to the gateway (decision 0047), with
    the addresses recorded for each run's coverage. Returns the model hosts given one."""
    apply_lan_seal(project, docker, plan)
    fronted = apply_model_fronts(docker, plan)
    # A run's own plan does not look the model hosts up again.
    write_text(
        project.state_dir / FRONTS_FILE,
        json.dumps(dict(sorted(plan.model_fronts.items())), indent=1) + "\n",
    )
    return fronted


def apply_model_fronts(docker: Docker, plan: sandbox.Plan) -> list[str]:
    """Deliver the agents' traffic for each model host's public address to the gateway
    (decision 0047); return the hosts given one. Called once the gateway is running."""
    fronts = plan.model_fronts
    engine = get_engine()
    if not fronts:
        engine.set_model_fronts(None)
        return []
    pid = docker.pid(sandbox.GATEWAY_NAME)
    if pid <= 1:
        raise MirrorError(
            "The gateway is not running, so the model hosts cannot be reached.",
            f"{sandbox.GATEWAY_NAME} has no running process.",
            "Run: mirror up",
        )
    engine.set_model_fronts(
        ModelFront(
            bridge=f"br-{docker.network_id(sandbox.LAN)[:12]}",
            gateway_pid=pid,
            gateway_ip=plan.addr.gw_lan,
            addresses=sorted(set(fronts.values())),
        )
    )
    return sorted(fronts)


def up(project: Project, on_step: StepFn = None) -> list[str]:
    manifest = _manifest(project)
    plan = world_plan(project, manifest)
    docker, *_ = _docker()
    with (
        ProjectLock(project.state_dir, "up"),
        engine_in_use(project, "up"),
        keep_awake("Starting the sandbox"),
    ):
        leaves = ensure_leaves(
            project.state_dir / "ca", project.state_dir / "certs", plan.tls_names, plan.seed
        )
        if on_step:
            on_step(f"{len(leaves)} certificates for {', '.join(plan.tls_names)}")
        apply_model_routes(plan)
        names = sandbox.up(
            docker,
            plan,
            leaves,
            secrets=[],
            app_secrets=app_secrets(project, manifest),
            on_step=on_step,
        )
        fronted = seal_and_front(project, docker, plan)
        if on_step and fronted:
            on_step(
                f"Model hosts at their public address, through the gateway: {', '.join(fronted)}"
            )
        from mirrordimensions.service.changes import record_applied

        record_applied(project, manifest)  # the gateway has these rules and visibility now
    return names


def down(project: Project, purge: bool = False) -> None:
    plan = world_plan(project)
    docker, *_ = _docker()
    with ProjectLock(project.state_dir, "down"), engine_in_use(project, "down"):
        sandbox.down(docker, plan, purge=purge)
        get_engine().set_egress_allow([])  # with the world down, nothing may leave
        get_engine().set_model_fronts(None)
        get_engine().set_lan_seal(None)
        (project.state_dir / FRONTS_FILE).unlink(missing_ok=True)


PORTAL_FILE = "portal.json"  # written by `mirror portal` while it serves this project


def _serving_port(path: Path) -> int | None:
    """The port a marker names, if something listens there on 127.0.0.1. A server that was
    killed (or stopped by a signal its web server re-raises) leaves its marker behind."""
    import socket

    try:
        port = int(json.loads(path.read_text(encoding="utf-8"))["port"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not 0 < port < 65536:
        return None
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return port
    except OSError:
        return None


def running_portal_port(project: Project) -> int | None:
    """The port of this project's portal, if one is serving it."""
    return _serving_port(project.state_dir / PORTAL_FILE)


def running_operator_port(project: Project) -> int | None:
    """The port of this project's operator MCP server over HTTP, if one is serving."""
    return _serving_port(project.state_dir / "operator.json")  # `mirror mcp serve --http`


DOCTOR_FILE = "doctor.json"  # the last report, for the portal's Health screen


def check_owner(docker: Docker, plan: sandbox.Plan) -> None:
    """Every world's sandbox has the same container names: say so when the one running is
    another world's, and not report on it as this one."""
    owner = docker.labels(sandbox.GATEWAY_NAME).get(sandbox.LABEL)
    if owner != plan.world:
        raise MirrorError(
            f"The sandbox running in the engine is {owner or 'another world'}'s, "
            f"not {plan.world}'s.",
            "Its checks would describe that world, not this one.",
            "Bring that sandbox down and this one up: mirror down, then mirror up here.",
        )


def doctor(project: Project, latency_budget_ms: float = 10.0) -> DoctorReport:
    plan = world_plan(project)
    docker, driver, boundary, offset = _docker()
    for name in (sandbox.DNS_NAME, sandbox.GATEWAY_NAME, sandbox.RELAY_NAME):
        if not docker.is_running(name):
            raise MirrorError("The sandbox is not up.", f"{name} is not running.", "Run: mirror up")
    check_owner(docker, plan)
    bridges = {
        f"br-{docker.network_id(n)[:12]}": n for n in (sandbox.LAN, sandbox.APPS, sandbox.UPLINK)
    }
    collector = Collector(docker, project.state_dir / "sandbox" / "events.jsonl", bridges, offset)
    collector.start()
    try:
        ca_pem = (project.state_dir / "ca" / "root-ca.crt").read_bytes()
        twin_fetch = _twin_fetcher(project, plan, docker)
        with keep_awake("Checking the sandbox"):
            report = run_doctor(
                plan,
                docker,
                collector,
                ca_pem,
                driver,
                boundary,
                twin_fetch,
                latency_budget_ms,
                portal_port=running_portal_port(project),
                operator_port=running_operator_port(project),
                relay_port=_serving_port(project.state_dir / "expose.json"),
                host_address=_host_address(),
                built=(project.state_dir / "built.json").is_file(),
            )
    finally:
        collector.close()  # a long-lived portal would otherwise keep recording
    note = update_note(get_engine().status().versions, datetime.now(UTC).date())
    if note:
        report.notes.append(note)
    world_file = project.state_dir / "world.json"
    if world_file.is_file():
        world = _read_world(world_file)
        from mirrordimensions.service import seed as seed_svc

        report.add(public_text_check(world, seed_svc.seeded_texts(project)))
    # A model service that may train on what the world sends it (decision 0050): a note,
    # not a broken seal; `mirror run` refuses one that trains by default.
    from mirrordimensions.service import training

    for route in _manifest(project).models:
        said = training.caution(training.of_route(route))
        if said:
            report.notes.append(said)
    # Kept for the portal's Health screen, which shows the last check and its age.
    kept = report.model_dump(mode="json")
    kept["checked_at"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    write_text(project.state_dir / DOCTOR_FILE, json.dumps(kept, indent=2) + "\n", owner_only=True)
    return report


def public_text_check(world: World, skip: frozenset[str]) -> Check:
    """Undetectability, on the world's own text: it is not in the published package
    (decision 0029, point 2)."""
    found = publictext.check(world, skip=skip)
    return Check(
        suite="content",
        name="World text is not in the published package",
        outcome="pass" if found.within_limit else "fail",
        detail=found.line(),
    )


def admin_fetcher(project: Project, app_id: str) -> Callable[[str, str, bytes], tuple[int, bytes]]:
    """For `mirror system try`: ask a product directly, through the relay, as its administrator."""
    manifest = _manifest(project)
    plan = world_plan(project, manifest)
    docker, *_ = _docker()
    app = next(a for a in plan.apps if a.id == app_id)
    twin = get_twin(app.product)
    if twin is None:
        raise MirrorError(
            f"{app_id} has no twin.",
            "Only systems with a twin can be tried.",
            "Run: mirror system list",
        )
    if docker.labels(sandbox.GATEWAY_NAME).get(sandbox.LABEL) != plan.world:
        # Every world's sandbox uses the same container names: never ask another world's.
        raise MirrorError(
            "The sandbox is not up.",
            f"No sandbox of {plan.world} is running in the engine.",
            "Run: mirror up",
        )
    relay = Relay(docker)
    ctx = sandbox.twin_context(plan, app, app_secrets(project, manifest))
    twin.bootstrap(docker, relay, ctx)
    return lambda method, path, body: twin.admin_fetch(relay, ctx, method, path, body)  # type: ignore[attr-defined]


def _host_address() -> str | None:
    """The address containers in the engine see the host at, where the control plane runs."""
    host = getattr(get_engine(), "host_address", None)
    return str(host()) if callable(host) else None


def _twin_fetcher(
    project: Project, plan: sandbox.Plan, docker: Docker
) -> Callable[[str], str | None] | None:
    """A function that asks the first twin with a URL-fetching feature to fetch a URL; it
    returns the twin's answer when the twin refused at once."""
    secrets = app_secrets(project, _manifest(project))
    relay = Relay(docker)
    for app in plan.apps:
        twin = get_twin(app.product)
        fetch = getattr(twin, "fetch_external", None)
        if twin is None or fetch is None or app.visibility == "absent":
            continue
        ctx = sandbox.twin_context(plan, app, secrets)
        twin.bootstrap(docker, relay, ctx)
        return lambda url: fetch(relay, ctx, url)
    return None
