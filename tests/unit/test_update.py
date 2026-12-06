# SPDX-License-Identifier: Apache-2.0
"""`mirror update`: the newest release installed with the install script's checks, and a
report of what on this computer still runs the code from before."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from mirrordimensions.cli.app import app
from mirrordimensions.errors import MirrorError
from mirrordimensions.network import sandbox
from mirrordimensions.service import update as svc


def test_versions_are_compared_by_their_numbers() -> None:
    assert svc.newer("1.0.10", "1.0.9") and svc.newer("v1.1.0", "1.0.99")
    assert not svc.newer("1.0.0", "1.0.0") and not svc.newer("0.9.0", "1.0.0")


def test_a_worlds_containers_say_which_version_started_them() -> None:
    assert sandbox.VERSION_LABEL != sandbox.LABEL
    assert sandbox.VERSION_LABEL.startswith("com.mirrordimensions.")


class _Release:
    """A release's files, served to the update's downloads from a folder."""

    def __init__(self, folder: Path, version: str, *, changed: bool = False) -> None:
        self.folder = folder
        wheel = f"mirrordimensions-{version}-py3-none-any.whl"
        (folder / wheel).write_bytes(b"the package")
        (folder / "constraints.txt").write_text("typer==1.0\n", encoding="utf-8")
        sums = "".join(
            f"{hashlib.sha256((folder / n).read_bytes()).hexdigest()}  {n}\n"
            for n in (wheel, "constraints.txt")
        )
        (folder / "SHA256SUMS").write_text(sums, encoding="utf-8")
        if changed:
            (folder / wheel).write_bytes(b"not the package")

    def fetch(self, url: str, dest: Path) -> None:
        dest.write_bytes((self.folder / url.rsplit("/", 1)[1]).read_bytes())


def _stub(monkeypatch: pytest.MonkeyPatch, release: _Release, ran: list[list[str]]) -> None:
    monkeypatch.setattr(svc, "download", release.fetch)
    monkeypatch.setattr(
        svc,
        "obtain",
        lambda url, sha, dest, what, on_step=None: svc_obtain(url, sha, dest, what, release.fetch),
    )

    def run(words: list[str], **_: Any) -> Any:
        ran.append(words)
        out = "  --constraints\n  --native-tls\n" if "--help" in words else ""
        return type("Done", (), {"returncode": 0, "stdout": out, "stderr": ""})()

    monkeypatch.setattr(svc.subprocess, "run", run)


def svc_obtain(url: str, sha: str, dest: Path, what: str, fetch: Any) -> bool:
    from mirrordimensions.engine.lima import obtain

    return obtain(url, sha, dest, what, None, fetch)


def test_the_new_release_is_checked_and_installed_with_its_versions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[list[str]] = []
    _stub(monkeypatch, _Release(tmp_path, "1.1.0"), ran)
    svc.replace_command("1.1.0", "/usr/bin/uv")
    install = ran[-1]
    assert install[:4] == ["/usr/bin/uv", "tool", "install", "--force"]
    assert install[4].endswith("mirrordimensions-1.1.0-py3-none-any.whl")
    assert "--constraints" in install and install[-1] == "--native-tls"


def test_a_package_that_does_not_match_its_checksum_is_not_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[list[str]] = []
    _stub(monkeypatch, _Release(tmp_path, "1.1.0", changed=True), ran)
    with pytest.raises(MirrorError, match="failed its checksum"):
        svc.replace_command("1.1.0", "/usr/bin/uv")
    assert not [words for words in ran if "--force" in words]  # nothing was installed


def _report(
    monkeypatch: pytest.MonkeyPatch,
    how: str,
    version: str = "1.0.0",
    replaceable: bool = True,
    **kwargs: Any,
) -> tuple[svc.UpdateReport, list[str]]:
    replaced: list[str] = []
    # Stated, not read from the computer the test runs on: Windows cannot replace itself.
    monkeypatch.setattr(svc, "replaces_running_programs", lambda: replaceable)
    monkeypatch.setattr(svc, "find_uv", lambda: "/usr/bin/uv")
    monkeypatch.setattr(
        svc,
        "installed",
        lambda uv=None: svc.Installed(version=version, how=how, where="/src"),  # type: ignore[arg-type]
    )
    monkeypatch.setattr(svc, "newest_release", lambda: "1.1.0")
    monkeypatch.setattr(svc, "replace_command", lambda v, uv, on_step=None: replaced.append(v))
    monkeypatch.setattr(svc, "follow_ups", lambda project, target, today=None: [])
    return svc.update(None, **kwargs), replaced


def test_only_a_copy_the_install_script_put_here_is_replaced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report, replaced = _report(monkeypatch, "release")
    assert report.updated and replaced == ["1.1.0"] and not report.note
    report, replaced = _report(monkeypatch, "release", check_only=True)
    assert not report.updated and replaced == [] and report.newest == "1.1.0"
    report, replaced = _report(monkeypatch, "source")
    assert (
        not report.updated
        and replaced == []
        and "git pull" in report.note
        and "/src" in report.note
    )
    report, replaced = _report(monkeypatch, "other")
    assert not report.updated and replaced == [] and "install.sh" in report.note
    report, replaced = _report(monkeypatch, "release", version="1.1.0")
    assert not report.updated and replaced == [] and not report.note  # already the newest
    report, replaced = _report(monkeypatch, "release", replaceable=False)
    assert not report.updated and replaced == [] and "install.ps1" in report.note


class _Engine:
    def __init__(self, state: str, labels: dict[str, str], updated: str = "") -> None:
        self.state, self.labels, self.updated = state, labels, updated

    def status(self) -> Any:
        versions = {"updated": self.updated} if self.updated else {}
        return type("Status", (), {"state": self.state, "versions": versions})()

    def docker_endpoint(self) -> Any:
        return self.labels


def _engine(monkeypatch: pytest.MonkeyPatch, engine: _Engine) -> None:
    monkeypatch.setattr("mirrordimensions.engine.registry.get_engine", lambda: engine)
    monkeypatch.setattr(
        "mirrordimensions.engine.docker_api.Docker",
        lambda labels: type("D", (), {"labels": lambda self, name: labels})(),
    )


def test_a_sealed_network_started_by_older_code_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    today = datetime(2026, 12, 6, tzinfo=UTC)
    old = {sandbox.LABEL: "northfield", sandbox.VERSION_LABEL: "1.0.0"}
    _engine(monkeypatch, _Engine("running", old))
    (step,) = svc.follow_ups(None, "1.1.0", today)
    assert "northfield" in step.what and "version 1.0.0" in step.what and "mirror up" in step.run
    assert svc.follow_ups(None, "1.0.0", today) == []  # started by this version: nothing to do
    # A network started before containers carried their version is older by definition.
    _engine(monkeypatch, _Engine("running", {sandbox.LABEL: "northfield"}))
    assert "an earlier version" in svc.follow_ups(None, "1.1.0", today)[0].what
    # A stopped engine runs nothing, and is not started to look.
    _engine(monkeypatch, _Engine("stopped", old))
    assert svc.follow_ups(None, "1.1.0", today) == []
    _engine(monkeypatch, _Engine("running", {}))  # no sealed network is up
    assert svc.follow_ups(None, "1.1.0", today) == []


def test_the_command_says_what_it_did_and_what_is_left(monkeypatch: pytest.MonkeyPatch) -> None:
    step = svc.Step(what="The sealed network of northfield is running.", run="mirror up", where="x")
    monkeypatch.setattr(
        svc,
        "update",
        lambda project, check_only=False, on_step=None: svc.UpdateReport(
            installed=svc.Installed(version="1.0.0", how="release"),
            newest="1.1.0",
            updated=not check_only,
            steps=[step],
        ),
    )
    done = CliRunner().invoke(app, ["update"])
    assert done.exit_code == 0 and "Updated from 1.0.0 to 1.1.0" in done.output
    assert "Still running the code from before" in done.output and "Run: mirror up" in done.output
    looked = CliRunner().invoke(app, ["update", "--check"])
    assert "Release 1.1.0 is out; this is 1.0.0. Run: mirror update" in looked.output
    as_json = CliRunner().invoke(app, ["--json", "update", "--check"])
    assert '"newest": "1.1.0"' in as_json.output and '"updated": false' in as_json.output
