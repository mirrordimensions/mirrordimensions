# SPDX-License-Identifier: Apache-2.0
"""The lima engine driver: macOS (Virtualization.framework) and Linux (QEMU with KVM).

Lima runs from the mirror's own folders: a pinned, checksum-verified `limactl` and a
private `LIMA_HOME`, so the user's own Lima instances are never listed or changed.
"""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import json
import os
import re
import shutil
import subprocess
import tarfile
import time
import urllib.request
from collections.abc import Callable
from importlib.resources import files
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from mirrordimensions.engine import netcheck, outbound, pins
from mirrordimensions.engine.base import (
    DockerEndpoint,
    EgressEntry,
    EngineStatus,
    LanSeal,
    ModelFront,
    Resources,
    UpdateOutcome,
    egress_allow_commands,
    lan_seal_script,
    model_front_script,
)
from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos.dirs import data_dir, engine_vm_dir
from mirrordimensions.hostos.files import make_dir, set_owner_only, write_text
from mirrordimensions.hostos.info import host_arch, host_os
from mirrordimensions.hostos.tls import outbound_context

INSTANCE = "engine"
# The longest socket path Lima makes under its home: SSH's control socket, with the 16
# characters SSH appends while it sets it up. A Unix socket path must fit in 104 bytes
# with its terminating zero on macOS (108 on Linux).
LONGEST_SOCKET = f"/{INSTANCE}/ssh.sock.{'x' * 16}"
MAX_SOCKET_PATH = 103
# Which provisioning was applied since the engine last booted (/run is cleared at boot).
APPLIED_MARKER = "/run/engine/applied.sha"
# Where provisioning leaves the name of a step that failed, and what each step fetches.
FAILED_MARKER = "/run/engine-failed"
STAGES = {
    "packages": "its packages",
    "docker": "Docker's signing key",
    "gvisor": "gVisor's signing key",
    "install": "Docker and gVisor",
    "microvm": "the microVM runtime",
}
StepFn = Callable[[str], None] | None

# The guest's pending updates, installed in the engine's own network namespace; prints
# what was upgraded, then REBOOT when a restart is due. Shared with the wsl driver.
UPDATE_SCRIPT = (
    "set -e; export DEBIAN_FRONTEND=noninteractive; "
    "apt-get update -q >/dev/null; "
    "apt-get -s -o Debug::NoLocking=1 full-upgrade | awk '/^Inst /{print $2\" \"$4}' "
    "| tr -d '(' > /run/engine-upgrading; "
    "apt-get -y -q -o Dpkg::Options::=--force-confold full-upgrade >/dev/null; "
    "date -u +%Y-%m-%d > /var/lib/engine/updated; "
    "cat /run/engine-upgrading; "
    "test -f /var/run/reboot-required && echo REBOOT || true"
)
# The versions `mirror engine status` and results report. Shared with the wsl driver.
VERSIONS_SCRIPT = (
    "printf 'kernel=%s\\n' \"$(uname -r)\"; "
    "printf 'docker=%s\\n' "
    "\"$(docker version --format '{{.Server.Version}}' 2>/dev/null)\"; "
    "printf 'runsc=%s\\n' \"$(runsc --version 2>/dev/null | head -1 | awk '{print $3}')\"; "
    ". /etc/os-release; printf 'guest=%s\\n' \"$PRETTY_NAME\"; "
    # When packages were last updated (an engine provisioned before the stamp
    # existed: when its packages were installed), and whether a restart is due.
    "printf 'updated=%s\\n' \"$(cat /var/lib/engine/updated 2>/dev/null || "
    'date -u -r /var/lib/engine/packages +%Y-%m-%d 2>/dev/null)"; '
    "printf 'reboot=%s\\n' \"$(test -f /var/run/reboot-required && echo yes || echo no)\""
)


