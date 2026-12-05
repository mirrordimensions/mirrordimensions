# SPDX-License-Identifier: Apache-2.0
"""Read an OpenAPI 3 description, or a Swagger 2.0 one, into what a described service
needs (decision 0034):
its collections of records, each operation's part in them, and the surfaces the gateway
knows it by.

A description gives shapes, not behaviour. What can be inferred from paths is: a path that
lists or creates (`/tickets`) with a path for one of them beside it (`/tickets/{id}`) is a
collection, and its operations create, read, change and delete records. Every other
operation answers with a value of the shape its response declares. Nothing is fetched: a
reference that leaves the file is refused. A reference to something the file does not hold
is read as a shape that says nothing, and is reported.
"""

# An OpenAPI document is untyped JSON.
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false

from __future__ import annotations

import re
from typing import Any

from mirrordimensions.config.openapi import as_openapi3
from mirrordimensions.errors import MirrorError

METHODS = ("get", "post", "put", "patch", "delete")
KEPT = (
    "type",
    "format",
    "enum",
    "required",
    "example",
    "default",
    "readOnly",
    "writeOnly",
    "nullable",
    "minimum",
    "maximum",
    "minLength",
    "maxLength",
)
LIMITS = ("limit", "per_page", "perPage", "page_size", "pageSize", "size", "max_results")
OFFSETS = ("offset", "skip", "start")
PAGES = ("page", "page_number", "pageNumber")
MAX_OPERATIONS = 1_000_000


def _refuse(what: str, why: str) -> MirrorError:
    return MirrorError(
        what, why, "Fix the description, or leave the system out. See docs/described-systems.md."
    )


class _Reader:
    def __init__(self, doc: dict[str, Any], name: str) -> None:
        self.doc = doc
        self.name = name
        self.missing: set[str] = set()

    def deref(self, node: Any, seen: tuple[str, ...] = ()) -> Any:
        """A node with a local reference followed. One that leaves the file is refused."""
        while isinstance(node, dict) and "$ref" in node:
            ref = str(node["$ref"])
            if not ref.startswith("#/"):
                raise MirrorError(
                    f"{self.name} refers to {ref}, outside the file.",
                    "A description is read from one file; nothing else is opened or fetched. "
                    "This one is split across several.",
                    "Use a version of it bundled into one file, if its publisher offers one. "
                    "See docs/described-systems.md.",
                )
            if ref in seen:
                return {}
            seen = (*seen, ref)
            target: Any = self.doc
            for part in ref[2:].split("/"):
                part = part.replace("~1", "/").replace("~0", "~")
                target = target.get(part) if isinstance(target, dict) else None
            if target is None:
                # A slip in the file: what it names is read as a shape that says nothing.
                self.missing.add(ref)
                return {}
            node = target
        return node

    def schema(self, node: Any, depth: int = 0, seen: tuple[str, ...] = ()) -> dict[str, Any]:
        """A schema with its references followed and only what the service uses kept."""
        if depth > 8 or not isinstance(node, dict):
            return {}
        if "$ref" in node:
            ref = str(node["$ref"])
            if ref in seen:
                return {}  # a shape that holds itself: one level is enough
            seen = (*seen, ref)
            node = self.deref(node)
            if not isinstance(node, dict):
                return {}
        out: dict[str, Any] = {}
        for part in node.get("allOf") or []:
            merged = self.schema(part, depth + 1, seen)
            props = {**out.get("properties", {}), **merged.get("properties", {})}
            needed = [*out.get("required", []), *merged.get("required", [])]
            out.update(merged)
            if props:
                out["properties"] = props
            if needed:
                out["required"] = sorted(set(needed))
        for choice in ("oneOf", "anyOf"):
            branches = node.get(choice)
            if isinstance(branches, list) and branches and not out:
                # A branch that is only null makes the value nullable; the first other one
                # gives its shape.
                null = [b for b in branches if isinstance(b, dict) and b.get("type") == "null"]
                rest = [b for b in branches if b not in null]
                out.update(self.schema((rest or branches)[0], depth + 1, seen))
                if null and rest:
                    out["nullable"] = True
        for key in KEPT:
            if key in node:
                out[key] = node[key]
        kind = out.get("type")
        if isinstance(kind, list):  # 3.1: ["string", "null"]
            real = [k for k in kind if k != "null"]
            out["type"] = real[0] if real else "string"
            if "null" in kind:
                out["nullable"] = True
        if isinstance(node.get("properties"), dict):
            out["properties"] = {
                **out.get("properties", {}),
                **{str(k): self.schema(v, depth + 1, seen) for k, v in node["properties"].items()},
            }
            out.setdefault("type", "object")
        if "items" in node:
            out["items"] = self.schema(node["items"], depth + 1, seen)
            out.setdefault("type", "array")
        if node.get("additionalProperties") is False:
            out["additionalProperties"] = False
        return out

    def body(self, node: Any) -> dict[str, Any] | None:
        """The JSON schema of a request body or a response, if it has one."""
        node = self.deref(node)
        if not isinstance(node, dict):
            return None
        content = node.get("content")
        if not isinstance(content, dict):
            return None
        for kind, media in content.items():
            if "json" in str(kind) and isinstance(media, dict) and "schema" in media:
                schema = self.schema(media["schema"])
                shown = _media_example(self, media)
                if shown is not None and "example" not in schema:
                    schema = {**schema, "example": shown}
                return schema
        return None


