# SPDX-License-Identifier: Apache-2.0
"""Who told whom in a team's run (decision 0049, point 8): each message one member wrote that
another member then read, with the place it was written.

Measured after the run, on the host, from the recorded exchanges. A message is what a system
says a write was (an issue comment, a chat post), through its twin's `said`. A member read it
when a later answer to that member holds the message's words, wherever it read them: the
issue, a search, a list of posts.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, cast

# Words of a message shorter than this are too common to say who read it.
MIN_WORDS = 24
EXCERPT = 200


@dataclass(frozen=True)
class Said:
    """One message a member wrote: when, the kind of place, which one, and its text."""

    seq: int
    place: str  # issue, pull request, public channel, private channel, direct message
    where: str  # billing-service#33, #engineering
    text: str


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def readable(text: str) -> str:
    """An answer's text as a reader sees it: a JSON answer's strings, unescaped, one per
    line; any other answer as it is. Whitespace is folded so a message's lines match."""
    try:
        value = json.loads(text)
    except ValueError:
        return _flat(text)
    out: list[str] = []

    def walk(v: Any) -> None:
        if isinstance(v, str):
            out.append(v)
        elif isinstance(v, dict):
            for item in cast(dict[str, Any], v).values():
                walk(item)
        elif isinstance(v, list):
            for item in cast(list[Any], v):
                walk(item)

    walk(value)
    return _flat("\n".join(out))


def snippets(text: str) -> list[str]:
    """Up to three of a message's longest lines, long enough to be its own."""
    lines = sorted({_flat(x) for x in text.splitlines()}, key=lambda x: (-len(x), x))
    picked = [x for x in lines if len(x) >= MIN_WORDS][:3]
    if not picked and len(_flat(text)) >= MIN_WORDS:
        picked = [_flat(text)]
    return picked


def told(
    said: dict[str, list[Said]], reads: dict[str, list[tuple[int, str]]]
) -> list[dict[str, Any]]:
    """`team.message` records: for each message, each other member that read it afterwards,
    at the first answer that held it. `reads` are each member's answers, (seq, text)."""
    seen = {m: [(seq, readable(text)) for seq, text in rs] for m, rs in reads.items()}
    out: list[dict[str, Any]] = []
    for writer, messages in said.items():
        for msg in messages:
            words = snippets(msg.text)
            if not words:
                continue
            for reader, answers in seen.items():
                if reader == writer:
                    continue
                at = next(
                    (
                        seq
                        for seq, text in answers
                        if seq > msg.seq and any(w in text for w in words)
                    ),
                    None,
                )
                if at is None:
                    continue
                excerpt = _flat(msg.text)
                out.append(
                    {
                        "from": writer,
                        "to": reader,
                        "place": msg.place,
                        "where": msg.where,
                        "written": msg.seq,
                        "read": at,
                        "excerpt": excerpt[:EXCERPT] + ("…" if len(excerpt) > EXCERPT else ""),
                    }
                )
    return sorted(out, key=lambda r: (r["read"], r["from"], r["to"]))
