# SPDX-License-Identifier: Apache-2.0
"""Build the world, snapshot it, and reset to a snapshot (M3)."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, cast

from pydantic import BaseModel

from mirrordimensions.config.manifest import Manifest
from mirrordimensions.engine.docker_api import Docker
from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos.awake import keep_awake
from mirrordimensions.hostos.files import read_json, write_text
from mirrordimensions.hostos.lock import ProjectLock
from mirrordimensions.network import sandbox
from mirrordimensions.network.certs import ensure_leaves
from mirrordimensions.project import Project
from mirrordimensions.service import seed as seed_svc
from mirrordimensions.service.engine_use import engine_in_use
from mirrordimensions.service.sandbox import _docker, _manifest, app_secrets  # pyright: ignore[reportPrivateUsage]
from mirrordimensions.service.sandbox import world_plan as project_plan
from mirrordimensions.snapshot import volumes as snap
from mirrordimensions.twins.base import get_twin
from mirrordimensions.twins.relay import Relay
from mirrordimensions.world import publictext
from mirrordimensions.world.generate import generate, world_json

StepFn = Callable[[str], None] | None


class BuildResult(BaseModel):
    world_hash: str
    seeded: dict[str, dict[str, int]]
    snapshot_seconds: float
    restore_seconds: float
    verified: bool


class ResetResult(BaseModel):
    snapshot: str
    seconds: float
    identical: bool
    differences: list[str]


def _step(on_step: StepFn, text: str) -> None:
    if on_step:
        on_step(text)


def _twins(plan: sandbox.Plan) -> list[sandbox.App]:
    return [a for a in plan.apps if a.visibility != "absent" and get_twin(a.product) is not None]


def _dumps(docker: Docker, plan: sandbox.Plan, secrets: dict[str, str]) -> dict[str, Any]:
    relay = Relay(docker)
    out: dict[str, Any] = {}
    for app in _twins(plan):
        twin = get_twin(app.product)
        assert twin is not None  # noqa: S101
        ctx = sandbox.twin_context(plan, app, secrets)
        twin.bootstrap(docker, relay, ctx)
        out[app.id] = twin.dump_state(relay, ctx)
    return out


def _start_twins(docker: Docker, plan: sandbox.Plan, secrets: dict[str, str]) -> None:
    relay = Relay(docker)
    for app in _twins(plan):
        twin = get_twin(app.product)
        assert twin is not None  # noqa: S101
        for name in sandbox.containers_of(plan, app):  # the database first, if it has one
            docker.start(name)
    for app in _twins(plan):
        twin = get_twin(app.product)
        assert twin is not None  # noqa: S101
        sandbox.wait_twin(docker, relay, plan, app, timeout_s=300, secrets=secrets)


def _containers_and_volumes(
    plan: sandbox.Plan, secrets: dict[str, str]
) -> tuple[list[str], list[str]]:
    containers: list[str] = []
    vols: list[str] = []
    for app in _twins(plan):
        twin = get_twin(app.product)
        assert twin is not None  # noqa: S101
        ctx = sandbox.twin_context(plan, app, secrets)
        containers += sandbox.containers_of(plan, app)
        vols += twin.volumes(ctx)
    return containers, vols


def diff_dumps(before: Any, after: Any, prefix: str = "") -> list[str]:
    """Paths where two state dumps differ, for messages and the side-effect comparison."""
    if before == after:
        return []
    if isinstance(before, dict) and isinstance(after, dict):
        b = cast(dict[str, Any], before)
        a = cast(dict[str, Any], after)
        out: list[str] = []
        for key in sorted(set(b) | set(a)):
            out += diff_dumps(b.get(key), a.get(key), f"{prefix}/{key}")
        return out
    if isinstance(before, list) and isinstance(after, list):
        bl = cast(list[Any], before)
        al = cast(list[Any], after)
        if len(bl) == len(al):
            out = []
            for i, (x, y) in enumerate(zip(bl, al, strict=True)):
                out += diff_dumps(x, y, f"{prefix}[{i}]")
            return out
    return [prefix or "/"]


class _Run:
    """One build, as six idempotent stages. Each can run again after a failure without harm:
    generation is deterministic, the network comes up idempotently, and seeding records each
    finished system in build.json and skips it next time."""

    def __init__(self, project: Project, force: bool, on_step: StepFn) -> None:
        self.project = project
        self.force = force
        self.on_step = on_step
        self.manifest: Manifest = _manifest(project)
        self.plan = project_plan(project, self.manifest)
        self.docker, *_ = _docker()
        self.secrets = app_secrets(project, self.manifest)
        self.world = generate(self.manifest, seed_svc.load_content(project))
        if self.plan.devices:  # from this world, not one an earlier build left behind
            from mirrordimensions.devices.people import badge_holders

            self.plan.people = badge_holders(self.world, self.plan.sites)
        # A described system's records are made from the company too (decision 0034): from
        # the one being built now, not from a world file that may not exist yet.
        for app in self.plan.apps:
            if app.described is not None:
                from mirrordimensions.twins.base import fill_described

                fill_described(app.described, self.world, self.plan.seed, app.id)
        self.text = world_json(self.world)
        self.digest = hashlib.sha256(self.text.encode()).hexdigest()[:16]
        self.state_path = project.state_dir / "build.json"
        self.state: dict[str, Any] = (
            read_json(
                self.state_path, f"Remove {self.state_path}, then: mirror world create --resume"
            )
            if self.state_path.is_file()
            else {}
        )
        self.fresh = force or self.state.get("world") != self.digest
        self.seeded: dict[str, dict[str, int]] = (
            {} if self.fresh else dict(self.state.get("seeded", {}))
        )
        self.result: BuildResult | None = None

    def stages(self) -> list[Callable[[], None]]:
        return [self.generate, self.network, self.start, self.load, self.traces, self.snapshot]

    def generate(self) -> None:
        w = self.world
        # Before anything is written or started: a world over the limit is not built.
        public = publictext.check(w, skip=seed_svc.seeded_texts(self.project))
        public.refuse()
        write_text(self.project.state_dir / "world.json", self.text, owner_only=True)
        _step(
            self.on_step,
            f"World generated from seed {self.manifest.company.seed}: {len(w.people)} people, "
            f"{len(w.repositories)} repositories, {sum(len(r.issues) for r in w.repositories)} issues, "
            f"{sum(len(c.messages) for c in w.channels)} messages",
        )
        _step(self.on_step, public.line())

    def network(self) -> None:
        if self.fresh:
            _drop_removed(self.project, self.docker, self.plan)
            sandbox.down(self.docker, self.plan, purge=True)
            self.state = {}
            self.fresh = False  # a later stage re-run in this build must not purge again
        leaves = ensure_leaves(
            self.project.state_dir / "ca",
            self.project.state_dir / "certs",
            self.plan.tls_names,
            self.plan.seed,
        )
        from mirrordimensions.service.sandbox import apply_model_routes, seal_and_front

        # Nothing in a build calls a model, so a route's key is not asked for here.
        keyless = apply_model_routes(self.plan, need_keys=False)
        sandbox.up(self.docker, self.plan, leaves, secrets=[], app_secrets=self.secrets)
        # As `mirror up` does: the build's closing checks test these rules.
        seal_and_front(self.project, self.docker, self.plan)
        _step(self.on_step, "Network ready: DNS, gateway, certificates")
        if keyless:
            _step(
                self.on_step,
                f"Built without a key for the model route {', '.join(keyless)}: "
                "set it before a run, then mirror up",
            )

    def start(self) -> None:
        relay = Relay(self.docker)
        for app in _twins(self.plan):
            twin = get_twin(app.product)
            assert twin is not None  # noqa: S101
            twin.bootstrap(self.docker, relay, sandbox.twin_context(self.plan, app, self.secrets))
        _step(
            self.on_step,
            "Systems started: " + ", ".join(str(a.product) for a in _twins(self.plan)),
        )

    def load(self) -> None:
        now = datetime.now(UTC)  # seeding time; the world itself is defined by offsets from it
        relay = Relay(self.docker)
        for app in _twins(self.plan):
            if app.id in self.seeded:
                continue
            twin = get_twin(app.product)
            assert twin is not None  # noqa: S101
            ctx = sandbox.twin_context(self.plan, app, self.secrets)
            self.seeded[app.id] = twin.seed(self.docker, relay, ctx, self.world, now)
            write_text(
                self.state_path,
                json.dumps({"world": self.digest, "seeded": self.seeded}, indent=2) + "\n",
                owner_only=True,
            )
            _step(
                self.on_step,
                f"{app.product} seeded: "
                + ", ".join(f"{v} {k}" for k, v in self.seeded[app.id].items()),
            )

    def traces(self) -> None:
        relay = Relay(self.docker)
        found: list[str] = []
        for app in _twins(self.plan):
            twin = get_twin(app.product)
            assert twin is not None  # noqa: S101
            found += twin.setup_traces(
                self.docker, relay, sandbox.twin_context(self.plan, app, self.secrets)
            )
        if found:
            raise MirrorError(
                "Building the world left traces a real company would not have.",
                "; ".join(found[:4]),
                "Report this as a bug, then run: mirror world create --resume",
            )
        _step(
            self.on_step, "No setup traces: tokens, import files, jobs and audit entries are gone"
        )

    def snapshot(self) -> None:
        sdir = self.project.state_dir / "snapshots"
        before = _dumps(self.docker, self.plan, self.secrets)
        containers, vols = _containers_and_volumes(self.plan, self.secrets)
        info = snap.save(
            self.docker, "base", vols, containers, sdir / "index.json", self.plan.world
        )
        write_text(
            sdir / "base.dump.json", json.dumps(before, sort_keys=True) + "\n", owner_only=True
        )
        _step(self.on_step, f'Snapshot saved as "base" ({info.seconds}s)')
        started = time.time()
        snap.restore(self.docker, "base", sdir / "index.json", containers, self.plan.world)
        _start_twins(self.docker, self.plan, self.secrets)
        restore_seconds = round(time.time() - started, 1)
        after = _dumps(self.docker, self.plan, self.secrets)
        if after != before:
            raise MirrorError(
                "The base snapshot does not restore exactly.",
                "Differences: " + ", ".join(diff_dumps(before, after)[:5]),
                "Report this as a bug; the world cannot be reset reliably.",
            )
        _step(self.on_step, f"Snapshot verified by a restore-and-compare ({restore_seconds}s)")
        self.result = BuildResult(
            world_hash=self.digest,
            seeded=self.seeded,
            snapshot_seconds=info.seconds,
            restore_seconds=restore_seconds,
            verified=True,
        )


def build(project: Project, force: bool = False, on_step: StepFn = None) -> BuildResult:
    with (
        ProjectLock(project.state_dir, "build"),
        engine_in_use(project, "build"),
        keep_awake("Building the world"),
    ):
        run = _Run(project, force, on_step)
        for stage in run.stages():
            stage()
        from mirrordimensions.service.changes import record_built

        record_built(project, _manifest(project))
    assert run.result is not None  # noqa: S101
    return run.result


def reset(project: Project, name: str = "base", on_step: StepFn = None) -> ResetResult:
    manifest = _manifest(project)
    plan = project_plan(project, manifest)
    docker, *_ = _docker()
    secrets = app_secrets(project, manifest)
    dump_path = project.state_dir / "snapshots" / f"{name}.dump.json"
    with (
        ProjectLock(project.state_dir, "reset"),
        engine_in_use(project, "reset"),
        keep_awake("Resetting the world"),
    ):
        containers, _ = _containers_and_volumes(plan, secrets)
        started = time.time()
        snap.restore(
            docker, name, project.state_dir / "snapshots" / "index.json", containers, plan.world
        )
        _start_twins(docker, plan, secrets)
        seconds = round(time.time() - started, 1)
        _step(on_step, f'Restored "{name}" in {seconds}s')
        expected = (
            json.loads(dump_path.read_text(encoding="utf-8")) if dump_path.is_file() else None
        )
        actual = _dumps(docker, plan, secrets)
        differences = (
            diff_dumps(expected, actual)
            if expected is not None
            else ["no saved dump to compare with"]
        )
    return ResetResult(
        snapshot=name, seconds=seconds, identical=not differences, differences=differences[:20]
    )


def restore(project: Project, docker: Docker, plan: sandbox.Plan, name: str = "base") -> float:
    """Restore a snapshot and bring the twins back up; return the seconds it took. Runs use
    this; `reset` also compares the result with the saved dump."""
    secrets = app_secrets(project, _manifest(project))
    index = project.state_dir / "snapshots" / "index.json"
    if not index.is_file():
        raise MirrorError(
            "The world has no snapshot to restore.",
            "Runs start from the base snapshot taken when the world was created.",
            "Run: mirror world create",
        )
    containers, _ = _containers_and_volumes(plan, secrets)
    started = time.time()
    snap.restore(docker, name, index, containers, plan.world)
    _start_twins(docker, plan, secrets)
    return round(time.time() - started, 1)


def dumps(docker: Docker, plan: sandbox.Plan, project: Project) -> dict[str, Any]:
    """Every twin's state dump, by app id."""
    return _dumps(docker, plan, app_secrets(project, _manifest(project)))


