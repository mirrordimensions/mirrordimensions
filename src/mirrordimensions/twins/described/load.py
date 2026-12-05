# SPDX-License-Identifier: Apache-2.0
"""Read a described system's files from its world's folder (decision 0034): the
description, and any records the admin supplied. Only files inside the folder are read."""

# Descriptions and records are untyped.
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false

from __future__ import annotations

import json
import threading
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from mirrordimensions.config.openapi import as_openapi3
from mirrordimensions.config.plain import as_json
from mirrordimensions.errors import MirrorError
from mirrordimensions.twins.described import records
from mirrordimensions.twins.described.spec import apply_behavior, compile_spec

if TYPE_CHECKING:
    from mirrordimensions.world.model import World

# A vendor's description of a whole product runs to tens of megabytes (decision 0043).
MAX_BYTES = 64_000_000


def _inside(root: Path, name: str, app_id: str) -> Path:
    path = (root / name).resolve()
    if not path.is_relative_to(root.resolve()):
        raise MirrorError(
            f"{app_id} names {name}, outside the world's folder.",
            "A described system's files are kept with the world, so the world can be rebuilt.",
            "Copy the file into the world's folder (specs/ is the usual place) and name it there.",
        )
    if not path.is_file():
        raise MirrorError(
            f"{app_id} names {name}, which is not in the world's folder.",
            f"Looked for {path}.",
            "Put the file there, or fix its name in mirror.yaml.",
        )
    if path.stat().st_size > MAX_BYTES:
        raise MirrorError(
            f"{name} is larger than {MAX_BYTES // 1_000_000} MB.",
            "A description or a file of records that large is not read.",
            "Trim it to the operations and records the agent's work needs.",
        )
    return path


def read_document(path: Path) -> Any:
    """A YAML or JSON file as data. Nothing in it is run. A Swagger 2.0 description is
    given as the OpenAPI 3 one it corresponds to, so every reader sees one form."""
    text = path.read_text(encoding="utf-8", errors="replace")
    try:
        if path.suffix.lower() == ".json":
            return as_openapi3(json.loads(text))
        return as_openapi3(as_json(YAML(typ="safe").load(text)))
    except (ValueError, YAMLError) as exc:
        raise MirrorError(
            f"{path.name} could not be read.",
            str(exc).splitlines()[0][:200],
            "It must be YAML or JSON.",
        ) from exc


@lru_cache(maxsize=16)
def _parsed(path: str, changed: int, size: int) -> Any:
    return read_document(Path(path))


_READING = threading.Lock()


def _description(path: Path) -> Any:
    """A description as data, read once for each version of the file. A large one takes
    seconds to read, and a world's definition is checked on every page the portal shows.
    What is returned is shared: it is compiled from, and never changed."""
    at = path.stat()
    with _READING:  # two pages asking at once wait for one reading, not one each
        return _parsed(str(path), at.st_mtime_ns, at.st_size)


def document(root: Path, app_id: str, described: dict[str, Any]) -> Any:
    """A described system's description as data. Shared: read it, never change it."""
    return _description(_inside(root, str(described["spec"]), app_id))


def _belonging(
    c: dict[str, Any], app_id: str, collection: str, file: Any, rows: list[Any]
) -> list[dict[str, Any]]:
    """Records given for a collection, each tied to the record above it where the
    collection lives under another: by the field that names it, or a `_parent` value.
    One with neither would belong to nothing and be listed nowhere."""
    out = [dict(r) for r in rows if isinstance(r, dict)]
    parent = c.get("parent")
    if not parent:
        return out
    field = parent.get("field") or "_parent"
    for r in out:
        ref = r.get(field, r.get("_parent"))
        if ref is None:
            raise MirrorError(
                f"{app_id} has a record for {collection!r} in {file} that belongs to no "
                f"{parent['collection']!r} record.",
                f"{collection} lives under {parent['collection']}, and a record is listed "
                "only through the one it belongs to.",
                f"Give each record a {field!r} holding the id of its {parent['collection']} "
                "record.",
            )
        r["_parent"] = str(ref)
    return out


def load(root: Path, app_id: str, described: dict[str, Any]) -> dict[str, Any]:
    """A described system as compiled, with what its records are to be made from."""
    name = str(described["spec"])
    compiled = compile_spec(_description(_inside(root, name, app_id)), name)
    apply_behavior(compiled, list(described.get("behavior") or []), app_id)
    known = sorted(compiled["collections"])
    given: dict[str, list[dict[str, Any]]] = {}
    for collection, file in dict(described.get("data") or {}).items():
        rows = read_document(_inside(root, str(file), app_id))
        if collection not in compiled["collections"] or not isinstance(rows, list):
            raise MirrorError(
                f"{app_id} has records for {collection!r} in {file}, which cannot be used.",
                "The file must be a list of records, for one of: " + ", ".join(known),
                "Fix the collection's name or the file.",
            )
        given[str(collection)] = _belonging(
            compiled["collections"][collection], app_id, str(collection), file, rows
        )
    start: dict[str, list[dict[str, Any]]] = {}
    for collection, file in dict(described.get("start") or {}).items():
        rows = read_document(_inside(root, str(file), app_id))
        if collection not in compiled["collections"] or not isinstance(rows, list):
            raise MirrorError(
                f"{app_id} starts {collection!r} from {file}, which cannot be used.",
                "The file must be a list of records, for one of: " + ", ".join(known),
                "Fix the collection's name or the file.",
            )
        if compiled["collections"][collection].get("parent"):
            raise MirrorError(
                f"{app_id} starts {collection!r} from {file}, but it lives under another record.",
                "start: completes the records of a collection that stands alone.",
                "Give them under data: instead, each with the id of the record it belongs to.",
            )
        start[str(collection)] = [dict(r) for r in rows if isinstance(r, dict)]
    counts = {str(k): int(v) for k, v in dict(described.get("records") or {}).items()}
    unknown = sorted(set(counts) - set(known))
    if unknown:
        raise MirrorError(
            f"{app_id} asks for records in {unknown[0]!r}, which its description does not hold.",
            "Its collections are: " + ", ".join(known),
            "Fix the name under records: in mirror.yaml.",
        )
    compiled["source"] = name
    compiled["wanted"] = {"counts": counts, "given": given, "start": start}
    compiled["role"] = described.get("role")
    compiled["records"] = dict(given)
    return compiled


def with_records(compiled: dict[str, Any], world: World | None, seed: int, app_id: str) -> None:
    """Fill in the starting records, now that the world's people and history are known."""
    wanted = compiled.get("wanted") or {}
    compiled["records"] = records.generate(
        compiled,
        world,
        seed,
        app_id,
        wanted.get("counts"),
        wanted.get("given"),
        wanted.get("start"),
    )
