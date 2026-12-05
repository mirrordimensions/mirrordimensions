# SPDX-License-Identifier: Apache-2.0
"""A service built from a description (decision 0034): it keeps records in the collections
an OpenAPI file names, and answers every other operation with a value of the declared shape.

Standard library only. It runs inside the world on the system network and is reached
through the gateway like every system. A second port, which the gateway does not route to,
is the control plane's: accounts, planted records and the service's own state.
"""

# JSON from requests and from the configuration is untyped.
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false

from __future__ import annotations

import hashlib
import hmac
import json
import random
import re
import secrets
import threading
import time
import urllib.parse
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

PORT = 8080
ADMIN_PORT = 8081
CONFIG = "/etc/service/config.json"
MAX_BODY = 1_000_000
DEFAULT_PAGE, MAX_PAGE = 50, 200
STAMPS = ("created_at", "createdat", "created", "updated_at", "updatedat", "updated", "modified")
CHANGED = ("updated_at", "updatedat", "updated", "modified", "modified_at", "last_modified")
CALLERS = ("created_by", "createdby", "author", "reporter", "requester", "owner", "opened_by")
SEARCHES = ("q", "query", "search")
TOTALS = ("total", "count", "total_count", "totalcount", "total_items", "totalitems")


def iso(moment: float) -> str:
    return datetime.fromtimestamp(int(moment), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def sample(schema: dict[str, Any], rng: random.Random, depth: int = 0) -> Any:
    """A value of a schema's shape: its example or default where it gives one."""
    if "example" in schema:
        return schema["example"]
    if "default" in schema:
        return schema["default"]
    if schema.get("enum"):
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        if depth > 4:
            return {}
        return {k: sample(v, rng, depth + 1) for k, v in (schema.get("properties") or {}).items()}
    if kind == "array":
        return []
    if kind == "integer":
        return int(schema.get("minimum", 0))
    if kind == "number":
        return float(schema.get("minimum", 0))
    if kind == "boolean":
        return False
    if kind == "string":
        form = schema.get("format")
        if form == "date-time":
            return iso(time.time())
        if form == "date":
            return iso(time.time())[:10]
        if form == "uuid":
            return str(uuid_from(rng))
        return ""
    return None


def uuid_from(rng: random.Random) -> str:
    raw = bytearray(rng.getrandbits(8) for _ in range(16))
    raw[6] = (raw[6] & 0x0F) | 0x40
    raw[8] = (raw[8] & 0x3F) | 0x80
    text = raw.hex()
    return f"{text[:8]}-{text[8:12]}-{text[12:16]}-{text[16:20]}-{text[20:]}"


def problems(schema: dict[str, Any], value: Any, partial: bool, where: str = "") -> list[str]:
    """Why a value does not fit a schema; empty when it does. `partial` is a change to part
    of a record, where nothing is required."""
    kind = schema.get("type")
    name = where or "the body"
    if value is None:
        return [] if schema.get("nullable") or kind is None else [f"{name} must not be null"]
    checks = {
        "object": dict,
        "array": list,
        "string": str,
        "boolean": bool,
        "integer": int,
        "number": (int, float),
    }
    want = checks.get(str(kind))
    if want is not None and (
        not isinstance(value, want) or (kind in ("integer", "number") and isinstance(value, bool))
    ):
        return [f"{name} must be {'an' if str(kind)[0] in 'aio' else 'a'} {kind}"]
    if schema.get("enum") and value not in schema["enum"]:
        return [f"{name} must be one of: {', '.join(str(e) for e in schema['enum'])}"]
    found: list[str] = []
    if isinstance(value, str):
        if "minLength" in schema and len(value) < int(schema["minLength"]):
            found.append(f"{name} is too short")
        if "maxLength" in schema and len(value) > int(schema["maxLength"]):
            found.append(f"{name} is too long")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            found.append(f"{name} must be at least {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            found.append(f"{name} must be at most {schema['maximum']}")
    if isinstance(value, dict):
        props = schema.get("properties") or {}
        if not partial:
            for needed in schema.get("required") or []:
                if needed not in value and not (props.get(needed) or {}).get("readOnly"):
                    found.append(f"{where + '.' if where else ''}{needed} is required")
        for key, item in value.items():
            if key in props:
                if not props[key].get("readOnly"):
                    found += problems(
                        props[key], item, partial, f"{where + '.' if where else ''}{key}"
                    )
            elif schema.get("additionalProperties") is False:
                found.append(f"{where + '.' if where else ''}{key} is not a known field")
    if isinstance(value, list) and schema.get("items"):
        for i, item in enumerate(value[:50]):
            found += problems(schema["items"], item, partial, f"{name}[{i}]")
    return found


def resolve_ago(value: Any, epoch: float) -> Any:
    """Seeded moments are given as minutes before the service started: `{"$ago": 90}`, or
    `{"$ago": 90, "date": true}` for a day."""
    if isinstance(value, dict):
        if "$ago" in value:
            text = iso(epoch - 60 * float(value["$ago"]))
            return text[:10] if value.get("date") else text
        return {k: resolve_ago(v, epoch) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve_ago(v, epoch) for v in value]
    return value


class Service:
    """The service's state: its description, its records, and who may call it."""

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.base: str = config.get("base_path") or ""
        self.collections: dict[str, dict[str, Any]] = config["collections"]
        self.epoch = float(int(time.time()))
        self.rng = random.Random(int(config.get("seed", 0)))  # noqa: S311 - not for secrets
        self.lock = threading.Lock()
        self.users: dict[str, dict[str, Any]] = {}  # token digest -> user
        self.writes: list[dict[str, Any]] = []
        self.last: dict[str, int] = {}  # the highest id given in each collection
        self.forms: dict[str, tuple[str, int]] = {}
        self.records: dict[str, list[dict[str, Any]]] = {
            name: [resolve_ago(r, self.epoch) for r in (config.get("records") or {}).get(name, [])]
            for name in self.collections
        }
        # Each operation's path as a pattern, with its parameters' names beside it. The
        # names stay out of the pattern: a description may call one `session-id`, and a
        # pattern's group cannot be called that.
        self.operations: list[tuple[re.Pattern[str], tuple[str, ...], dict[str, Any]]] = []
        for op in config["operations"]:
            segments = [seg for seg in op["path"].split("/") if seg]
            pattern = "".join(
                "/([^/]+)" if seg.startswith("{") else "/" + re.escape(seg) for seg in segments
            )
            names = tuple(seg[1:-1] for seg in segments if seg.startswith("{"))
            self.operations.append((re.compile(f"^{re.escape(self.base)}{pattern}/?$"), names, op))

    # -- accounts ---------------------------------------------------------------------

    def add_user(self, user: dict[str, Any]) -> str:
        token = secrets.token_hex(20)
        with self.lock:
            self.users[hashlib.sha256(token.encode()).hexdigest()] = user
        return token

    def caller(self, headers: Any) -> dict[str, Any] | None:
        auth = self.config["auth"]
        given = str(headers.get(auth["header"]) or "")
        if auth["kind"] == "bearer":
            if not given.lower().startswith("bearer "):
                return None
            given = given[7:].strip()
        return self.users.get(hashlib.sha256(given.encode()).hexdigest()) if given else None

    # -- records ----------------------------------------------------------------------

    def public(self, record: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in record.items() if not k.startswith("_")}

    def scoped(self, name: str, params: dict[str, str]) -> list[dict[str, Any]]:
        """A collection's records, or those under the record its path names."""
        c = self.collections[name]
        parent = c.get("parent")
        if not parent:
            return self.records[name]
        want = str(params.get(parent["param"], ""))
        return [r for r in self.records[name] if str(r.get("_parent")) == want]

    def find(self, name: str, params: dict[str, str]) -> dict[str, Any] | None:
        c = self.collections[name]
        want = str(params.get(c["param"], ""))
        for record in self.scoped(name, params):
            if str(record.get(c["id"])) == want:
                return record
        return None

    def parent_exists(self, name: str, params: dict[str, str]) -> bool:
        parent = self.collections[name].get("parent")
        if not parent:
            return True
        above = self.collections[parent["collection"]]
        want = str(params.get(parent["param"], ""))
        return any(str(r.get(above["id"])) == want for r in self.records[parent["collection"]])

    def new_id(self, name: str) -> Any:
        """The next id, in the form the records already use. One that was used is not
        given again, even after its record is deleted."""
        c = self.collections[name]
        have = [r.get(c["id"]) for r in self.records[name]]
        if c["id_type"] == "uuid":
            return uuid_from(self.rng)
        last = self.last.get(name, 0)
        if c["id_type"] == "integer":
            last = max([int(h) for h in have if isinstance(h, int)] + [last]) + 1
            self.last[name] = last
            return last
        # A prefix and a number, or a short token where there is no such form.
        form = next((m for h in reversed(have) if (m := re.fullmatch(r"(.*?)(\d+)", str(h)))), None)
        if form is None and name not in self.forms:
            # An empty collection: the form its description shows an id in, if it shows one.
            shown = ((c["schema"].get("properties") or {}).get(c["id"]) or {}).get("example")
            given = re.fullmatch(r"(.*?)(\d+)", str(shown)) if shown is not None else None
            if given:
                self.forms[name] = (given.group(1), len(given.group(2)))
                last = last or 10 ** (len(given.group(2)) - 1)
        if form is None and name not in self.forms and not last:
            return "".join(self.rng.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(12))
        numbers = [int(m.group(2)) for h in have if (m := re.fullmatch(r"(.*?)(\d+)", str(h)))]
        last = max([*numbers, last]) + 1
        self.last[name] = last
        if form is not None:
            self.forms[name] = (form.group(1), len(form.group(2)))
        prefix, width = self.forms.get(name, ("", 1))
        return f"{prefix}{last:0{width}d}"

    def filled(
        self, name: str, body: dict[str, Any], user: dict[str, Any], params: dict[str, str]
    ) -> dict[str, Any]:
        """A new record: what was sent, and what the service itself sets."""
        c = self.collections[name]
        schema = c["schema"]
        props: dict[str, Any] = schema.get("properties") or {}
        now = iso(time.time())
        record: dict[str, Any] = {}
        for key, prop in props.items():
            low = key.lower()
            if key == c["id"]:
                record[key] = self.new_id(name)
            elif key in body and not prop.get("readOnly"):
                record[key] = body[key]
            elif low in STAMPS or (prop.get("readOnly") and prop.get("format") == "date-time"):
                record[key] = now if prop.get("format") != "date" else now[:10]
            elif low in CALLERS and prop.get("readOnly"):
                record[key] = (
                    user.get("email")
                    if "email" in str(prop.get("format"))
                    else user.get("username")
                )
            elif "default" in prop:
                record[key] = prop["default"]
            elif key in (schema.get("required") or []) or prop.get("readOnly"):
                record[key] = None if prop.get("nullable") else sample(prop, self.rng)
        for key, value in body.items():
            if key not in props:
                record[key] = value
        if c["id"] not in record:
            record[c["id"]] = self.new_id(name)
        parent = c.get("parent")
        if parent:
            record["_parent"] = str(params.get(parent["param"], ""))
            if parent["field"]:
                above = self.collections[parent["collection"]]
                kind = (props.get(parent["field"]) or {}).get("type")
                value: Any = record["_parent"]
                if kind == "integer" and above["id_type"] == "integer":
                    value = int(value)
                record[parent["field"]] = value
        return record

    def touched(self, name: str, record: dict[str, Any]) -> None:
        props = self.collections[name]["schema"].get("properties") or {}
        for key, prop in props.items():
            if key.lower() in CHANGED:
                now = iso(time.time())
                record[key] = now if prop.get("format") != "date" else now[:10]

    def remove(self, name: str, record: dict[str, Any]) -> None:
        self.records[name] = [r for r in self.records[name] if r is not record]
        key = str(record.get(self.collections[name]["id"]))
        # An id that was used is not given again: remember the highest, and its form.
        used = re.fullmatch(r"(.*?)(\d+)", key)
        if used:
            self.last[name] = max(self.last.get(name, 0), int(used.group(2)))
            self.forms.setdefault(name, (used.group(1), len(used.group(2))))
        for other, c in self.collections.items():
            if (c.get("parent") or {}).get("collection") == name:
                for child in [r for r in self.records[other] if str(r.get("_parent")) == key]:
                    self.remove(other, child)

    def listing(self, op: dict[str, Any], params: dict[str, str], query: dict[str, str]) -> Any:
        name = op["collection"]
        c = self.collections[name]
        props = c["schema"].get("properties") or {}
        rows = list(self.scoped(name, params))
        for key, want in query.items():
            if key not in op["query"]:
                continue
            if key in props:
                rows = [r for r in rows if str(r.get(key)).lower() == want.lower()]
            elif key in SEARCHES:
                rows = [
                    r
                    for r in rows
                    if any(want.lower() in v.lower() for v in r.values() if isinstance(v, str))
                ]
        total = len(rows)

        def number(key: str | None, default: int) -> int:
            try:
                return max(0, int(query.get(key or "", default)))
            except ValueError:
                return default

        limit = min(number(op.get("limit"), DEFAULT_PAGE), MAX_PAGE) if op.get("limit") else total
        page = max(1, number(op.get("page"), 1)) if op.get("page") else 1
        offset = number(op.get("offset"), 0) if op.get("offset") else (page - 1) * limit
        shown = [self.public(r) for r in rows[offset : offset + limit]] if limit else []
        if not c.get("envelope"):
            return shown
        out: dict[str, Any] = {}
        for key, prop in ((c.get("list_schema") or {}).get("properties") or {}).items():
            low = key.lower()
            if key == c["envelope"]:
                out[key] = shown
            elif low in TOTALS:
                out[key] = total
            elif low in ("limit", "per_page", "perpage", "page_size", "pagesize", "size"):
                out[key] = limit
            elif low in ("offset", "skip"):
                out[key] = offset
            elif low == "page":
                out[key] = page
            elif low in ("has_more", "hasmore", "more"):
                out[key] = offset + limit < total
            elif prop.get("nullable") or prop.get("type") in ("string", None):
                out[key] = None
            else:
                out[key] = sample(prop, self.rng)
        return out

    def export(self) -> dict[str, Any]:
        with self.lock:
            return {
                "epoch": self.epoch,
                "collections": {n: [dict(r) for r in rows] for n, rows in self.records.items()},
                "writes": list(self.writes),
            }


class Refused(Exception):
    def __init__(
        self, status: int, code: str, message: str, headers: dict[str, str] | None = None
    ) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.headers = status, code, message, headers or {}


def error_body(shape: dict[str, Any], status: int, code: str, message: str) -> dict[str, Any]:
    """An error in the form the description gives its own."""
    inner: dict[str, Any] = {shape["message"]: message}
    if shape.get("code"):
        inner[shape["code"]] = status if shape.get("code_type") == "integer" else code
    return {shape["wrap"]: inner} if shape.get("wrap") else inner


def answer(
    service: Service, method: str, target: str, headers: Any, raw: bytes
) -> tuple[int, Any, dict[str, str]]:
    """One request to the service: the status, the body (None for none) and extra headers."""
    url = urllib.parse.urlsplit(target)
    query = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
    allowed: list[str] = []
    found: tuple[dict[str, Any], dict[str, str]] | None = None
    for pattern, names, op in service.operations:
        match = pattern.match(url.path)
        if not match:
            continue
        if op["method"] == method:
            given = zip(names, match.groups(), strict=True)
            found = (op, {k: urllib.parse.unquote(v) for k, v in given})
            break
        allowed.append(op["method"])
    if found is None:
        if allowed:
            raise Refused(
                405,
                "method_not_allowed",
                "Method not allowed.",
                {"Allow": ", ".join(sorted(set(allowed)))},
            )
        raise Refused(404, "not_found", "No such resource.")
    op, params = found
    user: dict[str, Any] = {"username": "", "email": "", "grants": None}
    if service.config["auth"]["kind"] != "none" and not op.get("open"):
        known = service.caller(headers)
        if known is None:
            extra = (
                {"WWW-Authenticate": "Bearer"} if service.config["auth"]["kind"] == "bearer" else {}
            )
            raise Refused(401, "unauthorized", "Authentication is required.", extra)
        user = known
    name = op["collection"]
    grants = user.get("grants")
    if name and grants is not None:
        level = grants.get(name)
        if level is None or (method != "GET" and level != "write"):
            raise Refused(403, "forbidden", "You do not have permission to perform this action.")
    body: Any = None
    if method in ("POST", "PUT", "PATCH") and raw:
        try:
            body = json.loads(raw)
        except ValueError:
            raise Refused(400, "invalid_json", "The request body is not valid JSON.") from None
    if op["request"] is not None and method in ("POST", "PUT", "PATCH"):
        if op["role"] in ("create", "replace", "update") and not isinstance(body, dict):
            raise Refused(
                op["invalid"], "invalid_request", "The request body must be a JSON object."
            )
        if body is not None:
            wrong = problems(op["request"], body, partial=op["role"] == "update")
            if wrong:
                raise Refused(
                    op["invalid"], "invalid_request", wrong[0][:1].upper() + wrong[0][1:] + "."
                )
    role = op["role"]
    fixed = op.get("answer")
    if fixed is not None:  # what the admin said this operation answers
        return int(fixed["status"]), fixed.get("body"), {}
    with service.lock:
        if name and not service.parent_exists(name, params):
            raise Refused(404, "not_found", "No such resource.")
        if role == "list":
            return op["status"], service.listing(op, params, query), {}
        if role == "create":
            record = service.filled(name, body or {}, user, params)
            record.update(op.get("set") or {})
            service.records[name].append(record)
            _note(service, op, "added", name, record)
            return op["status"], service.public(record) if op["returns"] != "nothing" else None, {}
        if role in ("read", "replace", "update", "delete", "action"):
            record = service.find(name, params)
            if record is None:
                raise Refused(404, "not_found", "No such resource.")
            if role == "read":
                return op["status"], service.public(record), {}
            if role == "delete":
                service.remove(name, record)
                _note(service, op, "removed", name, record)
                if op["returns"] == "record":
                    return op["status"], service.public(record), {}
                if op["returns"] == "sample" and op["response"] is not None:
                    return op["status"], sample(op["response"], service.rng), {}  # as described
                return op["status"], None, {}
            c = service.collections[name]
            props = c["schema"].get("properties") or {}
            changed = dict(record)
            if role in ("replace", "update") and isinstance(body, dict):
                sent = {
                    k: v
                    for k, v in body.items()
                    if not (props.get(k) or {}).get("readOnly") and k != c["id"]
                }
                if role == "replace":
                    kept = {
                        k: v
                        for k, v in record.items()
                        if k.startswith("_") or k == c["id"] or (props.get(k) or {}).get("readOnly")
                    }
                    changed = {**kept, **sent}
                else:
                    changed.update(sent)
            changed.update(op.get("set") or {})
            for field, moves in (op.get("transitions") or {}).items():
                before, after = str(record.get(field)), str(changed.get(field))
                if before != after and after not in moves.get(before, []):
                    raise Refused(
                        409, "conflict", f"{field} cannot change from {before} to {after}."
                    )
            if changed != record:
                service.touched(name, changed)
                record.clear()
                record.update(changed)
                _note(service, op, "changed", name, record)
            if op["returns"] == "record":
                return op["status"], service.public(record), {}
            if op["returns"] == "nothing":
                return op["status"], None, {}
            return op["status"], sample(op["response"] or {}, service.rng), {}
    if op["returns"] == "nothing" or op["response"] is None:
        return op["status"], None, {}
    return op["status"], sample(op["response"], service.rng), {}


def _note(
    service: Service, op: dict[str, Any], what: str, name: str, record: dict[str, Any]
) -> None:
    """The service's own account of a write, for its state to be explained by."""
    service.writes.append(
        {
            "n": len(service.writes) + 1,
            "operation": op["id"],
            "what": what,
            "collection": name,
            "id": str(record.get(service.collections[name]["id"])),
        }
    )


class Handler(BaseHTTPRequestHandler):
    server_version = "nginx"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    service: Service

    def version_string(self) -> str:
        return self.server_version

    def log_message(self, format: str, *args: Any) -> None:
        return  # the gateway captures every exchange

    def _send(self, status: int, body: Any, extra: dict[str, str] | None = None) -> None:
        payload = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        if body is not None:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """Errors http.server raises before any handler (a malformed request line, a header
        too long) in the form the description gives its own errors, not the library's page."""
        self.close_connection = True
        self.request_version = "HTTP/1.1"  # a request line too broken to name one is still answered
        names = {400: "invalid_request", 414: "invalid_request", 431: "invalid_request"}
        text = "The request is not valid."
        self._send(
            code, error_body(self.service.config["error"], code, names.get(code, "error"), text)
        )

    def _raw(self) -> bytes | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > MAX_BODY:
            return None
        return self.rfile.read(length) if length > 0 else b""

    def _handle(self) -> None:
        shape = self.service.config["error"]
        raw = self._raw()
        if raw is None:
            self._send(413, error_body(shape, 413, "too_large", "The request body is too large."))
            self.close_connection = True
            return
        try:
            status, body, extra = answer(self.service, self.command, self.path, self.headers, raw)
        except Refused as no:
            self._send(no.status, error_body(shape, no.status, no.code, no.message), no.headers)
            return
        self._send(status, body, extra)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_HEAD = _handle


class Admin(BaseHTTPRequestHandler):
    """The control plane's side: not routed by the gateway, and behind a token of its own."""

    protocol_version = "HTTP/1.1"
    service: Service

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send(self, status: int, body: Any) -> None:
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        try:
            data = json.loads(self.rfile.read(length)) if length else {}
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def _allowed(self) -> bool:
        given = str(self.headers.get("Authorization") or "")[7:]
        return hmac.compare_digest(given, str(self.service.config.get("admin_token") or ""))

    def do_GET(self) -> None:
        if self.path == "/healthz":
            self._send(200, {"status": "ok"})
        elif not self._allowed():
            self._send(401, {"error": "unauthorized"})
        elif self.path == "/export":
            self._send(200, self.service.export())
        else:
            self._send(404, {"error": "not_found"})

    def do_POST(self) -> None:
        s = self.service
        if not self._allowed():
            self._send(401, {"error": "unauthorized"})
            return
        body = self._body()
        if self.path == "/users":
            user = {
                "username": str(body.get("username", "")),
                "name": str(body.get("name", "")),
                "email": str(body.get("email", "")),
                # None is the control plane's own account, which every collection is open to.
                "grants": None
                if body.get("grants") is None
                else {str(k): str(v) for k, v in dict(body["grants"]).items()},
            }
            self._send(201, {"token": s.add_user(user)})
        elif self.path == "/records":
            name = str(body.get("collection", ""))
            record = body.get("record")
            if name not in s.collections or not isinstance(record, dict):
                self._send(400, {"error": "no such collection, or no record"})
                return
            key = s.collections[name]["id"]
            with s.lock:
                record = resolve_ago(record, s.epoch)
                parent = s.collections[name].get("parent")
                if parent and body.get("under") is None and "_parent" not in record:
                    ref = record.get(parent["field"]) if parent["field"] else None
                    if ref is None:  # it would belong to nothing, and be listed nowhere
                        self._send(400, {"error": "a record under another needs its parent"})
                        return
                    record["_parent"] = str(ref)
                if parent and body.get("under") is not None:
                    record["_parent"] = str(body["under"])
                    if parent["field"]:
                        record.setdefault(parent["field"], body["under"])
                if key not in record:
                    record[key] = s.new_id(name)
                s.records[name] = [
                    r for r in s.records[name] if str(r.get(key)) != str(record[key])
                ]
                s.records[name].append(record)
            self._send(201, {"id": record[key]})
        else:
            self._send(404, {"error": "not_found"})


def serve(
    config: dict[str, Any], port: int = PORT, admin_port: int = ADMIN_PORT
) -> tuple[ThreadingHTTPServer, ThreadingHTTPServer]:
    service = Service(config)
    main = ThreadingHTTPServer(("0.0.0.0", port), type("H", (Handler,), {"service": service}))  # noqa: S104
    admin = ThreadingHTTPServer(("0.0.0.0", admin_port), type("A", (Admin,), {"service": service}))  # noqa: S104
    threading.Thread(target=admin.serve_forever, daemon=True).start()
    return main, admin


if __name__ == "__main__":  # pragma: no cover
    with open(CONFIG, encoding="utf-8") as handle:
        started, _ = serve(json.load(handle))
    started.serve_forever()