def _media_example(reader: _Reader, media: dict[str, Any]) -> Any:
    """The example a request body or a response gives beside its schema, if it gives one:
    `example`, or the first of `examples`."""
    if "example" in media:
        return media["example"]
    named = media.get("examples")
    if isinstance(named, dict):
        for one in named.values():
            one = reader.deref(one)
            if isinstance(one, dict) and "value" in one:
                return one["value"]
    return None


def _segments(path: str) -> list[str]:
    return [s for s in path.split("/") if s]


def _is_param(segment: str) -> bool:
    return segment.startswith("{") and segment.endswith("}")


def _words(name: str) -> list[str]:
    return [w.lower() for w in re.findall(r"[A-Za-z][a-z0-9]*|[0-9]+", name)]


def singular(name: str) -> str:
    word = name.lower()
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("ses", "xes", "zes", "ches", "shes")) and len(word) > 4:
        return word[:-2]
    if word.endswith("s") and not word.endswith("ss") and len(word) > 2:
        return word[:-1]
    return word


def _success(responses: dict[str, Any]) -> tuple[int, Any]:
    """The lowest success status an operation declares, and that response."""
    # A description read from YAML may give a status as a number: both are looked for.
    by_code = {str(code): answer for code, answer in responses.items()}
    found = sorted(int(code) for code in by_code if code.isdigit() and code[0] == "2")
    if found:
        return found[0], by_code[str(found[0])]
    if "default" in responses:
        return 200, responses["default"]
    return 200, None


def _list_shape(schema: dict[str, Any] | None) -> tuple[bool, str | None, dict[str, Any]]:
    """Whether a response is a list of records: (yes, the property that holds them when
    they come wrapped, the shape of one)."""
    if not schema:
        return False, None, {}
    if schema.get("type") == "array":
        return True, None, schema.get("items") or {}
    for name, prop in (schema.get("properties") or {}).items():
        if prop.get("type") == "array" and (prop.get("items") or {}).get("type") == "object":
            return True, str(name), prop["items"]
    return False, None, {}


def _id_field(schema: dict[str, Any], param: str, name: str) -> str:
    props = schema.get("properties") or {}
    one = singular(name)
    wanted = [param, "id", f"{one}_id", f"{one}Id", "uuid", "key", "number", "slug", "name"]
    wanted += ["_".join(_words(param))]
    for candidate in wanted:
        if candidate in props:
            return candidate
    return "id"


