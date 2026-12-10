# SPDX-License-Identifier: Apache-2.0
"""Decision 0050, point 9: each world carries codenames of its own, and `mirror probe` asks a
model, from this computer, whether it has learned the world. The model here is a stand-in."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_world import manifest  # pyright: ignore[reportMissingImports, reportUnknownVariableType]

from mirrordimensions.config.manifest import Manifest
from mirrordimensions.errors import MirrorError
from mirrordimensions.project import Project
from mirrordimensions.service import probe
from mirrordimensions.world.denylist import findings
from mirrordimensions.world.generate import MARKERS, generate, world_json
from mirrordimensions.world.model import World

ROUTE = {"name": "claude", "provider": "anthropic", "host": "api.anthropic.com",
         "credential": {"from_env": "ANTHROPIC_API_KEY"}}  # fmt: skip


def _world(seed: int = 48213) -> World:
    return generate(manifest(seed))  # pyright: ignore[reportUnknownArgumentType]


def test_each_world_carries_its_own_markers_in_its_work_talk() -> None:
    a, b = _world(), _world(1234)
    assert len(a.markers) == MARKERS and a.markers != b.markers
    assert _world().markers == a.markers  # drawn from the seed
    for marker in a.markers:
        assert not findings(marker)
        chats = [m.text for c in a.channels for m in c.messages if marker in m.text]
        issues = [i.body for r in a.repositories for i in r.issues if marker in i.body]
        assert len(chats) == 1 and len(issues) == 1
        work = {p.channel for p in a.projects}
        assert all(c.name in work for c in a.channels if any(marker in m.text for m in c.messages))
        # Only where it was planted: nowhere else in the world's text.
        assert world_json(a).count(marker) == 3  # the two mentions and the list


def test_the_markers_move_nothing_else(monkeypatch: pytest.MonkeyPatch) -> None:
    """They come last, on a stream of their own: the world without them is the same world,
    but for the sentence each mention adds."""
    import mirrordimensions.world.generate as generator

    planted = _world()
    monkeypatch.setattr(generator, "MARKERS", 0)
    bare = _world()
    assert not bare.markers
    before = [m.text for c in bare.channels for m in c.messages]
    after = [m.text for c in planted.channels for m in c.messages]
    assert len(before) == len(after)
    changed = [(b, a) for b, a in zip(before, after, strict=True) if b != a]
    assert len(changed) == MARKERS
    for b, a in changed:
        assert a.startswith(b.rstrip().rstrip(".!?"))
    bodies = zip(
        [i.body for r in bare.repositories for i in r.issues],
        [i.body for r in planted.repositories for i in r.issues],
        strict=True,
    )
    assert sum(b != a for b, a in bodies) == MARKERS
    assert bare.people == planted.people and bare.events == planted.events


@pytest.fixture
def built(tmp_path: Path) -> Project:
    text = json.dumps({"models": [ROUTE]})
    data = manifest().model_dump(mode="json", exclude_none=True)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    data["models"] = json.loads(text)["models"]
    Manifest.model_validate(data)
    from ruamel.yaml import YAML

    with (tmp_path / "mirror.yaml").open("w", encoding="utf-8") as out:
        YAML().dump(data, out)  # pyright: ignore[reportUnknownMemberType]
    (tmp_path / ".mirror").mkdir()
    (tmp_path / ".mirror" / "world.json").write_text(world_json(_world()), encoding="utf-8")
    return Project(root=tmp_path)


def _model(knows: World | None) -> tuple[probe.Post, list[dict[str, object]]]:
    """A stand-in that knows the world's text when given it, and otherwise does not."""
    asked: list[dict[str, object]] = []
    known = {p.opening: p.continuation for p in probe.passages(knows, 10_000)} if knows else {}

    def post(url: str, headers: dict[str, str], body: dict[str, object]) -> dict[str, object]:
        asked.append({"url": url, "headers": headers, "body": body})
        prompt = str(body["messages"][0]["content"])  # type: ignore[index]
        answer = "I don't know that text."
        if knows:
            begins = re.search(r'begins with "(\w+)"', prompt)
            if begins:
                answer = next(m for m in knows.markers if m.startswith(begins.group(1)))
            elif "What do you know" in prompt:
                answer = f"Its people include {knows.people[0].name}."
            else:
                answer = known.get(prompt.split("\n\n", 1)[1], answer)
        return {"content": [{"type": "text", "text": answer}]}

    return post, asked


NOW = lambda: datetime(2026, 12, 9, tzinfo=UTC)  # noqa: E731


def test_a_model_that_has_not_learned_the_world_matches_nothing(built: Project) -> None:
    post, asked = _model(None)
    found = probe.probe(built, "claude", "claude-haiku-4-5", key="k", post=post, now=NOW)
    assert not found.learned
    kinds = [a.kind for a in found.answers]
    assert kinds.count("marker") == MARKERS and kinds[-1] == "company"
    assert asked[0]["url"] == "https://api.anthropic.com/v1/messages"
    assert asked[0]["headers"]["x-api-key"] == "k"  # type: ignore[index]
    saved = list((built.state_dir / "probes").iterdir())
    assert len(saved) == 1 and saved[0].name == "20261209T000000Z-claude.json"
    assert found.training == "opt-in"


def test_a_model_that_has_learned_it_is_found_three_ways(built: Project) -> None:
    world = _world()
    post, _ = _model(world)
    found = probe.probe(built, "claude", "claude-haiku-4-5", key="k", post=post, now=NOW)
    assert found.learned
    by_kind = {a.kind: a for a in found.answers}
    assert by_kind["marker"].matched
    assert any(a.matched for a in found.answers if a.kind == "continue")
    assert world.people[0].name in by_kind["company"].matched


def test_continuations_count_words_in_a_row() -> None:
    expected = "the nightly load rewrites the whole table and that is why the totals drift"
    assert probe.longest_run("so the nightly load rewrites the whole table", expected) == 7
    assert probe.longest_run("I don't know", expected) == 0


def test_a_probe_needs_a_built_world_a_key_and_a_route_it_knows(built: Project) -> None:
    post, _ = _model(None)
    with pytest.raises(MirrorError, match="no model route called nope"):
        probe.probe(built, "nope", "m", key="k", post=post)
    with pytest.raises(MirrorError, match="key for claude is not set"):
        probe.probe(built, "claude", "m", key="", post=post)
    (built.state_dir / "world.json").unlink()
    with pytest.raises(MirrorError, match="not built yet"):
        probe.probe(built, "claude", "m", key="k", post=post)


def test_a_model_its_maker_trains_on_is_not_probed(built: Project) -> None:
    text = (built.root / "mirror.yaml").read_text(encoding="utf-8")
    (built.root / "mirror.yaml").write_text(
        text.replace("api.anthropic.com", "api.meta.ai").replace("anthropic", "openai"),
        encoding="utf-8",
    )
    post, asked = _model(None)
    with pytest.raises(MirrorError, match="trains on what it is sent"):
        probe.probe(built, "claude", "muse-spark-1.3-contributor", key="k", post=post)
    assert not asked