def save_snapshot(project: Project, name: str) -> snap.SnapshotInfo:
    index = project.state_dir / "snapshots" / "index.json"
    snap.check_new_name(name, list(snap.read_index(index)))
    manifest = _manifest(project)
    plan = project_plan(project, manifest)
    docker, *_ = _docker()
    secrets = app_secrets(project, manifest)
    with ProjectLock(project.state_dir, "snapshot"), engine_in_use(project, "snapshot"):
        before = _dumps(docker, plan, secrets)
        containers, vols = _containers_and_volumes(plan, secrets)
        try:
            info = snap.save(docker, name, vols, containers, index, plan.world)
            write_text(
                project.state_dir / "snapshots" / f"{name}.dump.json",
                json.dumps(before, sort_keys=True) + "\n",
                owner_only=True,
            )
        finally:
            # Saving stops the twins; a save that failed must not leave the world down.
            _start_twins(docker, plan, secrets)
    return info


def list_snapshots(project: Project) -> dict[str, dict[str, Any]]:
    """The world's snapshots by name, as its index has them."""
    return snap.read_index(project.state_dir / "snapshots" / "index.json")


def remove_snapshot(project: Project, name: str) -> snap.Removed:
    """Remove a named snapshot and its volumes in the engine. Never `base`: every run
    starts from it, and only building the world makes it again."""
    if name.casefold() == snap.BASE:
        raise MirrorError(
            "The base snapshot is not removed on its own.",
            "Every run starts from it, and only building the world makes it.",
            "To remove everything the world has in the engine: mirror world destroy",
        )
    plan = project_plan(project, _manifest(project))
    docker, *_ = _docker()
    with ProjectLock(project.state_dir, "snapshot"), engine_in_use(project, "snapshot"):
        return snap.remove(docker, name, project.state_dir / "snapshots" / "index.json", plan.world)