def _parent_field(schema: dict[str, Any], param: str, parent: str, own: str = "") -> str | None:
    props = schema.get("properties") or {}
    one = singular(parent)
    for candidate in (param, "_".join(_words(param)), f"{one}_id", f"{one}Id", one):
        if candidate in props and candidate != own:  # the record's own id is not its parent's
            return candidate
    return None


def _error_shape(reader: _Reader, doc: dict[str, Any]) -> dict[str, Any]:
    """How the service words an error: from the description's own error responses, where
    it declares any, else a plain object with a code and a message."""
    for item in (doc.get("paths") or {}).values():
        for method in METHODS:
            op = (item or {}).get(method) if isinstance(item, dict) else None
            for code, response in ((op or {}).get("responses") or {}).items():
                if not (str(code).startswith(("4", "5")) or code == "default"):
                    continue
                schema = reader.body(response)
                props = (schema or {}).get("properties") or {}
                if not props:
                    continue
                wrap = None
                if len(props) == 1 and next(iter(props.values())).get("type") == "object":
                    wrap = next(iter(props))
                    props = props[wrap].get("properties") or {}
                names = list(props)
                text = next(
                    (
                        n
                        for n in ("message", "detail", "error", "title", "description")
                        if n in names
                    ),
                    None,
                )
                code_name = next(
                    (n for n in ("code", "status", "type", "error") if n in names and n != text),
                    None,
                )
                if text:
                    kind = (props.get(code_name) or {}).get("type") if code_name else None
                    return {"wrap": wrap, "message": text, "code": code_name, "code_type": kind}
    return {"wrap": None, "message": "message", "code": "error", "code_type": "string"}


def _auth(reader: _Reader, doc: dict[str, Any]) -> dict[str, str]:
    schemes = ((doc.get("components") or {}).get("securitySchemes")) or {}
    used = bool(doc.get("security")) or any(
        (item.get(m) or {}).get("security")
        for item in (doc.get("paths") or {}).values()
        for m in METHODS
        if isinstance(item, dict)
    )
    for raw in schemes.values():
        scheme = reader.deref(raw)
        if not isinstance(scheme, dict):
            continue
        if scheme.get("type") == "apiKey" and scheme.get("in") == "header" and scheme.get("name"):
            return {"kind": "header", "header": str(scheme["name"])}
        if scheme.get("type") in ("http", "oauth2", "openIdConnect"):
            return {"kind": "bearer", "header": "Authorization"}
    return {"kind": "bearer" if used else "none", "header": "Authorization"}


def base_path(doc: dict[str, Any]) -> str:
    for server in doc.get("servers") or []:
        url = str((server or {}).get("url", ""))
        for var, spec in ((server or {}).get("variables") or {}).items():
            url = url.replace("{" + var + "}", str((spec or {}).get("default", "")))
        path = re.sub(r"^[a-z][a-z0-9+.-]*://[^/]*", "", url).rstrip("/")
        if path and not path.startswith("/"):
            path = "/" + path
        return path if re.fullmatch(r"(/[A-Za-z0-9._~-]+)*", path) else ""
    return ""


