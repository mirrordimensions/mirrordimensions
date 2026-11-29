# SPDX-License-Identifier: Apache-2.0
"""The discriminator test (decision 0029, point 8): can a model tell a world from real pages.

Nothing here reaches the network or a model: the pages come from a stand-in fetch and the
judge is a function.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mirrordimensions.config.manifest import ModelRoute
from mirrordimensions.discriminator import model as judge
from mirrordimensions.discriminator import sources
from mirrordimensions.discriminator.excerpts import MAX, clean, excerpt, mask, window, world_pages
from mirrordimensions.discriminator.trial import Other, Tally, build, interval, read
from mirrordimensions.errors import MirrorError
from mirrordimensions.service import discriminate, load_project
from mirrordimensions.world.rng import Rng

PAGE = """---
title: On-call
---
# On-call at Sourcegraph

<!-- reviewed yearly -->
Read the [incident guide](https://handbook.sourcegraph.com/incidents) first, or write to
oncall@sourcegraph.com. {% include "note.html" %}

## Handover

Hand over on Monday. ![rota](rota.png) The outgoing engineer writes down what is open and
who is waiting on it, so nothing is lost between weeks.

## Escalation

Escalate after thirty minutes without progress. Page the engineering manager, then the
director, and keep the incident channel up to date as you go.
"""

ANTHROPIC = ModelRoute.model_validate(
    {
        "name": "primary",
        "provider": "anthropic",
        "host": "api.anthropic.com",
        "credential": {"from_env": "ANTHROPIC_API_KEY"},
    }
)
SECRET = "sk-ant-not-a-real-key-000"


def _fetch(url: str) -> bytes:
    """Each source's page names that source, as the real ones do."""
    source = next(s for s in sources.SOURCES if f"/{s.repository}/" in url)
    return PAGE.replace("Sourcegraph", source.names[0]).replace("sourcegraph", "team").encode()


def _with_route(root: Path) -> Path:
    manifest = root / "mirror.yaml"
    text = manifest.read_text(encoding="utf-8")
    route = (
        "models:\n- name: primary\n  provider: anthropic\n  host: api.anthropic.com\n"
        "  credential: {from_env: ANTHROPIC_API_KEY}\n"
    )
    manifest.write_text(
        text.replace("models: []", route, 1) if "models: []" in text else text + route,
        encoding="utf-8",
    )
    return root


def _always_right(sent: list[bytes]):
    """A judge that always finds the generated excerpt: the one that is not PAGE's."""

    def send(_url: str, headers: dict[str, str], body: bytes) -> bytes:
        sent.append(body)
        assert headers["x-api-key"] == SECRET
        prompt = json.loads(body)["messages"][0]["content"]
        if "--- A ---" not in prompt:
            text = "its tidy, even wording"
        else:
            first = prompt.split("--- A ---")[1].split("--- B ---")[0]
            text = (
                "B" if "Escalate after thirty" in first or "Hand over on Monday" in first else "A"
            )
            if "On-call at" in first:
                text = "B"
        reply = {"content": [{"type": "text", "text": text}], "usage": {"input_tokens": 100}}
        return json.dumps(reply).encode()

    return send


def test_a_page_is_made_plain_and_anonymous() -> None:
    text = mask(clean(PAGE), ("Sourcegraph",))
    assert text.startswith("# On-call at the company")
    for gone in ("title:", "reviewed yearly", "include", "rota.png", "https://", "@", "]("):
        assert gone not in text
    assert "incident guide" in text and "the address" in text
    # Names are whole words, whatever their case; a longer word is left alone.
    assert mask("ACME and acme, not acmeworks", ("Acme",)) == (
        "the company and the company, not acmeworks"
    )


def test_an_excerpt_of_a_long_page_is_as_long_as_the_short_page_it_meets() -> None:
    text = clean(PAGE)
    for start in range(4):
        cut = window(text, start, 300)
        assert 0 < len(cut) <= 300 and cut.startswith("#")
    assert excerpt("one line\n" * 200, 400).count("\n") < 50
    assert len(excerpt(text, 10_000)) == len(text)


def test_reference_pages_are_downloaded_once_from_pinned_commits(tmp_path: Path) -> None:
    asked: list[str] = []

    def fetch(url: str) -> bytes:
        asked.append(url)
        return PAGE.encode()

    pages, downloaded = sources.load(tmp_path, fetch)
    assert downloaded == len(pages) == sum(len(s.pages) for s in sources.SOURCES) == 30
    assert all(u.startswith("https://raw.githubusercontent.com/") for u in asked)
    assert all(any(f"/{s.commit}/" in u for s in sources.SOURCES) for u in asked)
    assert all(len(s.commit) == 40 for s in sources.SOURCES)
    again, downloaded = sources.load(tmp_path, fetch)
    assert downloaded == 0 and len(again) == 30 and len(asked) == 30
    # Only the listed pages, only over TLS.
    with pytest.raises(MirrorError):
        sources._download("http://raw.githubusercontent.com/x/y/z")  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(MirrorError):
        sources._download("https://attacker.invalid/page.md")  # pyright: ignore[reportPrivateUsage]


def test_only_sources_the_owner_approved_are_listed() -> None:
    # Owner, 2026-11-28: these three, under these licences, fetched and never bundled.
    assert {(s.repository, s.licence) for s in sources.SOURCES} == {
        ("18F/handbook", "CC0 1.0 Universal"),
        ("kubernetes/community", "Apache-2.0"),
        ("sourcegraph/handbook", "Apache-2.0"),
    }


def test_trials_are_balanced_seeded_and_the_same_length_on_both_sides() -> None:
    world = {"docs": ["# Access\n\n" + "Ask your lead. " * 12], "issues": ["Late emails\n\nx"]}
    others = [Other("docs", clean(PAGE), "handbook"), Other("issues", "Bug\n\nIt broke.", "own")]
    trials = build(world, others, 40, Rng(7, "discriminator"))
    assert [t.kind for t in trials[:4]] == ["docs", "issues", "docs", "issues"]
    assert 10 <= sum(t.generated_is == "A" for t in trials) <= 30
    assert all(len(t.real) <= max(len(t.generated), 280) for t in trials if t.kind == "docs")
    assert all(len(t.generated) <= MAX for t in trials)
    assert trials == build(world, others, 40, Rng(7, "discriminator"))
    assert trials != build(world, others, 40, Rng(8, "discriminator"))
    # Chat has nothing real to meet, so it is left out, not guessed at.
    assert build({"chat": ["a: hi"]}, others, 10, Rng(1, "d")) == []
    assert "--- A ---" in trials[0].prompt and trials[0].generated in trials[0].prompt


def test_a_reply_is_one_letter_or_nothing() -> None:
    assert read("A") == "A" and read(" b ") is None and read("B.") == "B"
    assert read("The answer is B") == "B"
    assert read("A or B, hard to say") is None
    assert read("I cannot tell") is None and read("") is None


def test_the_verdict_follows_the_interval() -> None:
    trials = build(
        {"docs": ["# A page\n\ntext " * 30]}, [Other("docs", clean(PAGE), "h")], 60, Rng(3, "d")
    )
    knows = Tally(trials, [t.generated_is for t in trials])
    assert knows.report("m", "r", []).verdict == "tells them apart"
    guesses = Tally(trials, ["A"] * 60)
    report = guesses.report("m", "r", [])
    assert report.verdict == "no better than chance" and report.low <= 0.5 <= report.high
    silent = Tally(trials, [None] * 55 + ["A"] * 5)
    assert silent.report("m", "r", []).verdict == "too few answers"
    low, high = interval(30, 60)
    assert 0.37 < low < 0.39 and 0.61 < high < 0.63
    assert interval(0, 0) == (0.0, 1.0)


def test_each_provider_is_asked_in_its_own_form() -> None:
    seen: dict[str, object] = {}

    def anthropic(url: str, headers: dict[str, str], body: bytes) -> bytes:
        seen.update(url=url, headers=headers, body=json.loads(body))
        return b'{"content":[{"type":"text","text":"B"}],"usage":{"input_tokens":412}}'

    assert judge.ask(ANTHROPIC, SECRET, "claude-opus-5-5", "which?", 2048, anthropic) == ("B", 412)
    assert seen["url"] == "https://api.anthropic.com/v1/messages"
    assert seen["headers"] == {
        "content-type": "application/json",
        "anthropic-version": "2023-06-01",
        "x-api-key": SECRET,
    }
    assert seen["body"] == {
        "model": "claude-opus-5-5",
        "messages": [{"role": "user", "content": "which?"}],
        "max_tokens": 2048,
    }

    local = ModelRoute.model_validate(
        {
            "name": "own",
            "provider": "self-hosted",
            "host": "llm.acme.com",
            "upstream": "10.0.0.5:8000",
        }
    )

    def openai_shape(url: str, headers: dict[str, str], body: bytes) -> bytes:
        seen.update(url=url, headers=headers, body=json.loads(body))
        return b'{"choices":[{"message":{"content":"A"}}],"usage":{"prompt_tokens":77}}'

    assert judge.ask(local, None, "local-model", "which?", 2048, openai_shape) == ("A", 77)
    assert seen["url"] == "http://10.0.0.5:8000/v1/chat/completions"
    assert "authorization" not in seen["headers"]  # type: ignore[operator]
    assert judge.check(ANTHROPIC, None) == "claude-opus-5-5"
    with pytest.raises(MirrorError, match="Which model"):
        judge.check(local, None)
    bedrock = ModelRoute.model_validate(
        {"name": "b", "provider": "aws-bedrock", "host": "bedrock.us-east-1.amazonaws.com"}
    )
    with pytest.raises(MirrorError, match="cannot use"):
        judge.check(bedrock, "x")
    with pytest.raises(MirrorError, match="not in the form"):
        judge.ask(ANTHROPIC, SECRET, "m", "which?", 2048, lambda *_: b"<html>gateway</html>")


def test_nothing_is_sent_until_the_run_and_the_key_is_never_kept(
    project_dir: Path, tmp_path: Path
) -> None:
    project = load_project(_with_route(project_dir))
    with pytest.raises(MirrorError, match="ANTHROPIC_API_KEY"):
        discriminate.prepare(project, environ={}, fetch=_fetch, cache=tmp_path / "c")
    env = {"ANTHROPIC_API_KEY": SECRET}
    plan = discriminate.prepare(project, 40, environ=env, fetch=_fetch, cache=tmp_path / "c")
    assert len(plan.trials) == 40 and plan.kinds == ["docs"]
    assert plan.calls == 43 and 2_000 < plan.input_tokens < 40_000
    assert plan.downloaded == 30 and len(plan.compared_with) == 3
    assert not (project.state_dir / discriminate.REPORT_FILE).exists()

    sent: list[bytes] = []
    steps: list[int] = []
    report = discriminate.run(project, plan, lambda n, _of: steps.append(n), _always_right(sent))
    assert steps == list(range(1, 41))
    assert report.verdict == "tells them apart" and report.correct == report.answered == 40
    assert report.input_tokens == 4_000
    assert len(report.reasons) == 3 and report.reasons[0].startswith("docs: its tidy")
    assert len(sent) == 43
    kept = (project.state_dir / discriminate.REPORT_FILE).read_text(encoding="utf-8")
    assert SECRET not in kept and json.loads(kept)["verdict"] == "tells them apart"
    # What is sent holds neither the world's name nor whose pages the real ones are.
    world = discriminate._world(project)  # pyright: ignore[reportPrivateUsage]
    for body in sent:
        text = json.loads(body)["messages"][0]["content"]
        assert world.company not in text
        assert not any(name in text for s in sources.SOURCES for name in s.names)


def test_your_own_material_brings_issues_and_chat(project_dir: Path, tmp_path: Path) -> None:
    project = load_project(_with_route(project_dir))
    own = tmp_path / "ours"
    (own / "issues").mkdir(parents=True)
    (own / "chat").mkdir()
    (own / "docs").mkdir()
    (own / "issues" / "1.txt").write_text("Export fails\n\nThe nightly export fails on Mondays.")
    (own / "chat" / "a.txt").write_text("Dana: is the export fixed?\nLee: not yet, looking")
    (own / "docs" / "oncall.md").write_text(PAGE)
    (own / "notes.md").write_text("# Notes\n\nKept at the top of the folder.")
    (own / "big.txt").write_text("x" * 250_000)
    (own / "run.sh").write_text("echo not read")
    (own / "issues" / "link.txt").symlink_to(own / "run.sh")
    found = discriminate.own_material(own, ("Northfield",))
    assert sorted(o.kind for o in found) == ["chat", "docs", "docs", "issues"]
    env = {"ANTHROPIC_API_KEY": SECRET}
    plan = discriminate.prepare(project, 30, own, public=False, environ=env)
    assert plan.kinds == ["docs", "issues", "chat"] and plan.downloaded == 0
    assert plan.compared_with == [f"your own files in {own}"]
    with pytest.raises(MirrorError, match="nothing to compare"):
        discriminate.prepare(project, 30, None, public=False, environ=env)
    with pytest.raises(MirrorError, match="holds nothing"):
        discriminate.own_material(tmp_path / "c2" if (tmp_path / "c2").mkdir() is None else own, ())


def test_a_world_gives_documents_issues_and_chat(project_dir: Path) -> None:
    world = discriminate._world(load_project(project_dir))  # pyright: ignore[reportPrivateUsage]
    pages = world_pages(world)
    assert len(pages["docs"]) >= 8 and len(pages["issues"]) > 100 and len(pages["chat"]) > 50
    assert all(world.company not in text for kind in pages.values() for text in kind)
    assert all(": " in text.split("\n")[0] for text in pages["chat"][:20])
