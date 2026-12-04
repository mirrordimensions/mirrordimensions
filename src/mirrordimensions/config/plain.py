# SPDX-License-Identifier: Apache-2.0
"""YAML read as the data JSON would hold. A YAML reader turns an unquoted `200` used as a
key into a number and an unquoted `2024-05-01` into a date. A description is written to be
read as JSON: a status is the text "200", and a moment is text. What reads one as YAML
passes it through here, so that the rest of the mirror sees one kind of data."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, cast


def _text(key: Any) -> str:
    if isinstance(key, str):
        return key
    if isinstance(key, bool):
        return "true" if key else "false"
    if key is None:
        return "null"
    return str(key)


def as_json(value: Any) -> Any:
    """`value` with every key as text and every date or moment as ISO 8601 text."""
    if isinstance(value, dict):
        return {_text(k): as_json(v) for k, v in cast(dict[Any, Any], value).items()}
    if isinstance(value, (list, tuple, set)):
        return [as_json(v) for v in cast(list[Any], value)]
    if isinstance(value, datetime):
        text = value.isoformat()
        return text[:-6] + "Z" if text.endswith("+00:00") else text
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value