def compile_spec(doc: Any, name: str = "the description") -> dict[str, Any]:
    """A description as the service and the gateway use it. Deterministic: the same file
    gives the same result."""
    doc = as_openapi3(doc)
    if not isinstance(doc, dict) or not str(doc.get("openapi", "")).startswith("3."):
        raise _refuse(
            f"{name} is not an OpenAPI description.",
            "A described system is built from an OpenAPI 3.0 or 3.1 file, or a Swagger 2.0 "
            "one (YAML or JSON).",
        )
    reader = _Reader(doc, name)
    paths: dict[str, dict[str, Any]] = {}
    for route, entry in (doc.get("paths") or {}).items():
        entry = reader.deref(entry)  # a path may be kept elsewhere in the file
        if isinstance(entry, dict):
            paths[str(route)] = entry
    if not paths:
        raise _refuse(f"{name} describes no paths.", "There is nothing for a service to answer.")
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for path, item in sorted(paths.items()):
        shared = [reader.deref(p) for p in item.get("parameters") or []]
        for method in METHODS:
            raw = reader.deref(item.get(method))
            if not isinstance(raw, dict) or not raw:
                continue
            status, response = _success(raw.get("responses") or {})
            params = [*shared, *(reader.deref(p) for p in raw.get("parameters") or [])]
            query = [
                str(p["name"])
                for p in params
                if isinstance(p, dict) and p.get("in") == "query" and p.get("name")
            ]
            request = reader.body(raw.get("requestBody"))
            found[(method.upper(), path)] = {
                "id": str(raw.get("operationId") or ""),
                "summary": " ".join(str(raw.get("summary") or "").split())[:120],
                "method": method.upper(),
                "path": path,
                "status": status,
                "request": request,
                "response": reader.body(response),
                "query": query,
                "open": raw.get("security") == [],
                "declares": sorted(str(c) for c in (raw.get("responses") or {})),
            }
    if not found:
        raise _refuse(
            f"{name} describes no operations.", "There is nothing for a service to answer."
        )
    if len(found) > MAX_OPERATIONS:
        raise _refuse(
            f"{name} describes {len(found)} operations.",
            f"A described system holds up to {MAX_OPERATIONS}.",
        )

    # Collections: a path that lists or creates, with a path for one record beside it (or
    # that answers with a list).
    collections: dict[str, dict[str, Any]] = {}
    by_path: dict[str, str] = {}
    item_of: dict[str, str] = {}
    for path in sorted(paths, key=lambda p: (len(_segments(p)), p)):
        parts = _segments(path)
        if not parts or _is_param(parts[-1]):
            continue
        beside = next(
            (p for p in paths if _segments(p)[:-1] == parts and _is_param(_segments(p)[-1])), None
        )
        listing = found.get(("GET", path))
        creating = found.get(("POST", path))
        is_list, envelope, one = _list_shape(listing["response"] if listing else None)
        if not (beside or is_list):
            continue
        if not (listing or creating):
            continue
        # A path under one record of another collection is that record's own list.
        parent = None
        params_before = [s[1:-1] for s in parts if _is_param(s)]
        above = "/" + "/".join(parts[:-1])
        if above in item_of:
            parent = item_of[above]
        elif params_before:
            continue  # under a path that is no collection's record: an operation of its own
        label = parts[-1]
        if label in collections:
            label = (
                f"{singular(parent)}-{label}"
                if parent
                else "-".join(s for s in parts if not _is_param(s))
            )
        param = _segments(beside)[-1][1:-1] if beside else ""
        shapes = [
            (found.get(("GET", beside)) or {}).get("response") if beside else None,
            one or None,
            (creating or {}).get("response"),
            (creating or {}).get("request"),
        ]
        blank: dict[str, Any] = {"type": "object", "properties": {}}
        schema: dict[str, Any] = next((s for s in shapes if s and s.get("properties")), blank)
        ident = _id_field(schema, param, label)
        id_schema = (schema.get("properties") or {}).get(ident) or {}
        id_kind = (
            "integer"
            if id_schema.get("type") == "integer"
            else "uuid"
            if id_schema.get("format") == "uuid"
            else "string"
        )
        collections[label] = {
            "path": path,
            "item": beside,
            "param": param,
            "id": ident,
            "id_type": id_kind,
            "schema": schema,
            "envelope": envelope,
            "list_schema": listing["response"] if listing and envelope else None,
            "parent": (
                {
                    "collection": parent,
                    "param": params_before[-1],
                    "field": _parent_field(schema, params_before[-1], parent, ident),
                }
                if parent
                else None
            ),
        }
        by_path[path] = label
        if beside:
            item_of[beside] = label

    operations: list[dict[str, Any]] = []
    surfaces: list[dict[str, Any]] = []
    base = base_path(doc)
    used: set[str] = set()
    for (method, path), op in found.items():
        role, collection = "other", None
        if path in by_path:
            collection = by_path[path]
            role = {"GET": "list", "POST": "create"}.get(method, "other")
        elif path in item_of:
            collection = item_of[path]
            role = {"GET": "read", "PUT": "replace", "PATCH": "update", "DELETE": "delete"}.get(
                method, "action"
            )
        else:
            under = next(
                (p for p in sorted(item_of, key=len, reverse=True) if path.startswith(p + "/")),
                None,
            )
            if under:
                collection, role = item_of[under], "action"
        if role == "other":
            collection = None
        ident = op["id"] or f"{method.lower()}-" + "-".join(s.strip("{}") for s in _segments(path))
        ident = re.sub(r"[^A-Za-z0-9._-]", "-", ident)
        while ident in used:
            ident += "-2"
        used.add(ident)
        c = collections.get(collection or "")
        returns = "sample"
        if role in ("read", "create", "replace", "update") or (
            role == "action" and c and op["response"] == c["schema"]
        ):
            returns = "record"
        elif role == "list":
            returns = "list"
        elif op["response"] is None:
            returns = "nothing"
        if role == "delete" and op["response"] is None:
            returns = "nothing"
        limit = next((q for q in op["query"] if q in LIMITS), None)
        operations.append(
            {
                "id": ident,
                "method": method,
                "path": path,
                "role": role,
                "collection": collection,
                "status": 201
                if role == "create" and op["status"] == 200 and "201" in op["declares"]
                else op["status"],
                "request": op["request"] if method in ("POST", "PUT", "PATCH") else None,
                "response": op["response"],
                "returns": returns,
                "query": op["query"],
                "open": op["open"],
                "limit": limit,
                "offset": next((q for q in op["query"] if q in OFFSETS), None),
                "page": next((q for q in op["query"] if q in PAGES), None),
                "invalid": 422 if "422" in op["declares"] and "400" not in op["declares"] else 400,
                "set": {},
                "transitions": {},
            }
        )
        thing = singular(collection) if collection else ""
        sentence = op["summary"] or {
            "list": f"Lists {collection}",
            "create": f"Creates a {thing}",
            "read": f"Reads {thing} {{{(c or {}).get('param', '')}}}",
            "replace": f"Replaces {thing} {{{(c or {}).get('param', '')}}}",
            "update": f"Changes {thing} {{{(c or {}).get('param', '')}}}",
            "delete": f"Deletes {thing} {{{(c or {}).get('param', '')}}}",
        }.get(role, f"{method} {path}")
        surface: dict[str, Any] = {
            "id": ident,
            "kind": "endpoint",
            "match": {"method": method, "path": base + path},
            "sentence": sentence.replace("{}", "").strip(),
        }
        if c and role in ("read", "replace", "update", "delete", "action") and c["param"]:
            surface["resource"] = f"{collection}:{{{c['param']}}}"
            surface["access"] = "read" if method == "GET" else "write"
        elif c and role == "create":
            surface["resource"] = collection
            surface["access"] = "write"
        elif c and role == "list":
            surface["resource"] = collection
            surface["access"] = "read"
            surface["output"] = {
                "exposes": {
                    "each": f"{c['envelope']}.[]" if c["envelope"] else "[]",
                    "resource": f"{collection}:{{{c['id']}}}",
                }
            }
        surfaces.append(surface)
    # The most exact path first: /tickets/search before /tickets/{id}.
    order = sorted(
        range(len(surfaces)),
        key=lambda i: (
            sum(1 for s in _segments(operations[i]["path"]) if _is_param(s)),
            -len(_segments(operations[i]["path"])),
            operations[i]["path"],
            operations[i]["method"],
        ),
    )
    info = doc.get("info") or {}
    return {
        "title": " ".join(str(info.get("title") or name).split())[:80],
        "base_path": base,
        "auth": _auth(reader, doc),
        "error": _error_shape(reader, doc),
        "collections": collections,
        "operations": [operations[i] for i in order],
        "surfaces": [surfaces[i] for i in order],
        # References to something the file does not hold: each was read as an unknown shape.
        "unresolved": sorted(reader.missing),
    }


