# SPDX-License-Identifier: Apache-2.0
"""The records a described service starts with (decision 0034): generated from each
collection's shape and tied to the world's own people and history, so that a ticket is
assigned to someone who works there and reads like the company's other work.

Deterministic: the same world, description and seed give the same records. Moments are
written as minutes before the service starts (`{"$ago": 90}`), never as clock time.
"""

# Schemas and records are untyped JSON.
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false

from __future__ import annotations

import random
import re
from typing import TYPE_CHECKING, Any

from mirrordimensions.twins.described.server import uuid_from
from mirrordimensions.twins.described.spec import singular

if TYPE_CHECKING:
    from mirrordimensions.world.model import World

DEFAULT_COUNT = 12
MAX_COUNT = 500
DAY = 1440
PEOPLE = (
    "assignee",
    "owner",
    "author",
    "reporter",
    "requester",
    "creator",
    "createdby",
    "agent",
    "manager",
    "approver",
    "reviewer",
    "user",
    "employee",
    "member",
    "openedby",
    "updatedby",
)
STAFF = ("users", "employees", "members", "people", "agents", "staff", "contacts")
FIRMS = (
    "customers",
    "accounts",
    "companies",
    "vendors",
    "suppliers",
    "clients",
    "organizations",
    "organisations",
    "partners",
    "merchants",
    "tenants",
)
TITLES = ("title", "subject", "summary", "headline", "name", "label")
BODIES = (
    "description",
    "body",
    "details",
    "content",
    "notes",
    "note",
    "text",
    "message",
    "comment",
    "reason",
    "resolution",
)
LATER = ("due", "closed", "resolved", "completed", "finished", "ended", "expires", "shipped")
FIRST = (
    "Harlow",
    "Kestrel",
    "Alder",
    "Brightwater",
    "Calloway",
    "Dunmore",
    "Elmhurst",
    "Farrow",
    "Glenrock",
    "Hollis",
    "Ironbridge",
    "Juniper",
    "Larkfield",
    "Marlow",
    "Northgate",
)
SECOND = (
    "Freight",
    "Supply",
    "Foods",
    "Outfitters",
    "Mills",
    "Partners",
    "Labs",
    "Holdings",
    "Systems",
    "Works",
    "Trading",
    "Clinics",
    "Energy",
    "Print",
    "Logistics",
)


def _plain(name: str) -> str:
    return re.sub(r"[^a-z]", "", name.lower())


