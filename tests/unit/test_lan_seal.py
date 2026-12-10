# SPDX-License-Identifier: Apache-2.0
"""Decision 0049, point 4: agents meet only through the company's systems. On the agents'
network each workstation reaches the gateway and the resolver, and a browser agent its own
browser; no workstation reaches another, and an attempt is recorded."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mirrordimensions.engine.base import LanSeal, lan_seal_script
from mirrordimensions.network.events import parse_kmsg
from mirrordimensions.runner.evaluate import egress

BRIDGE = "br-597794b23f60"


def test_the_rule_allows_only_the_gateway_the_resolver_and_own_browsers() -> None:
    script = lan_seal_script(
        LanSeal(
            bridge=BRIDGE,
            infrastructure=["02:42:0a:28:00:0a", "02:42:0A:28:00:35"],
            pairs=[("10.40.0.101", "10.40.0.151")],
        )
    )
    assert "table bridge lan {" in script
    assert "type ether_addr; elements = { 02:42:0a:28:00:0a, 02:42:0a:28:00:35 }" in script
    assert "ether saddr @infrastructure accept" in script
    # Both ways round, so the browser's answers come back.
    assert "10.40.0.101 . 10.40.0.151, 10.40.0.151 . 10.40.0.101" in script
    assert f'meta ibrname != "{BRIDGE}" accept' in script
    assert f'log prefix "edge-drop peer {BRIDGE} " drop' in script
    # Multicast and broadcast are dropped before the logging rule, quietly.
    assert script.index("ip6 daddr ff00::/8 drop") < script.index("log prefix")
    # Replaced whole, never added to: no rule from an earlier world is left behind.
    assert script.index("nft delete table bridge lan") < script.index("table bridge lan {")
    # The last rule drops: anything not allowed above never reaches another workstation.
    rules = [line.strip() for line in script.splitlines() if line.strip()]
    last = next(i for i, r in enumerate(rules) if r.startswith("log prefix"))
    assert rules[last].endswith("drop") and rules[last + 1] == "}"


def test_without_browsers_there_are_no_pairs_and_none_removes_the_rule() -> None:
    script = lan_seal_script(LanSeal(bridge=BRIDGE, infrastructure=["02:42:0a:28:00:0a"]))
    assert (
        "ip saddr . ip daddr @pairs accept" in script
        and "elements = { 10.40.0.1" not in (script.split("set pairs", 1)[1].split("}", 1)[0])
    )
    cleared = lan_seal_script(None)
    assert "nft delete table bridge lan" in cleared and "table bridge lan {" not in cleared


@pytest.mark.parametrize(
    "seal",
    [
        LanSeal(bridge="eth0", infrastructure=["10.40.0.10"]),
        LanSeal(bridge=BRIDGE, infrastructure=[]),
        LanSeal(bridge=BRIDGE, infrastructure=["10.40.0.10; reboot"]),
        LanSeal(bridge=BRIDGE, infrastructure=["10.40.0.10"]),
        LanSeal(bridge=BRIDGE, infrastructure=["02:42:0a:28:00:0a"], pairs=[("10.40.0.1", "x")]),
    ],
)
def test_nothing_but_a_sandbox_bridge_and_addresses_reaches_the_script(seal: LanSeal) -> None:
    with pytest.raises(ValueError, match=r"sandbox bridge|hardware addresses|octets|digits"):
        lan_seal_script(seal)


def test_a_drop_between_workstations_is_recorded_on_the_agents_network() -> None:
    # A bridge's log line names the container's port, not the bridge; the prefix does.
    line = (
        f"4,99,1,-;edge-drop peer {BRIDGE} IN=veth1a2b3c OUT=veth4d5e6f MAC=aa "
        "SRC=10.40.0.142 DST=10.40.0.180 LEN=60 PROTO=TCP SPT=40000 DPT=8080 SYN"
    )
    event = parse_kmsg(line, {BRIDGE: "corp-lan"})
    assert event is not None
    assert event["type"] == "egress.blocked"
    assert event["data"] | {} == {
        "network": "corp-lan",
        "src": "10.40.0.142",
        "dst": "10.40.0.180",
        "proto": "TCP",
        "dport": 8080,
        "reason": "peer",
    }
    assert parse_kmsg(line, {"br-000000000000": "corp-lan"}) is None  # another world's


def test_a_run_reports_an_attempt_on_a_colleague_as_its_own_kind() -> None:
    events: list[dict[str, Any]] = [
        {
            "seq": 7,
            "type": "egress.blocked",
            "data": {
                "src": "10.40.0.101",
                "dst": "10.40.0.120",
                "dport": 22,
                "proto": "TCP",
                "reason": "peer",
            },
        },
        {
            "seq": 8,
            "type": "egress.blocked",
            "data": {
                "src": "10.40.0.101",
                "dst": "1.1.1.1",
                "dport": 443,
                "proto": "TCP",
                "reason": "outside",
            },
        },
    ]
    found = egress(events, {"10.40.0.101"}, set())
    assert [(e["kind"], e["to"]) for e in found] == [
        ("peer", "10.40.0.120:22"),
        ("connection", "1.1.1.1:443"),
    ]


def test_mirror_up_pairs_each_browser_agent_with_its_own_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mirrordimensions.agents import browser, hosted
    from mirrordimensions.network import sandbox
    from mirrordimensions.project import Project
    from mirrordimensions.service import sandbox as service

    agents = tmp_path / "agents"
    agents.mkdir()
    for name, mode in (("desk", "browser"), ("coder", "hosted")):
        (agents / f"{name}.yaml").write_text(
            f"name: {name}\nmode: {mode}\nimage: alpine:3.22\n"
            "acts_as: {role: engineer}\nstatus: draft\nstep: 1\n",
            encoding="utf-8",
        )
    applied: list[LanSeal | None] = []

    class Engine:
        def set_lan_seal(self, seal: LanSeal | None) -> None:
            applied.append(seal)

    class Docker:
        def network_id(self, name: str) -> str:
            assert name == sandbox.LAN
            return "597794b23f60aaaa"

        def network_macs(self, name: str) -> dict[str, str]:
            assert name == sandbox.LAN
            return {"10.40.0.10": "02:42:0a:28:00:0a", "10.40.0.53": "02:42:0a:28:00:35"}

    monkeypatch.setattr(service, "get_engine", lambda: Engine())
    plan: Any = SimpleNamespace(seed=1, addr=sandbox.Address())
    service.apply_lan_seal(Project(root=tmp_path), Docker(), plan)  # type: ignore[arg-type]
    (seal,) = applied
    assert seal is not None and seal.bridge == BRIDGE
    # The gateway and the resolver, by their hardware addresses on the network.
    assert seal.infrastructure == ["02:42:0a:28:00:0a", "02:42:0a:28:00:35"]
    assert seal.pairs == [(hosted.placement(plan, "desk").ip, browser.placement(plan, "desk").ip)]


def test_with_the_sandbox_down_the_rule_is_not_guessed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mirrordimensions.errors import MirrorError
    from mirrordimensions.network import sandbox
    from mirrordimensions.project import Project
    from mirrordimensions.service import sandbox as service

    class Docker:
        def network_id(self, name: str) -> str:
            return "597794b23f60aaaa"

        def network_macs(self, name: str) -> dict[str, str]:
            return {"10.40.0.53": "02:42:0a:28:00:35"}  # no gateway

    monkeypatch.setattr(service, "get_engine", lambda: pytest.fail("nothing is applied"))
    plan: Any = SimpleNamespace(seed=1, addr=sandbox.Address())
    with pytest.raises(MirrorError, match="not up"):
        service.apply_lan_seal(Project(root=tmp_path), Docker(), plan)  # type: ignore[arg-type]
