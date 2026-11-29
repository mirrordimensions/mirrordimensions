# SPDX-License-Identifier: Apache-2.0
"""Text composed from short parts and the world's own facts (decision 0029).

A profile ships no whole sentences. It ships templates whose literal runs are short, with
slots filled from the profile's vocabulary and the world, so the texts an agent reads are
made for this world and are not in the package word for word.

Template syntax:

- `{name}`: a value bound for this text (`let`), a profile symbol, or a world fact. Symbols
  are lists; one entry is chosen, and it may hold slots of its own.
- `{name|cap}` and `{name|lower}`: the value with its first letter raised or lowered.
- `{3-40}`: a whole number in the range.
- `{a/b/c}`: one of the words or short phrases given.

Literal text between slots is kept to `MAX_LITERAL` words, which `literal_runs` checks.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping, Sequence

from mirrordimensions.errors import MirrorError
from mirrordimensions.world.rng import Rng

MAX_LITERAL = 6
_SLOT = re.compile(r"\{([^{}]+)\}")
_RANGE = re.compile(r"^(\d+)-(\d+)$")
_DEPTH = 12

Alternatives = str | Sequence[str]
Facts = Callable[[str], str | None]


def _no_facts(_name: str) -> str | None:
    return None


class Composer:
    """Renders templates with a seeded source, the profile's symbols and the world's facts."""

    def __init__(
        self,
        rng: Rng,
        symbols: Mapping[str, Sequence[str]],
        facts: Facts = _no_facts,
    ) -> None:
        self.rng = rng
        self.symbols = symbols
        self.facts = facts
        self._on_last = False  # the text before, in a run of texts, was its list's last

    def pick(self, alternatives: Alternatives) -> str:
        if isinstance(alternatives, str):
            return alternatives
        return self.rng.choice(alternatives)

    def bind(
        self, let: Mapping[str, Alternatives], bound: Mapping[str, str] | None = None
    ) -> dict[str, str]:
        """Values chosen once for a text and everything said about it, in order."""
        values = dict(bound or {})
        for name, alternatives in let.items():
            values[name] = _spaces(self._expand(self.pick(alternatives), values, 0))
        return values

    def render(
        self,
        alternatives: Alternatives,
        bound: Mapping[str, str] | None = None,
        capital: bool = True,
    ) -> str:
        """One text. `capital` raises its first letter, as issues and documents are written;
        chat passes False and keeps what the template wrote."""
        text = _spaces(self._expand(self.pick(alternatives), bound or {}, 0))
        if not capital:
            return text
        text = re.sub(r"(^|[.!?] )(\S+)", lambda m: m.group(1) + _raise(m.group(2)), text)
        return text

    def next_in_run(
        self, alternatives: Sequence[str], bound: Mapping[str, str], may_end: bool = True
    ) -> str:
        """One text of several that are joined and read as one: an issue's title, then each
        sentence of its body. In a profile those lists stand one after another, so the last
        entry of one list is followed in the file by the first entry of the next. Joined in
        a world they would be a run of the profile's own words, however short each is. So
        that pairing is not made: after a list's last entry the next list's first is not
        chosen, and a list's last entry is not chosen when the next list could then only
        give its first (`may_end` false; see `may_end_on_last`)."""
        count = len(alternatives)
        index = self.rng.randint(0, count - 1)
        allowed = [
            i for i in range(count) if not (self._on_last and i == 0) and (may_end or i < count - 1)
        ]
        if allowed and index not in allowed:
            index = allowed[index % len(allowed)]
        text = self.render(alternatives[index], bound)
        self._on_last = bool(text) and index == count - 1
        return text

    def _expand(self, template: str, bound: Mapping[str, str], depth: int) -> str:
        if depth > _DEPTH:
            raise MirrorError(
                "A profile's templates refer to each other without end.",
                f"Gave up expanding: {template[:80]!r}",
                "Check the profile's symbols for one that names itself.",
            )
        return _SLOT.sub(lambda m: self._slot(m.group(1), bound, depth), template)

    def _slot(self, body: str, bound: Mapping[str, str], depth: int) -> str:
        if "/" in body and "|" not in body:
            return self._expand(self.rng.choice(body.split("/")), bound, depth + 1)
        if found := _RANGE.match(body):
            return str(self.rng.randint(int(found.group(1)), int(found.group(2))))
        name, _, modifier = body.partition("|")
        value = self._value(name.strip(), bound, depth)
        if modifier == "cap":
            return value[:1].upper() + value[1:]
        if modifier == "lower":
            return value[:1].lower() + value[1:]
        return value

    def _value(self, name: str, bound: Mapping[str, str], depth: int) -> str:
        if name in bound:
            return bound[name]
        if name in self.symbols:
            return self._expand(self.rng.choice(self.symbols[name]), bound, depth + 1)
        fact = self.facts(name)
        if fact is not None:
            return fact
        raise MirrorError(
            "A profile's template names something that does not exist.",
            f"Nothing is called {{{name}}}: it is not bound, not a symbol and not a world fact.",
            "Add it to the profile's symbols, or correct the name.",
        )


def _raise(word: str) -> str:
    """A sentence's first word with a capital, unless it is a path, file or identifier
    (`pipeline/load.py`, `sync_users.sh`, `billing-service#41`), which keep their case."""
    if re.search(r"[/_#]|\.[a-z]", word.rstrip(".,:;!?")):
        return word
    return word[:1].upper() + word[1:]


# Words that take "an" though they start with a consonant letter, or "a" though they start
# with a vowel letter, as they are said.
_AN = re.compile(
    r"^(hour|honest|honou?r|heir|mri|sla|sms|sso|sku|fyi|faq|nda|mfa|hr|hl7|x-?ray|8|11|18|80)",
    re.I,
)
_A = re.compile(
    r"^(use|user|usu|uni|unit|util|euro|eu\b|one|once|ui\b|url|usb|us\b|uk\b|ux\b)", re.I
)


def _article(match: re.Match[str]) -> str:
    article, space, word = match.group(1), match.group(2), match.group(3)
    vowel = bool(_AN.match(word)) or (word[:1].lower() in "aeiou" and not _A.match(word))
    right = "an" if vowel else "a"
    if article[0].isupper():
        right = right.capitalize()
    return right + space + word


def _spaces(text: str) -> str:
    """One space between words, none before punctuation; an emoji code such as `:tada:`
    keeps the space before it. Then the small things a person writing would get right: "a"
    or "an" as the next word is said, no word twice in a row, and "1 hour" not "1 hours"."""
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" ([,.;!?])", r"\1", text)
    text = re.sub(r" :(?![a-z0-9_+-]+:)", ":", text).strip()
    text = re.sub(r"\b([Aa]n?)( )([A-Za-z0-9][\w-]*)", _article, text)
    text = re.sub(r"\b([A-Za-z]+) \1\b", r"\1", text, flags=re.I)
    return re.sub(r"\b1 (minute|hour|day|week|month|year|second)s\b", r"1 \1", text)


def may_end_on_last(lists: Sequence[Sequence[str]]) -> list[bool]:
    """For lists of alternatives joined in order: whether each may give its last entry. It
    may not when the list after it has to give its first, because it has one entry, or has
    two and may not give its last either."""
    allowed = [True] * len(lists)
    must_be_first = False  # of the list after the one being looked at
    for k in range(len(lists) - 1, -1, -1):
        allowed[k] = not must_be_first
        must_be_first = len(lists[k]) == 1 or (len(lists[k]) == 2 and not allowed[k])
    return allowed


def slots(template: str) -> Iterator[str]:
    """The names a template refers to (not ranges or inline choices)."""
    for found in _SLOT.finditer(template):
        body = found.group(1)
        if "/" in body and "|" not in body:
            for part in body.split("/"):
                yield from slots(part)
            continue
        if _RANGE.match(body):
            continue
        yield body.partition("|")[0].strip()


def literal_runs(template: str) -> Iterator[str]:
    """The literal stretches of a template, between its slots."""
    for part in _SLOT.split(template)[::2]:
        if part.strip():
            yield part.strip()


def _words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9']+", text))


def longest_literal(template: str) -> int:
    """The longest run of words a rendered text can share with the profile's own file. An
    inline choice reads as plain words there: its first option runs on from the text before
    it, and its last option into the text after it."""
    longest = run = 0
    for i, part in enumerate(_SLOT.split(template)):
        if i % 2 == 0:
            run += _words(part)
        elif "/" in part and "|" not in part and "{" not in part:
            options = [_words(o) for o in part.split("/")]
            longest = max(longest, run + options[0], *options)
            run = options[-1]
        else:
            run = 0
        longest = max(longest, run)
    return longest
