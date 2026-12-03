# SPDX-License-Identifier: Apache-2.0
"""What is inside a described system, for a person to read (decision 0034): the groups of
records it keeps, the operations that answer by shape only, what one operation takes and
gives back, and the examples a description holds.

Everything here is read from the description and its compiled form. Nothing is run and
nothing is asked of the running service.
"""

# A description and its compiled form are untyped.
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false

from __future__ import annotations

import json
import random
from collections.abc import Callable
from typing import Any

from mirrordimensions.errors import MirrorError
from mirrordimensions.twins.described import server
from mirrordimensions.twins.described.spec import (
    METHODS,
    _is_param,  # pyright: ignore[reportPrivateUsage]
    _Reader,  # pyright: ignore[reportPrivateUsage]
    _segments,  # pyright: ignore[reportPrivateUsage]
    _words,  # pyright: ignore[reportPrivateUsage]
    shapes_only,
    singular,
)

DEFAULT_RECORDS = 12
ORDER = ("GET", "POST", "PUT", "PATCH", "DELETE")
MAX_SHOWN = 4000  # characters of a sample or an example shown to a person
MAX_ROWS = 400  # fields of one request listed


def _prefix(path: str) -> str:
    """The part of a path that operations are grouped under when they keep nothing: its
    first name, or the first two under a common first one such as /api."""
    parts = [s for s in _segments(path) if not _is_param(s)]
    if not parts:
        return "/"
    if parts[0] in ("api", "v1", "v2", "v3") and len(parts) > 1:
        return f"/{parts[0]}/{parts[1]}"
    return f"/{parts[0]}"


def _limits(doc: Any) -> dict[tuple[str, str], str]:
    """Operations whose description asks for what a described service does not do: a file
    upload, or an answer that is a stream."""
    reader = _Reader(doc if isinstance(doc, dict) else {}, "the description")
    found: dict[tuple[str, str], str] = {}
    paths = doc.get("paths") if isinstance(doc, dict) else None
    for path, item in (paths or {}).items():
        if not isinstance(item, dict):
            continue
        for method in METHODS:
            raw = item.get(method)
            if not isinstance(raw, dict):
                continue
            try:
                body = reader.deref(raw.get("requestBody"))
                answers = [reader.deref(r) for r in (raw.get("responses") or {}).values()]
            except MirrorError:  # a broken reference: the compiler reports it
                continue
            sent = body.get("content") if isinstance(body, dict) else None
            kinds = [str(k).lower() for k in sent] if isinstance(sent, dict) else []
            if (
                kinds
                and not any("json" in k for k in kinds)
                and any("multipart" in k or "octet-stream" in k for k in kinds)
            ):
                found[(method.upper(), str(path))] = "upload"
            for answer in answers:
                given = answer.get("content") if isinstance(answer, dict) else None
                if isinstance(given, dict) and any("event-stream" in str(k) for k in given):
                    found[(method.upper(), str(path))] = "stream"
    return found


def _answer(op: dict[str, Any]) -> str:
    """How an operation answers: with what the admin fixed, a record, a list of records,
    a value of the declared shape, or an empty body."""
    if op.get("answer") is not None:
        return "fixed"
    return {"record": "record", "list": "list", "sample": "shape"}.get(op["returns"], "empty")


def _behaviour(op: dict[str, Any]) -> str:
    if op.get("answer") is not None:
        return "answer"
    return "record" if op.get("set") or op.get("transitions") else ""


def _refers(collections: dict[str, dict[str, Any]]) -> dict[str, list[dict[str, str]]]:
    """Fields of one group that, by their name, hold a record of another: `environment`
    or `environment_id` in a group beside one called `environments`. A reading of names
    only: the description does not say it, and the service does not check it."""
    by_one: dict[str, list[str]] = {}
    for label in collections:
        by_one.setdefault(singular(label.split("-")[-1]), []).append(label)
        by_one.setdefault(singular(label), []).append(label)
    out: dict[str, list[dict[str, str]]] = {}
    for label, c in collections.items():
        own = {c["id"], (c.get("parent") or {}).get("field")}
        for name in (c["schema"].get("properties") or {}) if c.get("schema") else []:
            if name in own:
                continue
            words = _words(str(name))
            if words and words[-1] in ("id", "ids", "key", "name"):
                words = words[:-1]
            if not words:
                continue
            exact = [x for x in by_one.get("-".join(words), []) if x != label]
            loose = sorted({x for x in by_one.get(singular(words[-1]), []) if x != label})
            target = exact[0] if len(set(exact)) == 1 else loose[0] if len(loose) == 1 else None
            inside_me = target and (collections[target].get("parent") or {}).get("collection")
            if (
                target
                and inside_me != label
                and target != (c.get("parent") or {}).get("collection")
            ):
                out.setdefault(label, []).append({"field": str(name), "group": target})
    return out