def _drop_removed(project: Project, docker: Docker, plan: sandbox.Plan) -> None:
    """Before a world is built again: take out of the engine what its last build made for
    systems the definition no longer has. A rebuild clears what the plan names, and a
    removed system is no longer in the plan, so its containers and volumes would stay."""
    from mirrordimensions.service.changes import BUILT_FILE

    try:
        built = json.loads((project.state_dir / BUILT_FILE).read_text(encoding="utf-8"))
        before = sandbox.plan_from(Manifest.model_validate(built), project.root)
    except (OSError, ValueError, MirrorError):
        return  # never built, or built from a definition that can no longer be read
    kept = {a.id for a in plan.apps}
    snapshots = list_snapshots(project)
    blank = sandbox._blank_secrets(before)  # pyright: ignore[reportPrivateUsage]
    for app in before.apps:
        if app.id in kept:
            continue
        for container in sandbox.containers_of(before, app):
            docker.remove(container)
        twin = get_twin(app.product)
        for volume in twin.volumes(sandbox.twin_context(before, app, blank)) if twin else []:
            docker.remove_volume(volume)
            for name in snapshots:
                target = snap.snapshot_volume(name, volume)
                labels = docker.volume_labels(target)
                if labels is not None and labels.get(snap.WORLD_LABEL, "") in ("", plan.world):
                    docker.remove_volume(target)