def parse_versions(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        key, _, value = line.partition("=")
        if key and value:
            out[key] = value
    return out


def _note(on_step: StepFn, text: str) -> None:
    if on_step is not None:
        on_step(text)


def render_config(
    resources: Resources,
    guest_arch: pins.GuestArch,
    vm_type: str,
    nested: bool = False,
    image: Path | None = None,
    prepared: Path | None = None,
) -> str:
    """The Lima configuration for the engine VM. With `image`, the guest image is that
    file on this computer (still checked against its digest) and Lima downloads nothing.
    With `prepared`, the VM starts from an engine's own disk, unpacked from an export and
    checked there (engine/portable.py)."""
    template = files("mirrordimensions.engine.provision").joinpath("lima.yaml").read_text("utf-8")
    script = files("mirrordimensions.engine.provision").joinpath("provision.sh").read_text("utf-8")
    # Lima expands Go templates in provisioning scripts; {{.User}} is the guest user.
    script = outbound.for_engine(script.replace("__ENGINE_USER__", "{{.User}}"))
    if nested:
        script += "\n" + microvm_script()
    location, digest = pins.GUEST_IMAGES[guest_arch]
    if image is not None:
        location = str(image)
    # Written as JSON, which YAML reads: a path with backslashes or quotes stays one value.
    where = json.dumps(location)
    images = f'  - location: {where}\n    arch: "{guest_arch}"\n    digest: "{digest}"'
    if prepared is not None:
        images = f'  - location: {json.dumps(str(prepared))}\n    arch: "{guest_arch}"'
    provision = "\n".join(f"      {line}" if line else "" for line in script.splitlines())
    values = {
        "@@VM_TYPE@@": vm_type,
        "@@CPUS@@": str(resources.cpus),
        "@@MEMORY_GIB@@": str(resources.memory_gb),
        "@@DISK_GIB@@": str(resources.disk_gb),
        "@@IMAGES@@": images,
        "@@ROSETTA@@": "true" if vm_type == "vz" else "false",
        "@@PROVISION@@": provision,
        "@@NESTED@@": "true" if nested else "false",
    }
    for key, value in values.items():
        template = template.replace(key, value)
    return template


def microvm_script() -> str:
    """The optional microVM runtime's provisioning (Kata Containers with Firecracker)."""
    script = files("mirrordimensions.engine.provision").joinpath("microvm.sh").read_text("utf-8")
    for key, value in {
        "__KATA_SHA256_ARM64__": pins.KATA_SHA256["arm64"],
        "__KATA_SHA256_AMD64__": pins.KATA_SHA256["amd64"],
        "__FC_SHA256_AARCH64__": pins.FIRECRACKER_SHA256["aarch64"],
        "__FC_SHA256_X86_64__": pins.FIRECRACKER_SHA256["x86_64"],
    }.items():
        script = script.replace(key, value)
    return script


def nested_virtualization() -> tuple[bool, str]:
    """Whether this host can give the engine /dev/kvm, and why or why not.

    macOS: Apple M3 or later with macOS 15 or later (Virtualization.framework).
    Linux: the host's KVM module must allow nesting.
    """
    if host_os() == "macos":
        chip = subprocess.run(
            ["sysctl", "-n", "machdep.cpu.brand_string"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        major = int((platform_mac_version() or "0").split(".")[0] or 0)
        generation = re.search(r"Apple M(\d+)", chip)
        if generation is None:
            return False, f"not an Apple Silicon chip ({chip or 'unknown'})"
        if int(generation.group(1)) < 3:
            return False, f"{chip} cannot run nested VMs; Apple M3 or later is needed"
        if major < 15:
            return False, f"macOS {major} is too old; macOS 15 or later is needed"
        return True, f"{chip}, macOS {major}"
    if host_os() == "linux":
        for module in ("kvm_intel", "kvm_amd"):
            param = Path(f"/sys/module/{module}/parameters/nested")
            if param.is_file():
                value = param.read_text().strip()
                ok = value in ("Y", "1")
                return ok, f"{module} nested={value}"
        return False, "no KVM module with nesting found"
    return False, f"{host_os()} has no nested virtualization for the engine"


def platform_mac_version() -> str:
    import platform

    return platform.mac_ver()[0]


def default_resources() -> Resources:
    cpus = max(2, min(4, (os.cpu_count() or 4) // 2))
    return Resources(cpus=cpus, memory_gb=6, disk_gb=40)


def fits(lima_home: Path) -> bool:
    """Whether every socket Lima makes under this home has a path short enough."""
    return len(os.fsencode(f"{lima_home}{LONGEST_SOCKET}")) <= MAX_SOCKET_PATH


def default_lima_home() -> Path:
    """Lima's home for the engine: a short folder in the user's home.

    An engine set up before the move, in the data folder, keeps working where it is.
    """
    earlier = data_dir() / "lima-home"
    if (earlier / INSTANCE).is_dir() and fits(earlier):
        return earlier
    return engine_vm_dir()


class LimaEngine:
    name = "lima"

    def __init__(self, root: Path | None = None) -> None:
        self.root = root or data_dir()
        self.lima_home = self.root / "lima-home" if root is not None else default_lima_home()
        self.lima_dir = self.root / "lima" / pins.LIMA_VERSION
        self.config_path = self.root / "engine.lima.yaml"
        self.microvm = False
        # The engine's own VM. A second, short-lived one is made only to prepare an export
        # (engine/prepared.py).
        self.instance = INSTANCE

    # -- paths -----------------------------------------------------------------

    @property
    def limactl(self) -> Path:
        return self.lima_dir / "bin" / "limactl"

    @property
    def instance_dir(self) -> Path:
        return self.lima_home / self.instance

    @property
    def socket_path(self) -> Path:
        return self.instance_dir / "sock" / "docker.sock"

    # -- Lima itself -----------------------------------------------------------

    def ensure_lima(self, on_step: StepFn = None) -> None:
        if self.limactl.is_file():
            return
        key = (host_os(), host_arch())
        if key not in pins.LIMA_ARCHIVES:
            raise MirrorError(
                "The lima engine does not support this host.",
                f"No pinned Lima build for {key[0]} on {key[1]}.",
                "Use a supported host; see docs/platforms.md.",
            )
        name, sha256 = pins.LIMA_ARCHIVES[key]
        downloads = self.root / "downloads"
        make_dir(downloads, owner_only=True)
        archive = downloads / name
        obtain(pins.lima_url(name), sha256, archive, f"Lima {pins.LIMA_VERSION}", on_step)
        make_dir(self.lima_dir, owner_only=True)
        with tarfile.open(archive) as tar:
            tar.extractall(self.lima_dir, filter="data")
        self.limactl.chmod(0o700)

    def ensure_guest_image(self, on_step: StepFn = None) -> Path:
        """The engine's Linux image, on this computer and checked. The mirror downloads it
        itself, as it does Lima, so one a person fetched by hand serves as well."""
        guest_arch: pins.GuestArch = "aarch64" if host_arch() == "arm64" else "x86_64"
        url, digest = pins.GUEST_IMAGES[guest_arch]
        downloads = self.root / "downloads"
        make_dir(downloads, owner_only=True)
        image = downloads / url.rsplit("/", 1)[-1]
        obtain(
            url, digest.removeprefix("sha256:"), image, f"{pins.GUEST_OS} for the engine", on_step
        )
        return image

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["LIMA_HOME"] = str(self.lima_home)
        return env

    def _limactl(
        self, *args: str, timeout: float | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(self.limactl), *args],
            env=self._env(),
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )

    def _instance(self) -> dict[str, Any] | None:
        if not self.limactl.is_file():
            return None
        done = self._limactl("list", "--json")
        for line in done.stdout.splitlines():
            if not line.strip():
                continue
            data: dict[str, Any] = json.loads(line)
            if data.get("name") == self.instance:
                return data
        return None

    # -- the Engine protocol ---------------------------------------------------

    def setup(
        self, resources: Resources, on_step: StepFn = None, microvm: bool = False
    ) -> EngineStatus:
        if not fits(self.lima_home):
            raise MirrorError(
                "The engine's folder has too long a path for the VM's sockets.",
                f"Lima makes sockets under {self.lima_home}, and a socket path must be at "
                f"most {MAX_SOCKET_PATH} bytes.",
                "Run the mirror as a user whose home folder has a shorter path, and report it "
                "(docs/platforms.md).",
            )
        make_dir(self.root, owner_only=True)
        make_dir(self.lima_home, owner_only=True)
        self.ensure_lima(on_step)
        vm_type = "vz" if host_os() == "macos" else "qemu"
        guest_arch: pins.GuestArch = "aarch64" if host_arch() == "arm64" else "x86_64"
        if microvm:
            supported, why = nested_virtualization()
            if not supported:
                raise MirrorError(
                    "This host cannot run microVM agents.",
                    f"Firecracker needs nested virtualization in the engine: {why}.",
                    "Run mirror engine setup without --microvm; agents run as hardened "
                    "containers in the engine VM (decision 0010).",
                )
        image = None if self._instance() is not None else self.ensure_guest_image(on_step)
        write_text(
            self.config_path,
            render_config(resources, guest_arch, vm_type, nested=microvm, image=image),
            owner_only=True,
        )
        done = self._limactl("validate", str(self.config_path))
        if done.returncode != 0:
            raise MirrorError(
                "The engine configuration is not valid.",
                done.stderr.strip(),
                "Report this as a bug.",
            )
        inst = self._instance()
        if inst is not None and microvm and not inst.get("config", {}).get("nestedVirtualization"):
            _note(on_step, "Turning on nested virtualization (the engine restarts)")
            self._limactl("stop", self.instance, timeout=300)
            done = self._limactl(
                "edit", self.instance, "--set", ".nestedVirtualization = true", "--tty=false"
            )
            if done.returncode != 0:
                raise _start_error(done)
        self.microvm = microvm
        if inst is None:
            _note(on_step, "Creating the engine VM (first run downloads Ubuntu and packages)")
            done = self._limactl(
                "start",
                f"--name={self.instance}",
                "--tty=false",
                "--timeout=30m",
                str(self.config_path),
                timeout=2400,
            )
            if done.returncode != 0:
                raise self._provision_error(_tail(done))
        return self.start(on_step)

    def start(self, on_step: StepFn = None) -> EngineStatus:
        inst = self._instance()
        if inst is None:
            raise MirrorError(
                "No engine on this machine.",
                "The engine VM has not been created.",
                "Run: mirror engine setup",
            )
        if inst.get("status") != "Running":
            _note(on_step, "Starting the engine")
            done = self._limactl(
                "start", self.instance, "--tty=false", "--timeout=15m", timeout=1200
            )
            if done.returncode != 0 and not self._is_up():
                raise self._provision_error(_tail(done))
            # The VM is up but the provisioning saved when it was created failed again.
            # This version's is applied next: it may succeed where that one could not (a
            # company root set since).
        self._restrict_socket()
        self._reprovision_if_changed(on_step)
        return self.status()

    def _is_up(self) -> bool:
        """The VM runs and answers, whatever its provisioning did."""
        inst = self._instance()
        if inst is None or inst.get("status") != "Running":
            return False
        try:
            return self.shell("true", timeout=30).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def provision_script(self) -> str:
        script = (
            files("mirrordimensions.engine.provision").joinpath("provision.sh").read_text("utf-8")
        )
        user = self.shell("id", "-un").stdout.strip()
        script = outbound.for_engine(script.replace("__ENGINE_USER__", user))
        if self.microvm or self.has_microvm():
            script += "\n" + microvm_script()
        return script

    def host_address(self) -> str:
        """Where the guest reaches the host's loopback: Lima's user-mode network's host."""
        return "192.168.5.2"

    def has_microvm(self) -> bool:
        """Whether the microVM runtime has been installed in this engine."""
        return self.shell("test", "-f", "/var/lib/engine/microvm").returncode == 0

    def _reprovision_if_changed(self, on_step: StepFn = None) -> None:
        """Re-apply provisioning unless this version's script was applied since the engine
        last booted. Lima re-runs the provisioning saved when the engine was created at
        every boot, which can be older than this version's, so the marker lives in /run
        (cleared at boot) and the first use after a boot always re-applies."""
        script = self.provision_script()
        wanted = hashlib.sha256(script.encode()).hexdigest()
        have = self.shell("sudo", "cat", APPLIED_MARKER).stdout.strip()
        if have == wanted:
            return
        _note(on_step, "Updating the engine's configuration")
        done = subprocess.run(
            [
                str(self.limactl),
                "shell",
                "--workdir",
                "/",
                self.instance,
                "--",
                "sudo",
                "bash",
                "-s",
            ],
            input=script,
            env=self._env(),
            capture_output=True,
            text=True,
            check=False,
            timeout=1200,
        )
        if done.returncode != 0:
            raise self._provision_error(_tail(done))
        self.shell("sudo", "sh", "-c", f"mkdir -p /run/engine && echo {wanted} > {APPLIED_MARKER}")

    def stop(self) -> None:
        if self._instance() is not None:
            self._limactl("stop", self.instance, timeout=300)

    def destroy(self) -> None:
        if self._instance() is not None:
            self._limactl("delete", "--force", self.instance, timeout=300)
        for path in (self.lima_home, self.root / "lima", self.root / "downloads"):
            shutil.rmtree(path, ignore_errors=True)
        if self.lima_home == engine_vm_dir():
            with contextlib.suppress(OSError):  # ~/.mirrordimensions, when nothing else is in it
                self.lima_home.parent.rmdir()
        self.config_path.unlink(missing_ok=True)
        # Lima's download cache is shared with any Lima the user has; remove only the
        # entries for images the engine pinned.
        for entry in cache_entries():
            shutil.rmtree(entry, ignore_errors=True)

    def docker_endpoint(self) -> DockerEndpoint:
        return DockerEndpoint(url=f"unix://{self.socket_path}")

    def shell(self, *command: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
        """Run a command in the guest, for the host admin and the engine's own checks."""
        return self._limactl(
            "shell", "--workdir", "/", self.instance, "--", *command, timeout=timeout
        )

    def python(self, script: str, args: list[str], timeout: float = 180) -> str:
        """Run a Python script in the engine, sent on standard input; what it printed."""
        try:
            done = subprocess.run(
                [
                    str(self.limactl),
                    "shell",
                    "--workdir",
                    "/",
                    self.instance,
                    "--",
                    "python3",
                    "-",
                    *args,
                ],
                input=script,
                env=self._env(),
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        return done.stdout

    def _provision_error(self, tail: str) -> MirrorError:
        """Why the engine's own setup failed, as far as the engine can say: which step,
        and what its network let it reach."""
        try:
            stage = self.shell("cat", FAILED_MARKER, timeout=30).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            stage = ""
        findings = netcheck.from_engine(self.python) if stage in STAGES else []
        advice = netcheck.engine_advice(findings)
        ways = netcheck.ways_past(findings)
        if not advice:
            return MirrorError(
                "The engine did not finish setting itself up."
                if stage
                else "The engine VM did not start.",
                (f"The step that failed: {STAGES.get(stage, stage)}.\n" if stage else "")
                + (tail or "No output."),
                "Run mirror engine setup again; it carries on from where it stopped. The guest "
                "log: mirror engine shell, then sudo tail /var/log/cloud-init-output.log",
            )
        return MirrorError(
            f"The engine could not download {STAGES[stage]}.",
            "\n".join(advice[: len(advice) - len(ways)]),
            "Any of these gets past it:\n  - " + "\n  - ".join(ways),
        )

    def update(self) -> UpdateOutcome:
        """Install the guest's pending updates now, in the engine's own network namespace
        (never a container's). The caller makes sure the sandbox is down."""
        done = self.shell("sudo", "sh", "-c", UPDATE_SCRIPT, timeout=1800)
        if done.returncode != 0:
            raise MirrorError(
                "The engine's update did not finish.",
                (done.stderr or done.stdout).strip()[-400:],
                "Check the engine can reach its package mirrors, then run it again.",
            )
        lines = [line.strip() for line in done.stdout.splitlines() if line.strip()]
        return UpdateOutcome(
            upgraded=[line for line in lines if line != "REBOOT"],
            reboot_required="REBOOT" in lines,
            kernel=self._versions().get("kernel", ""),
        )

    def set_egress_allow(self, entries: list[EgressEntry]) -> None:
        # The firewall must be this version's before anything is opened in it (mirror up),
        # however the engine was booted.
        self._reprovision_if_changed()
        for command in egress_allow_commands(entries):
            done = self.shell("sudo", *command, timeout=60)
            if done.returncode != 0:
                raise MirrorError(
                    "The engine's firewall refused the model routes.",
                    (done.stderr or done.stdout).strip()[-300:],
                    "Run: mirror engine setup (it reinstalls the firewall), then try again.",
                )

    def set_model_fronts(self, front: ModelFront | None) -> None:
        done = self.shell("sudo", "sh", "-c", model_front_script(front), timeout=60)
        if done.returncode != 0:
            raise MirrorError(
                "The engine refused the model hosts' routes.",
                (done.stderr or done.stdout).strip()[-300:],
                "Run: mirror engine setup, then mirror up again.",
            )

    def set_lan_seal(self, seal: LanSeal | None) -> None:
        done = self.shell("sudo", "sh", "-c", lan_seal_script(seal), timeout=60)
        if done.returncode != 0:
            raise MirrorError(
                "The engine refused the rule that keeps workstations apart.",
                (done.stderr or done.stdout).strip()[-300:],
                "Run: mirror engine setup, then mirror up again.",
            )

    def clock_offset(self) -> float:
        """Guest clock minus host clock, in seconds, corrected for half the round trip."""
        before = time.time()
        done = self.shell("date", "+%s.%N", timeout=30)
        after = time.time()
        guest = float(done.stdout.strip())
        return guest - (before + after) / 2

    def status(self) -> EngineStatus:
        inst = self._instance()
        if inst is None:
            return EngineStatus(driver=self.name, state="absent")
        state = "running" if inst.get("status") == "Running" else "stopped"
        resources = Resources(
            cpus=int(inst.get("cpus", 0)),
            memory_gb=int(inst.get("memory", 0)) // 2**30,
            disk_gb=int(inst.get("disk", 0)) // 2**30,
        )
        arch = "arm64" if inst.get("arch") == "aarch64" else "x64"
        status = EngineStatus(
            driver=self.name, state=state, arch=arch, boundary="dedicated-vm", resources=resources
        )
        if state == "running":
            status.versions = self._versions()
            status.clock_offset_s = round(self.clock_offset(), 3)
        status.versions["lima"] = pins.LIMA_VERSION
        return status

    # -- helpers ---------------------------------------------------------------

    def _versions(self) -> dict[str, str]:
        return parse_versions(self.shell("sh", "-c", VERSIONS_SCRIPT).stdout)

    def _restrict_socket(self) -> None:
        sock_dir = self.socket_path.parent
        if sock_dir.is_dir():
            set_owner_only(sock_dir)
        if self.socket_path.exists():
            self.socket_path.chmod(0o600)


def lima_cache_dir() -> Path:
    """Where Lima caches downloads: Go's os.UserCacheDir() joined with "lima"."""
    if host_os() == "macos":
        return Path.home() / "Library" / "Caches" / "lima"
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "lima"


def cache_entries() -> list[Path]:
    """The cache entries for the pinned guest images (Lima keys them by SHA-256 of the URL)."""
    root = lima_cache_dir() / "download" / "by-url-sha256"
    return [
        root / hashlib.sha256(url.encode()).hexdigest() for url, _ in pins.GUEST_IMAGES.values()
    ]


def _tail(done: subprocess.CompletedProcess[str]) -> str:
    return "\n".join((done.stderr or done.stdout).strip().splitlines()[-5:])


def _start_error(done: subprocess.CompletedProcess[str]) -> MirrorError:
    tail = _tail(done)
    return MirrorError(
        "The engine VM did not start.",
        tail or f"limactl exited with code {done.returncode}.",
        "See the guest log: mirror engine shell, then sudo tail /var/log/cloud-init-output.log",
    )


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def by_hand(url: str, dest: Path) -> str:
    """How to get past a download this network will not allow."""
    return (
        "Any one of these gets past it:\n"
        "  - Run: mirror engine network. It says what this network blocks, and why.\n"
        "  - Move to a network without these limits (home Wi-Fi or a phone hotspot, with "
        "the VPN off) and run this again. It carries on from here.\n"
        f"  - Fetch the file yourself: open {url} in a browser, save it as {dest}, and run "
        "this again. The file is checked before it is used."
    )


def download(url: str, dest: Path) -> None:
    tmp = dest.with_suffix(dest.suffix + ".part")
    host = urlsplit(url).hostname or url
    request = urllib.request.Request(url, headers={"User-Agent": "mirrordimensions-engine-setup"})  # noqa: S310
    try:
        opened = urllib.request.urlopen(request, timeout=120, context=outbound_context())  # noqa: S310
        with opened as response, tmp.open("wb") as out:
            shutil.copyfileobj(response, out)
    except (OSError, http.client.HTTPException) as error:
        # URLError, a TLS failure and a timeout are all OSError.
        tmp.unlink(missing_ok=True)
        reason = getattr(error, "reason", None) or error
        raise MirrorError(
            f"Could not download {dest.name} from {host}.",
            f"{reason}. On a company network this usually means a proxy that must be used, "
            "certificates replaced by the company's own, or a blocked host.",
            by_hand(url, dest),
        ) from error
    tmp.replace(dest)


def obtain(
    url: str,
    sha256: str,
    dest: Path,
    what: str,
    on_step: StepFn = None,
    fetch: Callable[[str, Path], None] = download,
) -> bool:
    """Make sure a pinned file is at `dest`: one already there is used if it matches its
    checksum, whoever put it there. Returns whether it had to be downloaded."""
    fetched = False
    if not dest.is_file() or sha256_of(dest) != sha256:
        _note(on_step, f"Downloading {what}")
        fetch(url, dest)
        fetched = True
    actual = sha256_of(dest)
    if actual != sha256:
        dest.unlink(missing_ok=True)
        raise MirrorError(
            f"{dest.name} failed its checksum.",
            f"Expected {sha256}, got {actual}. The file is not the one this version pins: "
            "a download cut short, or something on the network rewrote it.",
            "Run this again. If it repeats on another network too, report it (see "
            "SECURITY.md).\n" + by_hand(url, dest),
        )
    return fetched