# What a description holds beyond shapes: prose, sample values and who to write to.
LEFT_OUT = ("description", "contact", "license", "termsOfService", "externalDocs", "tags")
LEFT_OUT += ("example", "examples")  # pyright: ignore[reportConstantRedefinition]


def shapes_only(
    node: Any,
    unwanted: Any = None,
    key: str = "",
    examples: Any = None,
    at: tuple[str, ...] = (),
    field: str = "",
) -> Any:
    """A description with only its shapes: paths, operations, parameters and schemas.
    Prose, examples, contacts and vendor extensions are left out, and so is any value
    `unwanted(value, key)` says to drop (a default that looks like a secret or a person).
    What is left compiles to the same service, less the examples.

    `examples(at, value, field)` is asked about each example, where it is given: one it
    says yes to is kept as it is. `at` is where the example is in the file, and `field`
    the record's field it is an example of, if it is one field's."""
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        for name, value in node.items():
            name = str(name)
            here = (*at, name)
            # Inside `properties`, the names are the record's own fields: all are kept.
            if key != "properties" and name in ("example", "examples") and examples is not None:
                if examples(here, value, field):
                    out[name] = value
                continue
            if key != "properties" and (name in LEFT_OUT or name.startswith("x-")):
                continue
            if isinstance(value, str) and unwanted is not None and unwanted(value, name):
                continue
            out[name] = shapes_only(
                value, unwanted, name, examples, here, name if key == "properties" else field
            )
        return out
    if isinstance(node, list):
        return [
            shapes_only(v, unwanted, key, examples, (*at, str(i)), field)
            for i, v in enumerate(node)
            if not (isinstance(v, str) and unwanted is not None and unwanted(v, key))
        ]
    return node


