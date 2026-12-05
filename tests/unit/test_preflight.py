# SPDX-License-Identifier: Apache-2.0
"""What a computer must offer before an engine is made on it, asked before any download."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from mirrordimensions.cli.app import app
from mirrordimensions.engine.base import Resources
from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos import preflight
from mirrordimensions.service import engine as service


def test_a_mac_that_cannot_run_virtual_machines_is_told_so() -> None:
    assert preflight.hypervisor_item("1\n").outcome == "ok"
    refused = preflight.hypervisor_item("0\n")
    assert refused.outcome == "fail" and "IT team" in refused.fix
    assert preflight.hypervisor_item(None).outcome == "warn"
    assert preflight.virtualization("host").outcome == "ok"


def test_linux_needs_kvm_it_may_open(tmp_path: Path) -> None:
    missing = preflight.kvm_item(tmp_path / "kvm", tmp_path / "no-cpuinfo")
    assert missing.outcome == "fail" and "--driver host" not in missing.fix
    assert "firmware" in missing.fix
    # A rented server is itself a virtual machine: the firmware is not the owner's to change.
    cpuinfo = tmp_path / "cpuinfo"
    cpuinfo.write_text("processor\t: 0\nflags\t\t: fpu vme hypervisor lahf_lm\n", encoding="utf-8")
    rented = preflight.kvm_item(tmp_path / "kvm", cpuinfo)
    assert rented.outcome == "fail" and "nested virtualization" in rented.fix
    assert "running-on-a-server.md" in rented.fix and "--driver host" not in rented.fix
    cpuinfo.write_text("flags\t\t: fpu vme lahf_lm\nmodel name: hypervisor\n", encoding="utf-8")
    assert "firmware" in preflight.kvm_item(tmp_path / "kvm", cpuinfo).fix
    device = tmp_path / "kvm"
    device.write_bytes(b"")
    assert preflight.kvm_item(device).outcome == "ok"


def test_rosetta_missing_is_a_warning_with_the_command() -> None:
    assert preflight.rosetta_item(True).outcome == "ok"
    missing = preflight.rosetta_item(False)
    assert missing.outcome == "warn" and "softwareupdate --install-rosetta" in missing.fix


def test_disk_is_judged_against_what_the_engine_needs(tmp_path: Path) -> None:
    assert preflight.disk_item(5, 40, tmp_path).outcome == "fail"
    tight = preflight.disk_item(20, 40, tmp_path)
    assert tight.outcome == "warn" and "40 GB" in tight.detail
    assert preflight.disk_item(20, 15, tmp_path).outcome == "ok"
    assert preflight.disk_item(200, 40, tmp_path).outcome == "ok"
    # A folder that does not exist yet is measured at the nearest one that does.
    real = preflight.disk(tmp_path / "not" / "made" / "yet", 40)
    assert str(tmp_path) in real.detail


def test_memory_is_judged_against_the_engine_s_share() -> None:
    assert preflight.memory_item(None, 6) is None
    short = preflight.memory_item(6, 6)
    assert short is not None and short.outcome == "fail" and "--memory" in short.fix
    tight = preflight.memory_item(8, 6)
    assert tight is not None and tight.outcome == "warn"
    fine = preflight.memory_item(16, 6)
    assert fine is not None and fine.outcome == "ok"


def test_a_company_network_client_is_named_not_blamed() -> None:
    names = [
        "/usr/sbin/cfprefsd",
        "/Applications/Zscaler/Zscaler.app/Contents/PlugIns/ZscalerTunnel",
        "/Library/Application Support/Zscaler/zstunnel",
        "/opt/cisco/secureclient/bin/vpnagentd",
        "Finder",
    ]
    found = preflight.network_clients(names)
    assert found == ["Cisco Secure Client", "Zscaler"]
    item = preflight.network_client_item(found)
    assert item.outcome == "note" and "mirror engine network" in item.fix
    assert item.name == "A company network client is running"
    assert item.detail.startswith("Cisco Secure Client, Zscaler: it may")
    assert preflight.network_client_item([]).outcome == "ok"
    assert preflight.network_clients(["Finder", "bash"]) == []


def test_this_computer_answers_every_check() -> None:
    report = service.preflight(Resources(cpus=2, memory_gb=4, disk_gb=20))
    names = [item.name for item in report.items]
    assert "Virtual machines are allowed" in names and "Enough free disk" in names
    assert all(item.outcome in ("ok", "note", "warn", "fail") for item in report.items)


def _items(*outcomes: str) -> service.PreflightReport:
    made = [
        preflight.Item(name=f"Check {n}", outcome=o, detail=f"detail {n}", fix=f"fix {n}")  # type: ignore[arg-type]
        for n, o in enumerate(outcomes)
    ]
    return service.PreflightReport(items=made)


def test_a_first_setup_stops_before_downloading_when_the_computer_cannot_hold_an_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Absent:
        name = "lima"

        def status(self) -> SimpleNamespace:
            return SimpleNamespace(state="absent")

        def setup(self, *_args: object, **_kwargs: object) -> None:
            raise AssertionError("setup must not start")

    monkeypatch.setattr(service, "get_engine", lambda _driver=None: Absent())
    monkeypatch.setattr(service, "preflight", lambda _r=None, _d=None: _items("ok", "fail", "warn"))
    with pytest.raises(MirrorError) as caught:
        service.setup_engine()
    assert caught.value.what == "This computer cannot hold an engine yet."
    assert "Check 1: detail 1." in caught.value.why and "Check 2" not in caught.value.why
    assert "fix 1" in caught.value.fix and "mirror engine preflight" in caught.value.fix


def test_warnings_are_said_and_setup_goes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    said: list[str] = []
    monkeypatch.setattr(service, "preflight", lambda _r=None, _d=None: _items("ok", "warn", "note"))
    service._preflight_or_stop(None, None, said.append)  # pyright: ignore[reportPrivateUsage]
    assert said == ["warn  Check 1: detail 1. fix 1", "note  Check 2: detail 2. fix 2"]


def test_the_command_lists_each_check_and_fails_when_one_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = CliRunner()
    monkeypatch.setattr(service, "preflight", lambda **_kw: _items("ok", "note"))
    fine = run.invoke(app, ["--no-color", "engine", "preflight"])
    assert fine.exit_code == 0 and "can hold an engine" in fine.output
    assert "Check 1: detail 1" in fine.output and "fix 1" in fine.output
    monkeypatch.setattr(service, "preflight", lambda **_kw: _items("ok", "fail"))
    stopped = run.invoke(app, ["--no-color", "engine", "preflight"])
    assert stopped.exit_code == 1 and "Setup would stop" in stopped.output
    assert run.invoke(app, ["engine", "preflight", "--driver", "vmware"]).exit_code != 0