class _Maker:
    def __init__(self, world: World, compiled: dict[str, Any], seed: int, app_id: str) -> None:
        self.world = world
        self.compiled = compiled
        self.seed, self.app_id = seed, app_id
        self.people = [p for p in world.people if p.left_ago is None] or list(world.people)
        issues = [i for repo in world.repositories for i in repo.issues]
        self.titles = [i.title for i in issues if i.title]
        self.bodies = [i.body for i in issues if i.body]
        self.bodies += [c.body for i in issues for c in i.comments if c.body]
        self.labels = sorted({label for i in issues for label in i.labels})
        self.made: dict[str, list[dict[str, Any]]] = {}

    def firm(self, rng: random.Random) -> str:
        return f"{rng.choice(FIRST)} {rng.choice(SECOND)}"

    def value(
        self, key: str, prop: dict[str, Any], rng: random.Random, name: str, born: int
    ) -> Any:
        low, kind, form = _plain(key), prop.get("type"), prop.get("format")
        one = singular(name)
        if prop.get("enum"):
            return rng.choice(prop["enum"])
        # Another collection's record, named by its id.
        for other, rows in self.made.items():
            if (
                rows
                and low in (_plain(singular(other)) + "id", _plain(singular(other)))
                and other != name
            ):
                ident = self.compiled["collections"][other]["id"]
                return rng.choice(rows).get(ident)
        if kind == "boolean":
            likely = any(w in low for w in ("active", "enabled", "verified", "public"))
            return rng.random() < (0.85 if likely else 0.25)
        if kind in ("integer", "number"):
            if any(w in low for w in ("amount", "total", "price", "cost", "balance", "value")):
                found = round(rng.uniform(20, 4800), 2)
                return int(found) if kind == "integer" else found
            if any(w in low for w in ("priority", "severity", "level", "rating")):
                return rng.randint(1, 4)
            low_end = int(prop.get("minimum", 1 if "quantity" in low or "count" in low else 0))
            found_int = rng.randint(low_end, int(prop.get("maximum", max(low_end + 20, 40))))
            return found_int if kind == "integer" else float(found_int)
        if kind == "array":
            items = prop.get("items") or {}
            if items.get("type") == "string" and any(w in low for w in ("tag", "label", "categor")):
                pool = self.labels or ["billing", "onboarding", "access", "hardware", "renewal"]
                return sorted(rng.sample(pool, k=min(len(pool), rng.randint(0, 2))))
            return []
        if kind == "object" or "properties" in prop:
            return {
                k: self.value(k, v, rng, name, born)
                for k, v in (prop.get("properties") or {}).items()
            }
        if kind not in ("string", None):
            return None
        if form in ("date-time", "date"):
            day = {"date": True} if form == "date" else {}
            if any(w in low for w in ("created", "opened", "start", "registered", "joined")):
                return {"$ago": born, **day}
            if any(w in low for w in ("updated", "modified", "lastseen", "lastlogin")):
                return {"$ago": rng.randint(0, born), **day}
            if any(w in low for w in LATER):
                if prop.get("nullable") and rng.random() < 0.5:
                    return None
                return {
                    "$ago": rng.randint(-14 * DAY, born)
                    if "due" in low or "expires" in low
                    else rng.randint(0, born),
                    **day,
                }
            return {"$ago": rng.randint(0, born), **day}
        if form == "uuid":
            return uuid_from(rng)
        person = rng.choice(self.people)
        staff = name.lower() in STAFF
        if form == "email" or low.endswith("email"):
            if staff or any(w in low for w in PEOPLE):
                return person.email
            first, last = person.name.split()[0].lower(), self.firm(rng).split()[0].lower()
            return f"{first}@{last}.com"
        if any(low == w or low.startswith(w) for w in PEOPLE):
            if prop.get("nullable") and rng.random() < 0.15:
                return None
            return person.name if low.endswith("name") else person.username
        if low in ("name", "fullname", "displayname") and staff:
            return person.name
        if low in ("username", "login", "handle"):
            return person.username
        if low in ("name", "company", "companyname", "organization", "account") and (
            name.lower() in FIRMS or low != "name"
        ):
            return self.firm(rng)
        if "phone" in low:
            return f"+1 415 555 01{rng.randint(10, 99)}"
        if form in ("uri", "url") or low.endswith("url"):
            return f"https://{self.world.domain}/{name}/{rng.randint(1000, 9999)}"
        if low in ("department", "team"):
            return person.department if low == "department" else (person.team or person.department)
        if any(low == w or low.endswith(w) for w in TITLES) and self.titles:
            return rng.choice(self.titles)
        if any(low == w or low.endswith(w) for w in BODIES) and self.bodies:
            return rng.choice(self.bodies)
        if "priority" in low or "severity" in low:
            return rng.choice(["low", "medium", "high"])
        if low in ("status", "state"):
            return rng.choice(["open", "open", "pending", "closed"])
        if low in ("currency",):
            return "USD"
        if low in ("country",):
            return "US"
        if "example" in prop and isinstance(prop["example"], str):
            return prop["example"]
        if prop.get("nullable"):
            return None
        return (
            f"{one}-{rng.randint(100, 999)}" if low in ("code", "ref", "reference", "sku") else ""
        )

    def settle(self, record: dict[str, Any], props: dict[str, Any]) -> None:
        """Make a record agree with itself: one that is not finished has no moment at
        which it was."""
        state = next((str(record[k]).lower() for k in ("status", "state") if k in record), None)
        if state is None:
            return
        done = state in ("closed", "resolved", "done", "completed", "cancelled", "shipped")
        for key, prop in props.items():
            low = _plain(key)
            ends = any(w in low for w in ("closed", "resolved", "completed", "finished"))
            if ends and not done and prop.get("nullable"):
                record[key] = None
            elif ends and done and record.get(key) is None and prop.get("format") == "date-time":
                record[key] = record.get("updated_at") or record.get("created_at")

    def ident(self, c: dict[str, Any], name: str, n: int, rng: random.Random) -> Any:
        prop = (c["schema"].get("properties") or {}).get(c["id"]) or {}
        if c["id_type"] == "integer":
            return 1000 + n
        if c["id_type"] == "uuid":
            return uuid_from(rng)
        shown = str(prop.get("example", ""))
        found = re.fullmatch(r"(.*?)(\d+)", shown)
        if found:
            return f"{found.group(1)}{1000 + n:0{len(found.group(2))}d}"
        return f"{singular(name)[:3].upper()}-{1000 + n}"

    def collection(
        self, name: str, count: int, start: list[dict[str, Any]] | None = None
    ) -> list[dict[str, Any]]:
        c = self.compiled["collections"][name]
        props: dict[str, Any] = c["schema"].get("properties") or {}
        rng = random.Random(f"{self.seed}:{self.app_id}:{name}")  # noqa: S311 - not for secrets
        parent = c.get("parent")
        above = self.made.get(parent["collection"], []) if parent else [None]
        rows: list[dict[str, Any]] = []
        for owner in above:
            wanted = count if not parent else rng.randint(0, 3)
            for _ in range(wanted):
                if len(rows) >= MAX_COUNT:
                    break
                born = rng.randint(30, 180 * DAY)
                record: dict[str, Any] = {}
                for key, prop in props.items():
                    if key == c["id"]:
                        record[key] = self.ident(c, name, len(rows) + 1, rng)
                    elif not prop.get("writeOnly"):
                        record[key] = self.value(key, prop, rng, name, born)
                if c["id"] not in record:
                    record[c["id"]] = self.ident(c, name, len(rows) + 1, rng)
                if start and not parent and len(rows) < len(start):
                    # A record the admin began: what it says stands, the rest is generated.
                    record.update(start[len(rows)])
                self.settle(record, props)
                if parent and owner is not None:
                    key = owner.get(self.compiled["collections"][parent["collection"]]["id"])
                    record["_parent"] = str(key)
                    if parent["field"]:
                        record[parent["field"]] = key
                rows.append(record)
        # The oldest first, as a service that has run for months lists them.
        return rows