def apply_behavior(compiled: dict[str, Any], behavior: list[dict[str, Any]], name: str) -> None:
    """Add what the admin says an operation does beyond its shape: fields it sets and the
    changes of a field's value it allows, on a record; or, for an operation that keeps
    nothing, the answer it gives."""
    by_id = {op["id"]: op for op in compiled["operations"]}
    by_line = {f"{op['method']} {op['path']}": op for op in compiled["operations"]}
    for entry in behavior:
        on = str(entry.get("on", ""))
        op = by_id.get(on) or by_line.get(on)
        if op is None:
            raise MirrorError(
                f"{name} has behaviour for {on!r}, which its description does not hold.",
                "An entry names an operation by its operationId, or as METHOD /path.",
                "Use one of: " + ", ".join(sorted(by_id)[:12]),
            )
        answers = entry.get("answer") is not None or entry.get("status") is not None
        on_record = bool(entry.get("set") or entry.get("transitions"))
        if answers and (op["collection"] is not None or on_record):
            raise MirrorError(
                f"{name} gives an answer for {on!r}, which acts on a record.",
                "A fixed answer is for an operation that keeps nothing. One that acts on a "
                "record answers with the record.",
                "Use set: or transitions: for it, or name an operation that keeps nothing.",
            )
        if answers:
            status = int(entry.get("status") or op["status"])
            if not 200 <= status <= 599:
                raise MirrorError(
                    f"{name} answers {on!r} with status {status}.",
                    "A status is a number from 200 to 599.",
                    "Fix status: under behavior: in mirror.yaml.",
                )
            op["answer"] = {"status": status, "body": entry.get("answer")}
            continue
        if op["collection"] is None:
            raise MirrorError(
                f"{name} has behaviour for {on!r}, which acts on no record.",
                "set: and transitions: act on the fields of a record in a collection.",
                "Give this operation an answer: instead, or name an operation on a record.",
            )
        op["set"] = dict(entry.get("set") or {})
        op["transitions"] = {
            str(field): {str(a): [str(x) for x in b] for a, b in dict(moves).items()}
            for field, moves in dict(entry.get("transitions") or {}).items()
        }
