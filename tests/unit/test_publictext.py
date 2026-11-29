# SPDX-License-Identifier: Apache-2.0
"""The public-text check (decision 0029)."""

from __future__ import annotations

from pathlib import Path

import pytest
from ruamel.yaml import YAML

from mirrordimensions.config.manifest import Manifest
from mirrordimensions.errors import MirrorError
from mirrordimensions.network.egress_check import DoctorReport
from mirrordimensions.service.project import render_manifest
from mirrordimensions.service.sandbox import public_text_check
from mirrordimensions.world import publictext
from mirrordimensions.world.compose import Composer, may_end_on_last
from mirrordimensions.world.generate import generate
from mirrordimensions.world.model import Comment, Issue, Repository, World
from mirrordimensions.world.names import suggest_company
from mirrordimensions.world.rng import Rng


def _world(issues: list[Issue]) -> World:
    return World(
        seed=1,
        company="Halden Freight",
        domain="halden-freight.com",
        industry="logistics",
        org="halden",
        team="engineering",
        departments=[],
        people=[],
        projects=[],
        repositories=[
            Repository(
                name="ops",
                project="Ops",
                language="Python",
                description="",
                commits=[],
                issues=issues,
            )
        ],
        channels=[],
        direct=[],
        events=[],
        canaries=[],
    )


def test_a_run_of_eight_public_words_counts_and_seven_does_not() -> None:
    grams = publictext.gram_set(
        ["the nightly freight manifest export skipped every second depot today"]
    )
    eight = Issue(
        number=1,
        title="Export",
        body="Since Monday the nightly freight manifest export skipped every second depot.",
        author="p001",
        ago=10,
    )
    seven = Issue(
        number=2,
        title="Export",
        body="Our nightly freight manifest export skipped every other depot yesterday.",
        author="p001",
        ago=10,
        comments=[Comment(ago=5, author="p001", body="ok")],
    )
    report = publictext.check(_world([eight, seven]), grams)
    issue = next(k for k in report.kinds if k.kind == "issue")
    assert (issue.public, issue.total) == (1, 2)
    # Texts too short to hold a run are not counted either way.
    assert next(k for k in report.kinds if k.kind == "comment").total == 0
    assert not report.within_limit


def test_case_and_punctuation_do_not_hide_a_run() -> None:
    grams = publictext.gram_set(["The invoice total is off by one cent on discounts"])
    issue = Issue(
        number=1,
        title="Totals",
        body="THE invoice-total is off, by one cent, on discounts!",
        author="p001",
        ago=1,
    )
    assert publictext.check(_world([issue]), grams).public == 1


def test_the_corpus_is_the_package_and_skips_the_built_portal() -> None:
    files = publictext.corpus_files(publictext.package_root())
    names = {p.relative_to(publictext.package_root()).as_posix() for p in files}
    assert "world/generate.py" in names
    assert not any(n.startswith(("portal/static", "portal/web")) for n in names)


def test_repository_files_are_counted_and_are_not_public() -> None:
    # Composed text is under the limit (test_profiles.py). The code in the core repositories
    # is written for each world (test_code.py), and the check reads every file to say so.
    seed = 48213
    text = render_manifest("northfield-ops", suggest_company(seed), seed)
    world = generate(Manifest.model_validate(YAML(typ="safe").load(text)))  # pyright: ignore[reportUnknownMemberType]
    report = publictext.check(world)
    files = next(k for k in report.kinds if k.kind == "file")
    assert files.total > 30 and files.public == 0
    assert report.within_limit, report.line()
    assert "decision 0029" in report.line()


def test_the_package_root_is_the_installed_package() -> None:
    assert (publictext.package_root() / "world" / "publictext.py").is_file()
    assert isinstance(publictext.package_root(), Path)


