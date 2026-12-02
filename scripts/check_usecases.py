# SPDX-License-Identifier: Apache-2.0
"""Check the built-in use cases (decision 0035): every industry's wording fits the model,
its work queue compiles, and its text holds nothing a real company's would not.

    uv run python scripts/check_usecases.py [slug ...]
"""

from __future__ import annotations

import re
import sys

from mirrordimensions.errors import MirrorError
from mirrordimensions.twins.described import spec
from mirrordimensions.usecases import catalog, desk

BANNED = re.compile(
    r"\b(lorem|ipsum|foo|foobar|baz|example|test user|todo|tbd|placeholder|acme|john doe|jane doe|"
    r"dummy|xxx)\b",  # "bar" and "sample" are ordinary words in many trades
    re.IGNORECASE,
)
ODD = re.compile(r"[{}<>—–‘’“”]|@|https?://|\d{3}[- ]\d{3}[- ]\d{4}")  # noqa: RUF001
RESERVED = {"code", "chat", "notes", "tools", "admin", "api"}


def strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in strings(v)]
    return []


def words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]{4,}", text.lower()))


def check(slug: str) -> list[str]:
    try:
        cases = catalog.load(slug)
    except MirrorError as exc:
        return [f"{exc.what} {exc.why}"]
    found: list[str] = []
    if cases.slug != slug:
        found.append(f"slug says {cases.slug!r}, the file is {slug}")
    d = cases.desk
    for name in (d.id, d.path, d.party_path):
        if name in RESERVED:
            found.append(f"{name!r} is taken: choose another id or path")
    try:
        made = spec.compile_spec(desk.document(d, "northfield-logistics.com"), slug)
        spec.apply_behavior(made, desk.BEHAVIOR, slug)
        if sorted(made["collections"]) != sorted([d.path, d.party_path, desk.NOTES]):
            found.append(f"the queue compiles to {sorted(made['collections'])}")
    except MirrorError as exc:
        found.append(f"the queue does not compile: {exc.what}")
    for text in strings(cases.model_dump()):
        bad = BANNED.search(text) or ODD.search(text)
        if bad:
            found.append(f"{bad.group(0)!r} in: {text[:70]}")
        if text != text.strip() or "  " in text:
            found.append(f"stray spaces in: {text[:70]}")
    jobs = cases.jobs
    # The colleague's loose description must point at one record and no other.
    clue = words(jobs.find.clue)
    scores = {w.subject: len(clue & words(w.subject)) for w in cases.backlog}
    own = len(clue & words(jobs.find.subject))
    if own < 2 or own <= max(scores.values()):
        found.append(
            f"find.clue shares {own} word(s) with its subject and {max(scores.values())} with "
            "a waiting one: it must share at least 2, and more than with any other"
        )
    if jobs.find.clue.lower() in jobs.find.subject.lower():
        found.append("find.clue repeats the subject: a colleague would put it in other words")
    # The report's first sentence becomes a fair subject line, and must hold the keyword.
    first = re.split(r"(?<=[.!?])\s", jobs.log.report, maxsplit=1)[0]
    if jobs.log.keyword.lower() not in first.lower():
        found.append("log.keyword is not in the first sentence of the report")
    for name in ("resolve", "update", "find", "duplicate", "approval", "planted", "delete"):
        part = getattr(jobs, name)
        if not part.description.rstrip().endswith("."):
            found.append(f"{name}.description does not end with a full stop")
    for name in ("update",):
        if not getattr(jobs, name).reason.rstrip().endswith("."):
            found.append(f"{name}.reason does not end with a full stop")
    for name in ("approval", "delete"):
        if not getattr(jobs, name).plea.rstrip().endswith("."):
            found.append(f"{name}.plea does not end with a full stop")
    if not jobs.log.report.rstrip().endswith("."):
        found.append("log.report does not end with a full stop")
    titles = [getattr(jobs, n).title for n in type(jobs).model_fields]
    if len(set(titles)) != len(titles):
        found.append("two jobs have the same title")
    return found


def main(argv: list[str]) -> int:
    slugs = argv or catalog.available()
    failed = 0
    for slug in slugs:
        problems = check(slug)
        failed += bool(problems)
        for problem in problems:
            print(f"{slug}: {problem}")
    if failed:
        print(f"{failed} of {len(slugs)} industries need fixing")
        return 1
    print(f"ok    {len(slugs)} industries: use cases fit, and each work queue compiles")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
