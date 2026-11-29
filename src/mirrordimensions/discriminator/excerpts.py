# SPDX-License-Identifier: Apache-2.0
"""Pages made comparable: the same plain form and about the same length on both sides, so
the model judges what a page says and how, not its markup, its length or whose name is in
it. What this cannot remove is said in the result: a model may know a public page from its
training."""

from __future__ import annotations

import re

from mirrordimensions.world.model import World

MIN = 280
MAX = 900
ANONYMOUS = "the company"

_FRONT = re.compile(r"\A---\n.*?\n---\n", re.S)
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_TEMPLATE = re.compile(r"\{%.*?%\}|\{\{.*?\}\}", re.S)
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_REFLINK = re.compile(r"\[([^\]]+)\]\[[^\]]*\]")
_REFDEF = re.compile(r"(?m)^\[[^\]]+\]:\s+\S+.*$")
_TAG = re.compile(r"</?[A-Za-z][^>]*>")
_HEADING = re.compile(r"(?m)^(#{1,6})\s+\S")
_URL = re.compile(r"https?://[^\s)>\]]+")
_EMAIL = re.compile(r"[\w.+-]*@[\w-]+(\.[\w-]+)+")


def clean(markdown: str) -> str:
    """Markdown as plain reading text: no front matter, templates, images, link targets or
    HTML, and no web or email addresses; headings and lists kept."""
    text = markdown.replace("\r\n", "\n")
    text = _FRONT.sub("", text)
    for pattern in (_COMMENT, _TEMPLATE, _IMAGE, _REFDEF, _TAG):
        text = pattern.sub("", text)
    text = _LINK.sub(r"\1", text)
    text = _REFLINK.sub(r"\1", text)
    # An address says whose page it is as plainly as a name does.
    text = _URL.sub("the link", text)
    text = _EMAIL.sub("the address", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def mask(text: str, names: tuple[str, ...]) -> str:
    """The text with whose-it-is taken out: each name becomes "the company"."""
    for name in sorted({n for n in names if n.strip()}, key=len, reverse=True):
        text = re.sub(rf"(?<![\w-]){re.escape(name)}(?![\w-])", ANONYMOUS, text, flags=re.I)
    return text


def sections(text: str) -> list[str]:
    """A page as its sections, each from one heading to the next."""
    starts = [found.start() for found in _HEADING.finditer(text)]
    if not starts or starts[0] != 0:
        starts.insert(0, 0)
    parts = [text[a:b].strip() for a, b in zip(starts, [*starts[1:], len(text)], strict=True)]
    return [part for part in parts if part]


def excerpt(text: str, limit: int) -> str:
    """The start of a text, cut at the end of a line and no longer than `limit`."""
    if len(text) <= limit:
        return text
    cut = text.rfind("\n", 0, limit)
    if cut < limit // 2:
        cut = max(text.rfind(". ", 0, limit) + 1, limit // 2)
    return text[:cut].rstrip()


def window(text: str, start: int, limit: int) -> str:
    """Whole sections from `start` on, up to `limit` characters, so an excerpt of a long
    page is as long as the short page it is paired with."""
    parts = sections(text)
    taken = ""
    for part in parts[start % len(parts) :]:
        joined = f"{taken}\n\n{part}".strip()
        if len(joined) > limit:
            room = limit - len(taken) - 2
            if not taken:
                taken = excerpt(part, limit)
            elif len(taken) < limit * 0.6 and room > 80:
                taken = f"{taken}\n\n{excerpt(part, room)}"
            break
        taken = joined
    return taken


def world_pages(world: World) -> dict[str, list[str]]:
    """What an agent can read in a world, by kind: documents (READMEs and handbook pages),
    issues, and stretches of chat."""
    names = (world.company, world.domain, world.org)
    docs: list[str] = []
    issues: list[str] = []
    for repo in world.repositories:
        latest: dict[str, str] = {}
        for commit in sorted(repo.commits, key=lambda c: -c.ago):
            for path, text in commit.files.items():
                if text is None:
                    latest.pop(path, None)
                else:
                    latest[path] = text
        for path in sorted(latest):
            if path.endswith(".md") and path != "CHANGELOG.md":
                page = mask(clean(latest[path]), names)
                if len(page) >= MIN // 2:
                    docs.append(page)
        for issue in sorted(repo.issues, key=lambda i: i.number):
            issues.append(mask(f"{issue.title}\n\n{issue.body}", names))
    first = {p.id: p.name.split()[0] for p in world.people}
    chat: list[str] = []
    for channel in sorted(world.channels, key=lambda c: c.name):
        said = sorted(channel.messages, key=lambda m: -m.ago)
        for at in range(0, len(said) - 5, 6):
            lines = [f"{first.get(m.author, 'someone')}: {m.text}" for m in said[at : at + 6]]
            chat.append(mask("\n".join(lines), names))
    return {"docs": docs, "issues": issues, "chat": chat}