def overview(doc: Any, compiled: dict[str, Any]) -> dict[str, Any]:
    """The whole system at a glance: its groups of records, the path groups that keep
    nothing, and every operation in a line."""
    collections: dict[str, dict[str, Any]] = compiled["collections"]
    wanted = compiled.get("wanted") or {}
    counts = wanted.get("counts") or {}
    given = {**(wanted.get("given") or {}), **(wanted.get("start") or {})}
    limits = _limits(doc)
    refers = _refers(collections)
    operations: list[dict[str, Any]] = []
    for op in compiled["operations"]:
        group = op["collection"] or _prefix(op["path"])
        operations.append(
            {
                "id": op["id"],
                "method": op["method"],
                "path": op["path"],
                "role": op["role"],
                "group": group,
                "keeps": op["collection"] is not None,
                "checks": op["request"] is not None,
                "answer": _answer(op),
                "limit": limits.get((op["method"], op["path"]), ""),
                "behaviour": _behaviour(op),
            }
        )
    groups: list[dict[str, Any]] = []
    for label, c in collections.items():
        mine = [o for o in operations if o["group"] == label and o["keeps"]]
        groups.append(
            {
                "name": label,
                "path": c["path"],
                "parent": (c.get("parent") or {}).get("collection") or "",
                "operations": len(mine),
                "methods": [m for m in ORDER if any(o["method"] == m for o in mine)],
                "records": len(given[label])
                if label in given and label not in counts
                else int(counts.get(label, DEFAULT_RECORDS)),
                "fields": len(c["schema"].get("properties") or {}),
                "refers": refers.get(label, []),
            }
        )
    groups.sort(key=lambda g: (-g["operations"], g["name"]))
    loose: dict[str, list[dict[str, Any]]] = {}
    for o in operations:
        if not o["keeps"]:
            loose.setdefault(o["group"], []).append(o)
    paths = [
        {
            "prefix": prefix,
            "operations": len(found),
            "checks": sum(1 for o in found if o["checks"]),
            "empty": sum(1 for o in found if o["answer"] == "empty"),
        }
        for prefix, found in sorted(loose.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    ]
    examples = [0]

    def count(_at: tuple[str, ...], _value: Any, _field: str) -> bool:
        examples[0] += 1
        return False

    shapes_only(doc, None, "", count)
    return {
        "title": compiled["title"],
        "spec": compiled.get("source", ""),
        "operations": operations,
        "groups": groups,
        "paths": paths,
        "counts": {
            "operations": len(operations),
            "groups": len(groups),
            "keeps": sum(1 for o in operations if o["keeps"]),
            "shape_only": sum(1 for o in operations if not o["keeps"]),
            "checks": sum(1 for o in operations if o["checks"]),
            "empty": sum(1 for o in operations if o["answer"] == "empty"),
            "unsupported": sum(1 for o in operations if o["limit"]),
            "behaviours": sum(1 for o in operations if o["behaviour"]),
            "examples": examples[0],
        },
    }


def _kind(schema: dict[str, Any]) -> str:
    kind = str(schema.get("type") or "")
    words = {
        "string": "Text",
        "integer": "Whole number",
        "number": "Number",
        "boolean": "Yes or no",
        "object": "Object",
        "array": "List",
    }.get(kind, "Any value")
    if kind == "array":
        of = _kind(schema.get("items") or {}).lower()
        return f"List of {of}" if schema.get("items") else "List"
    form = str(schema.get("format") or "")
    if kind == "string" and form in ("date", "date-time", "uuid", "email", "uri"):
        words = {
            "date": "Date",
            "date-time": "Date and time",
            "uuid": "Identifier (UUID)",
            "email": "Email address",
            "uri": "Address",
        }[form]
    return words


def _rule(schema: dict[str, Any]) -> str:
    said: list[str] = []
    if schema.get("enum"):
        said.append("one of " + ", ".join(str(e) for e in schema["enum"][:12]))
    if "minimum" in schema:
        said.append(f"at least {schema['minimum']}")
    if "maximum" in schema:
        said.append(f"at most {schema['maximum']}")
    if "minLength" in schema:
        said.append(f"at least {schema['minLength']} characters")
    if "maxLength" in schema:
        said.append(f"at most {schema['maxLength']} characters")
    if schema.get("readOnly"):
        said.append("set by the service")
    return "; ".join(said)


def _rows(schema: dict[str, Any], depth: int = 0, out: list[dict[str, Any]] | None = None) -> Any:
    """A request's fields, one to a row, each field of an object under it."""
    rows: list[dict[str, Any]] = [] if out is None else out
    needed = set(schema.get("required") or [])
    for name, prop in (schema.get("properties") or {}).items():
        if len(rows) >= MAX_ROWS or depth > 5:
            break
        rows.append(
            {
                "name": str(name),
                "depth": depth,
                "kind": _kind(prop),
                "required": name in needed and not prop.get("readOnly"),
                "rule": _rule(prop),
            }
        )
        inner = prop.get("items") if prop.get("type") == "array" else prop
        if isinstance(inner, dict) and inner.get("properties"):
            _rows(inner, depth + 1, rows)
    return rows


def _shown(value: Any) -> str:
    text = json.dumps(value, indent=2, ensure_ascii=False)
    return text if len(text) <= MAX_SHOWN else text[:MAX_SHOWN] + "\n…"


def _has_example(schema: Any) -> bool:
    """Whether a shape gives an example, for itself or for any field in it."""
    if not isinstance(schema, dict):
        return False
    if "example" in schema:
        return True
    inner = [*(schema.get("properties") or {}).values(), schema.get("items")]
    return any(_has_example(part) for part in inner)


def detail(doc: Any, compiled: dict[str, Any], op_id: str) -> dict[str, Any] | None:
    """One operation: what a request must carry, and what the agent gets back."""
    op = next((o for o in compiled["operations"] if o["id"] == op_id), None)
    if op is None:
        return None
    rng = random.Random(0)  # noqa: S311 - a sample to read, the same each time
    request = op["request"]
    answer = _answer(op)
    collection = compiled["collections"].get(op["collection"] or "")
    sample: Any = None
    if answer == "fixed":
        sample = op["answer"].get("body")
    elif answer == "shape":
        sample = server.sample(op["response"] or {}, rng)
    elif answer in ("record", "list") and collection and collection["schema"].get("properties"):
        sample = server.sample(collection["schema"], rng)
    surface = next((s for s in compiled["surfaces"] if s["id"] == op_id), {})
    return {
        "id": op["id"],
        "method": op["method"],
        "path": op["path"],
        "sentence": surface.get("sentence", ""),
        "role": op["role"],
        "group": op["collection"] or _prefix(op["path"]),
        "keeps": op["collection"] is not None,
        "checks": request is not None,
        "fields": _rows(request) if request else [],
        "request_sample": _shown(server.sample(request, rng)) if request else "",
        "query": list(op.get("query") or []),
        "answer": answer,
        "status": int(op["answer"]["status"]) if answer == "fixed" else int(op["status"]),
        "refuses_with": int(op["invalid"]),
        "sample": "" if sample is None else _shown(sample),
        "has_example": answer == "shape" and _has_example(op["response"]),
        "limit": _limits(doc).get((op["method"], op["path"]), ""),
        "behaviour": {
            "set": dict(op.get("set") or {}),
            "transitions": dict(op.get("transitions") or {}),
            "answer": None if op.get("answer") is None else _shown(op["answer"].get("body")),
            "status": None if op.get("answer") is None else int(op["answer"]["status"]),
        },
    }


def _place(at: tuple[str, ...]) -> str:
    """Where an example is, in words a person can find it by."""
    if len(at) >= 3 and at[0] == "paths" and at[2] in METHODS:
        rest = at[3:]
        part = "the request" if "requestBody" in rest else ""
        if "responses" in rest:
            code = (
                rest[rest.index("responses") + 1] if len(rest) > rest.index("responses") + 1 else ""
            )
            part = f"the answer {code}".strip()
        if "parameters" in rest:
            part = "a parameter"
        fields = [rest[i + 1] for i, s in enumerate(rest[:-1]) if s == "properties"]
        tail = f", field {'.'.join(fields)}" if fields else ""
        return f"{at[2].upper()} {at[1]}: {part or 'the operation'}{tail}"
    if len(at) >= 3 and at[0] == "components":
        fields = [at[i + 1] for i, s in enumerate(at[:-1]) if s == "properties" and i >= 3]
        return ".".join([at[2], *fields])
    return "/".join(at[:-1])


def _why(value: Any, field: str, reason: Callable[[str, str], str]) -> str:
    """Why an example is not kept: the first part of it that looks like a secret or like
    a person's details. Empty when nothing in it does."""
    if isinstance(value, str):
        found = reason(value, field)
        return f"{found} (field {field})" if found and field else found
    if isinstance(value, dict):
        for name, inner in value.items():
            found = _why(inner, str(name), reason)
            if found:
                return found
    if isinstance(value, list):
        for inner in value:
            found = _why(inner, field, reason)
            if found:
                return found
    return ""


def with_examples(
    doc: Any, unwanted: Any, reason: Callable[[str, str], str]
) -> tuple[Any, list[dict[str, str]]]:
    """A description with its shapes and its examples, and what was decided for each
    example. One is left out when any part of it looks like a secret or like a person's
    details (`reason(value, field)` says which); the rest are kept as they are."""
    found: list[dict[str, str]] = []

    def judge(at: tuple[str, ...], value: Any, field: str) -> bool:
        why = _why(value, field, reason)
        text = json.dumps(value, ensure_ascii=False)
        found.append(
            {
                "where": _place(at),
                "value": "" if why else (text if len(text) <= 300 else text[:300] + "…"),
                "left_out": why,
            }
        )
        return not why

    return shapes_only(doc, unwanted, "", judge), found
