# SPDX-License-Identifier: Apache-2.0
"""Code and documents written for one world (decision 0029, point 3).

The files in a world's repositories are not shipped as files. They are templates whose
names, layout and wording are slots, and each world fills the slots its own way from its
seed: what a function, a module or a setting is called, whether a record is a dataclass or
a named tuple, how a README puts things. Two worlds hold different code, and no long run of
words in a world's files is in the package.

Template syntax, kept apart from the composer's braces because code is full of them:

- `<<key>>`: the world's choice for `key`, one of its alternatives in the tables. A choice
  is made once per world, so every file and every version of a file agrees.
- `<<key|cap>>`: the choice with its first letter raised.

A key is one word with no underscore (`<<fdiscount>>`), so that in this package's own text it
never reads as the name it stands for.

Keys in one group take the alternative at the same position, for choices that must agree
(an import and the name it brings in). A key that starts with `say` is prose: its chosen
alternative is also a composer template (`{a/b/c}` picks one), rendered once.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from mirrordimensions.errors import MirrorError
from mirrordimensions.world.compose import Composer
from mirrordimensions.world.rng import Rng

SLOT = re.compile(r"<<([A-Za-z0-9_]+)(\|cap)?>>")
PROSE = "say"
_DEPTH = 12


class Codebook:
    """One world's choices: every key bound to one alternative, chosen by the seed."""

    def __init__(
        self,
        rng: Rng,
        tables: Mapping[str, Sequence[str]],
        groups: Mapping[str, Sequence[str]],
        facts: Mapping[str, str],
    ) -> None:
        self._rng = rng
        self._tables = tables
        self._facts = facts
        self._group = {key: name for name, keys in groups.items() for key in keys}
        self._bound: dict[str, str] = {}
        self._prose = Composer(rng.child("prose"), {})

    def _index(self, key: str) -> int:
        # Each key has its own stream, so adding a key never moves another key's choice.
        stream = self._group.get(key, key)
        return self._rng.child(stream).randint(0, len(self._tables[key]) - 1)

    def get(self, key: str, depth: int = 0) -> str:
        if key in self._bound:
            return self._bound[key]
        if key in self._facts:
            return self._facts[key]
        if key not in self._tables:
            raise MirrorError(
                "A repository template names something that does not exist.",
                f"Nothing is called <<{key}>>: it is not in the tables and not a world fact.",
                "Add it to the tables in world/content.py, or correct the name.",
            )
        value = self.render(self._tables[key][self._index(key)], depth + 1)
        if key.startswith(PROSE):
            value = "\n".join(
                self._prose.render(line, capital=False) if line.strip() else ""
                for line in value.split("\n")
            )
        self._bound[key] = value
        return value

    def render(self, template: str, depth: int = 0) -> str:
        if depth > _DEPTH:
            raise MirrorError(
                "The repository templates refer to each other without end.",
                f"Gave up expanding: {template[:80]!r}",
                "Check the tables in world/content.py for a key that names itself.",
            )

        def fill(found: re.Match[str]) -> str:
            value = self.get(found.group(1), depth)
            return value[:1].upper() + value[1:] if found.group(2) else value

        return SLOT.sub(fill, template)

    def chosen(self, key: str) -> str:
        """The world's choice for a key, as scenarios and other texts need it."""
        return self.get(key)


def keys(template: str) -> list[str]:
    """The keys a template refers to."""
    return [found.group(1) for found in SLOT.finditer(template)]


def literal_runs(template: str) -> list[str]:
    """The stretches of a template between its slots: what it shares with every world."""
    return [part for part in SLOT.split(template)[::3] if part.strip()]