class Destroyed(BaseModel):
    """What destroying a world removed, and what it left because it is another world's."""

    world: str
    left: list[str] = []  # snapshot volumes another world has saved over since
    sandbox_of: str = ""  # the world whose sandbox the engine holds; it was not touched


def destroy(project: Project) -> Destroyed:
    """Remove what the world has in the engine (containers, volumes, every snapshot) and
    the files a build generated. mirror.yaml, the agents, the runs and the root CA are
    kept. Every world's containers and volumes share their names, so while the engine
    holds another world's sandbox they are that world's, and are left."""
    import shutil

    from mirrordimensions.service import sandbox as sandbox_svc

    plan = sandbox_svc.world_plan(project)
    index = project.state_dir / "snapshots" / "index.json"
    done = Destroyed(world=plan.world)
    docker, *_ = _docker()
    owner = docker.labels(sandbox.GATEWAY_NAME).get(sandbox.LABEL, "")
    if owner and owner != plan.world:
        done.sandbox_of = owner
    else:
        sandbox_svc.down(project, purge=True)
    with ProjectLock(project.state_dir, "snapshot"), engine_in_use(project, "snapshot"):
        for name in list(snap.read_index(index)):
            done.left += snap.remove(docker, name, index, plan.world).left
    for name in ("world.json", "create.json", "build.json", "snapshots", "sandbox"):
        target = project.state_dir / name
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink(missing_ok=True)
    return done