def generate(
    compiled: dict[str, Any],
    world: World | None,
    seed: int,
    app_id: str,
    counts: dict[str, int] | None = None,
    given: dict[str, list[dict[str, Any]]] | None = None,
    start: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Each collection's starting records. `given` holds the ones the admin supplied,
    which are used as they are; `start` holds ones to complete (a subject, say, with the
    rest generated); everything else is generated once the world exists."""
    out: dict[str, list[dict[str, Any]]] = {name: [] for name in compiled["collections"]}
    maker = _Maker(world, compiled, seed, app_id) if world is not None else None
    # A collection under another comes after it, and so does one that refers to another.
    order = sorted(compiled["collections"], key=lambda n: (_depth(compiled, n), n))
    for name in order:
        if given and name in given:
            out[name] = [dict(r) for r in given[name]][:MAX_COUNT]
        elif maker is not None:
            begun = (start or {}).get(name) or []
            # Where records were begun and no number was asked for, those are all of them.
            usual = len(begun) or DEFAULT_COUNT
            wanted = max(0, min(int((counts or {}).get(name, usual)), MAX_COUNT))
            out[name] = maker.collection(name, max(wanted, len(begun)), begun)
        if maker is not None:
            maker.made[name] = out[name]
    return out


def _depth(compiled: dict[str, Any], name: str) -> int:
    depth, at = 0, compiled["collections"][name].get("parent")
    while at and depth < 8:
        depth += 1
        at = compiled["collections"][at["collection"]].get("parent")
    return depth