def test_a_yaml_comment_does_not_hide_a_run(tmp_path: Path) -> None:
    folder = tmp_path / "pkg"
    folder.mkdir()
    (folder / "p.yaml").write_text(
        "- the nightly freight manifest export\n# a comment between\n- skipped every second depot today\n",
        encoding="utf-8",
    )
    publictext.package_grams.cache_clear()
    grams = publictext.package_grams(folder)
    issue = Issue(
        number=1,
        title="Export",
        body="The nightly freight manifest export skipped every second depot today.",
        author="p001",
        ago=1,
    )
    assert publictext.check(_world([issue]), grams).public == 1


def _copied_from_the_package() -> Issue:
    # A sentence of this package's own, as a world would hold it if text were copied in.
    return Issue(
        number=1,
        title="Check",
        body=(publictext.__doc__ or "").split("\n\n")[1].replace("\n", " "),
        author="p001",
        ago=10,
    )


def test_a_world_over_the_limit_is_refused_and_one_within_it_is_not() -> None:
    over = publictext.check(_world([_copied_from_the_package()]))
    assert not over.within_limit
    with pytest.raises(MirrorError) as refused:
        over.refuse()
    assert "company.seed" in refused.value.fix and "8 words" in refused.value.why
    publictext.check(_world([])).refuse()


def test_doctor_counts_public_text_under_undetectability() -> None:
    world = _world([_copied_from_the_package()])
    failed = public_text_check(world, frozenset())
    assert (failed.suite, failed.outcome) == ("content", "fail")
    report = DoctorReport(isolation="full", boundary="dedicated-vm", checks=[])
    assert report.all_held
    report.add(failed)
    assert report.undetectability == "failed" and not report.all_held
    assert report.isolation == "full" and report.coverage == "complete"
    # The user's own text is theirs, not the package's, and is left out.
    skipped = public_text_check(
        world, frozenset({f"Check. {world.repositories[0].issues[0].body}"})
    )
    assert skipped.outcome == "pass"
    held = DoctorReport(isolation="full", boundary="dedicated-vm", checks=[])
    held.add(skipped)
    assert held.all_held


@pytest.mark.parametrize(
    "industry", ["general", "logistics", "hospitals", "insurance-pc", "state-government", "banking"]
)
def test_a_world_from_any_industry_is_within_the_limit(industry: str) -> None:
    seed = 90210
    text = render_manifest("northfield-ops", suggest_company(seed, industry), seed)
    world = generate(Manifest.model_validate(YAML(typ="safe").load(text)))  # pyright: ignore[reportUnknownMemberType]
    report = publictext.check(world)
    assert report.within_limit, report.line()
    report.refuse()


def test_joined_texts_never_pair_entries_that_are_neighbours_in_a_profile() -> None:
    # A list's last entry is followed in the file by the next list's first, so joined they
    # would be the profile's own words. Many draws, none makes that pairing.
    title = ["Booking shows {a/b} twice", "Calendar is wrong"]
    first = ["Staff saw it.", "Users saw it."]
    second = ["Two people got one slot.", "The page and calendar disagree."]
    only = ["It matters most near the deadline."]
    lists = [title, first, second, only]
    # The one-entry list must give its first, so no list before it may give its last.
    assert may_end_on_last(lists) == [False, False, False, True]
    assert may_end_on_last([title, first, [*second, "A third way to say it."], only]) == [
        True,
        True,
        False,
        True,
    ]
    for seed in range(300):
        said = Composer(Rng(seed, "t"), {})
        may_end = may_end_on_last(lists)
        texts = [said.next_in_run(a, {}, ok) for a, ok in zip(lists, may_end, strict=True)]
        for k in range(len(lists) - 1):
            assert (texts[k], texts[k + 1]) != (lists[k][-1], lists[k + 1][0]), (seed, k)
    # With room to choose, every entry still comes up.
    seen = {Composer(Rng(s, "t"), {}).next_in_run(first, {}) for s in range(60)}
    assert seen == set(first)