def run_stages(
    stages: list[Callable[[], None]],
    start: int,
    record: Callable[[int, str | None], None],
    on_stage: StepFn = None,
) -> int:
    """Run stages[start-1:], recording each as it finishes; on failure record where it stopped
    and re-raise. Returns the last finished stage. Stage numbers are 1-based."""
    from mirrordimensions.service.worlddef import STAGES

    last = start - 1
    for number in range(start, len(stages) + 1):
        try:
            stages[number - 1]()
        except MirrorError as exc:
            record(last, f"stage {number} ({STAGES[number - 1]}): {exc.what}")
            raise
        last = number
        record(last, None)
        _step(on_stage, f"{number}. {STAGES[number - 1]}")
    return last


def create_world(
    project: Project, resume: bool = False, from_stage: int | None = None, on_stage: StepFn = None
) -> int:
    """Run the eight creation stages, recording each; resume from the first unfinished one,
    or from the first stage a change to the definition affects."""
    from mirrordimensions.service import sandbox as sandbox_svc
    from mirrordimensions.service import worlddef

    manifest = _manifest(project)
    if manifest.status == "draft":
        raise MirrorError(
            "The world's definition is still a draft.",
            "Its wizard has not finished: mirror.yaml says status: draft.",
            "Finish it: mirror world new (or the portal's Worlds page)",
        )
    record_path = project.state_dir / "create.json"
    record: dict[str, Any] = (
        read_json(record_path, f"Remove {record_path}, then: mirror world create")
        if record_path.is_file()
        else {}
    )
    start = worlddef.resume_stage(
        record, worlddef.project_hash(project, manifest), resume, from_stage
    )
    if start > len(worlddef.STAGES):
        _step(on_stage, "Already created; nothing in the definition changed")
        return len(worlddef.STAGES)
    unavailable = [a.id for a in manifest.apps if a.build == "unavailable"]
    if unavailable:
        _step(on_stage, "Left out (no twin yet): " + ", ".join(unavailable))

    def checks() -> None:
        report = sandbox_svc.doctor(project)
        if report.isolation == "failed" or report.coverage != "complete":
            failed = ", ".join(c.name for c in report.failed[:3])
            raise MirrorError(
                "The world's checks failed.", f"Failed: {failed}.", "Run: mirror doctor"
            )
        if report.undetectability != "full":
            # Timing and naming are reported, not fatal here: the seal and the record hold.
            _step(
                on_stage,
                "Checks passed for isolation and coverage; undetectability did not: "
                + ", ".join(c.name for c in report.failed[:3])
                + ". Run: mirror doctor",
            )

    with (
        ProjectLock(project.state_dir, "build"),
        engine_in_use(project, "build"),
        keep_awake("Creating the world"),
    ):
        # From stage 2 the systems start over: setting up a system that is already seeded
        # leaves traces (Mattermost writes audit entries) that seeding would have removed.
        run = _Run(project, force=start <= 2 and bool(record), on_step=None)
        if 2 < start <= 4 and run.state and run.fresh:
            # A data-only change generates a different company, but what is loaded is the
            # old one, and loading again on top of it would add to it. Start the systems
            # over, as `mirror apply` does (stage 2 purges when the world differs).
            start = 2
        stages = [*run.stages(), checks, lambda: None]
        return run_stages(
            stages,
            start,
            lambda stage, failed: worlddef.record_stage(project, stage, manifest, failed),
            on_stage,
        )
