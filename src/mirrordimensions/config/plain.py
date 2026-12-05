# SPDX-License-Identifier: Apache-2.0
"""YAML read as the data JSON would hold. A YAML reader turns an unquoted `200` used as a
key into a number and an unquoted `2024-05-01` into a date. A description is written to be
read as JSON: a status is the text "200", and a moment is text. What reads one as YAML
passes it through here, so that the rest of the mirror sees one kind of data."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, cast

MAX_NODES = 2_000_000  # a real description is far smaller; an alias bomb expands past it


class TooLarge(ValueError):
    """A document that expands to more values than any real description holds."""


def _text(key: Any) -> str:
    if isinstance(key, str):
        return key
    if isinstance(key, bool):
        return "true" if key else "false"
    if key is None:
        return "null"
    return str(key)


def as_json(value: Any) -> Any:
    """`value` with every key as text and every date or moment as ISO 8601 text. Raises
    `TooLarge` when aliases make it expand to more than `MAX_NODES` values."""
    return _convert(value, [0])


def _convert(value: Any, seen: list[int]) -> Any:
    seen[0] += 1
    if seen[0] > MAX_NODES:
        raise TooLarge(f"it expands to more than {MAX_NODES:,} values (YAML aliases nested deeply)")
    if isinstance(value, dict):
        return {_text(k): _convert(v, seen) for k, v in cast(dict[Any, Any], value).items()}
    if isinstance(value, (list, tuple, set)):
        return [_convert(v, seen) for v in cast(list[Any], value)]
    if isinstance(value, datetime):
        text = value.isoformat()
        return text[:-6] + "Z" if text.endswith("+00:00") else text
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value
