# SPDX-License-Identifier: Apache-2.0
"""World import: one draft from many files, reviewed, then applied (build spec, "World
import"; decision 0025).

`import_sources` reads each file in place on the host with the importer that recognizes it
and adds its facts to `.mirror/import/draft.json` (owner-only). The review is computed from
the facts each time: facts about the same subject are combined and list every source; facts
that disagree are a conflict the admin settles. `apply` refuses while a conflict is open,
then writes `mirror.yaml` (and, for an MCP server, its tool list and the surfaces its tools
map to) and records which facts each line came from.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import BaseModel, Field

from mirrordimensions.catalog.index import Entry, resolve
from mirrordimensions.config.plain import as_json
from mirrordimensions.errors import MirrorError
from mirrordimensions.hostos.files import make_dir, write_text
from mirrordimensions.importers import Fact, Importer, ImportResult, available
from mirrordimensions.importers._common import load_document
from mirrordimensions.importers.scrub import EMAIL, SHAPE_FIELDS, secret_like
from mirrordimensions.project import Project
from mirrordimensions.service.changes import Change
from mirrordimensions.world.names import slug

Decision = Literal["granted", "denied", "present", "unavailable", "describe", "leave-out"]
DECISION_TEXT: dict[str, str] = {
    "granted": "Include, granted",
    "denied": "Include, denied",
    "present": "Present, not disclosed",
    "unavailable": "Recorded, not built (no twin yet)",
    "describe": "Build it from its specification (simulated)",
    "leave-out": "Leave out",
    "use-domain": "Use this name and domain",
    "keep": "Keep the world's company",
}
# Precedence for what the agent can call, when a first proposal needs a default.
PRECEDENCE = (
    "mcp-config",
    "mcp-tools",
    "openapi",
    "identity",
    "catalog",
    "terraform",
    "cloudformation",
)
KIND_IDS = {"code-hosting": "code", "team-chat": "chat"}  # the ids the templates use
GAPS = (
    ("Business rules", "Approval chains and validation are in no file. Product defaults are used."),
    (
        "How much each system holds",
        "Set in mirror.yaml under data, or on the wizard's Links and data step.",
    ),
    ("The people", "Always invented. No names, emails or user ids are read from any file."),
)


class SourceRead(BaseModel):
    importer: str
    label: str
    file: str
    origin: str = Field(default="", description="Tells two files of one name apart")
    path: str = Field(default="", description="Where it was read, on this machine")
    summary: str
    skipped_secrets: int = 0
    skipped_people: int = 0
    skipped: dict[str, int] = Field(default_factory=dict[str, int])


class ImportDraft(BaseModel):
    """What is kept on disk: the facts and the admin's decisions. Everything else is derived."""

    version: Literal[1] = 1
    sources: list[SourceRead] = Field(default_factory=list[SourceRead])
    facts: list[Fact] = Field(default_factory=list[Fact])
    decisions: dict[str, str] = Field(default_factory=dict[str, str])
    settled: dict[str, str] = Field(default_factory=dict[str, str])
    applied: dict[str, list[str]] = Field(
        default_factory=dict[str, list[str]],
        description="Each entry written to mirror.yaml, and the facts it came from",
    )


class Choice(BaseModel):
    value: str
    sources: list[str]


class Conflict(BaseModel):
    id: str  # "<subject>.<field>"
    subject: str
    label: str
    field: str
    choices: list[Choice]
    settled: str | None = None


class ToolMapping(BaseModel):
    name: str
    mapped: bool
    backed_by: str | None = None  # the system's subject
    reason: str = ""


class Finding(BaseModel):
    id: str  # the subject
    label: str
    kind: str  # system, mcp-server, internal-service, database, queue, bucket, cache, dns
    kind_label: str
    product: str | None = None
    twin: str | None = None  # the product a twin runs, when one can be built
    hostname: str | None = None
    # No file named its hostname: one that would fit this company, to accept or change.
    suggested_hostname: str | None = None
    endpoint: str | None = None
    sources: list[str]
    understood: str
    options: list[str]
    decision: str
    proposed: bool  # the decision is the default, not the admin's
    facts: list[str]
    tools: list[ToolMapping] = Field(default_factory=list[ToolMapping])
    endpoints: int = 0


class FileProblem(BaseModel):
    """A file that could not be read, when others in the same request could."""

    file: str
    what: str
    why: str = ""
    fix: str = ""


class PastedFile(BaseModel):
    """Where pasted text was kept, and how many credential-like values were left out of it."""

    path: str
    left_out: int = 0


class ImportReview(BaseModel):
    sources: list[SourceRead]
    findings: list[Finding]
    conflicts: list[Conflict]
    gaps: list[dict[str, str]]
    found: int
    buildable: int
    open_conflicts: int
    skipped_secrets: int
    skipped_people: int
    words: dict[str, str] = Field(
        default_factory=lambda: dict(DECISION_TEXT), description="Each decision, in words"
    )
    problems: list[FileProblem] = Field(
        default_factory=list[FileProblem],
        description="Files of the last request that could not be read; the others were",
    )
    pasted: PastedFile | None = None


class ImportKind(BaseModel):
    name: str
    label: str


def kinds() -> list[ImportKind]:
    """The kinds of file import reads: the built-in importers and any plug-in."""
    return [ImportKind(name=i.name, label=i.label) for i in available()]


# -- the draft on disk ------------------------------------------------------------------------


def _dir(project: Project) -> Path:
    return project.state_dir / "import"


def _path(project: Project) -> Path:
    return _dir(project) / "draft.json"


def _load(project: Project) -> ImportDraft | None:
    path = _path(project)
    if not path.is_file():
        return None
    return ImportDraft.model_validate_json(path.read_text(encoding="utf-8"))


def read_sources(project: Project, importer: str = "") -> list[SourceRead]:
    """What this world's imports read, oldest first: every file, or one importer's."""
    draft = _load(project)
    if draft is None:
        return []
    return [s for s in draft.sources if not importer or s.importer == importer]


def _save(project: Project, draft: ImportDraft) -> None:
    make_dir(_dir(project), owner_only=True)
    write_text(_path(project), draft.model_dump_json(indent=2) + "\n", owner_only=True)


def _require(project: Project) -> ImportDraft:
    draft = _load(project)
    if draft is None:
        raise MirrorError(
            "Nothing has been imported.",
            "",
            "Run: mirror world import <file>...",
        )
    return draft


# -- reading files ----------------------------------------------------------------------------


def detect_source(path: Path, as_: str | None = None) -> Importer:
    """The importer for a file: the one named by `as_`, or the one that recognizes it."""
    importers = available()
    if as_ is not None:
        found = next((i for i in importers if i.name == as_), None)
        if found is None:
            raise MirrorError(
                f"No importer called {as_!r}.",
                f"Importers: {', '.join(i.name for i in importers)}.",
                "Pass one of them with --as, or leave --as out to detect it.",
            )
        return found
    data = _read(path)
    for importer in importers:
        if importer.detect(path, data):
            return importer
    raise MirrorError(
        f"{path.name} is not a kind of file import reads.",
        "Import reads MCP client configuration and exported tool lists, OpenAPI 3 "
        "specifications, Terraform state from `terraform show -json`, and CloudFormation "
        "templates (for an AWS CDK app, the templates `cdk synth` writes to cdk.out).",
        "Pass the kind with --as if it was not recognized: " + ", ".join(i.name for i in importers),
    )


def _read(path: Path) -> Any:
    if not path.is_file():
        raise MirrorError(f"{path} does not exist.", "", "Check the path.")
    try:
        return load_document(path)
    except (OSError, UnicodeDecodeError) as exc:
        raise MirrorError(f"{path.name} could not be read.", str(exc), "Check the file.") from exc


def import_sources(
    project: Project,
    paths: Iterable[Path | str],
    as_: str | None = None,
    *,
    each: bool = False,
) -> ImportReview:
    """Read each file in place and add its facts to the draft. A file read again replaces
    what it contributed before. With `each`, a file that cannot be read is reported beside
    the review and the others are still read; without it, the first such file stops all."""
    draft = _load(project) or ImportDraft()
    problems: list[FileProblem] = []
    for given in paths:
        try:
            if is_address(str(given)):
                # A description published on the web: fetched once and kept as a file.
                path, _ = fetch_description(project, str(given))
            else:
                path = Path(given).expanduser()
            importer = detect_source(path, as_)
            result = _guard(importer.read(path, _read(path)))
        except MirrorError as exc:
            if not each:
                raise
            problems.append(FileProblem(file=str(given), what=exc.what, why=exc.why, fix=exc.fix))
            continue
        except (KeyError, TypeError, ValueError, AttributeError, IndexError) as exc:
            # A file of the right kind whose insides are not as that kind is written.
            problem = FileProblem(
                file=str(given),
                what=f"{Path(str(given)).name} could not be understood.",
                why=f"It is not laid out as its kind of file is: {type(exc).__name__}: {exc}",
                fix="Check the file, or read it as another kind.",
            )
            if not each:
                raise MirrorError(problem.what, problem.why, problem.fix) from exc
            problems.append(problem)
            continue
        # Two files of one name (openapi.json in two services) are two sources: told apart
        # by where they were read. A draft kept before this had no origin: its file of this
        # name is taken to be the same one.
        origin = hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest()[:8]
        draft.facts = [
            f
            for f in draft.facts
            if not (
                (f.source.importer, f.source.file) == (importer.name, path.name)
                and f.source.origin in ("", origin)
            )
        ]
        draft.sources = [
            s
            for s in draft.sources
            if not ((s.importer, s.file) == (importer.name, path.name) and s.origin in ("", origin))
        ]
        for f in result.facts:
            f.source.origin = origin
            f.id = "f_" + hashlib.sha256(f"{f.id}:{origin}".encode()).hexdigest()[:10]
        draft.facts += result.facts
        draft.sources.append(
            SourceRead(
                importer=importer.name,
                label=importer.label,
                file=path.name,
                origin=origin,
                path=str(path.resolve()),
                summary=result.summary,
                skipped_secrets=result.skipped_secrets,
                skipped_people=result.skipped_people,
                skipped=result.skipped,
            )
        )
    if each and not draft.sources and not draft.facts:
        # Nothing was read at all: there is no draft to keep.
        return ImportReview(
            sources=[],
            findings=[],
            conflicts=[],
            gaps=[],
            found=0,
            buildable=0,
            open_conflicts=0,
            skipped_secrets=0,
            skipped_people=0,
            problems=problems,
        )
    _save(project, draft)
    found = review(project, draft)
    found.problems = problems
    return found


PASTED = "imports"  # the folder in a world that holds descriptions pasted into the portal
_PASTE_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,60}$")
_KEPT_NAMES = ("name", "operationId", "summary", "url", "$ref", "type", "format", "in", "command")


def _without_secrets(value: Any, name: str = "") -> tuple[Any, int]:
    """A pasted document with every value that is, or might be, a credential left empty:
    it is about to be written to a file. Returns it and how many were left out."""
    from mirrordimensions.importers.scrub import secret_like

    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        count = 0
        for key, inner in value.items():  # pyright: ignore[reportUnknownVariableType]
            out[key], n = _without_secrets(inner, str(key))  # pyright: ignore[reportUnknownArgumentType]
            count += n
        return out, count
    if isinstance(value, list):
        pairs = [_without_secrets(v, name) for v in value]  # pyright: ignore[reportUnknownVariableType]
        return [p[0] for p in pairs], sum(p[1] for p in pairs)
    if isinstance(value, str) and name not in _KEPT_NAMES and secret_like(value, name):
        return "", 1
    return value, 0


_HOSTNAME = re.compile(
    r"^(?=.{4,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$"
)
FETCH_LIMIT = 64 * 1024 * 1024  # a description larger than this is not one file of shapes
FETCH_TIMEOUT_S = 30.0
_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


def is_address(text: str) -> bool:
    return text.strip().lower().startswith(("http://", "https://"))


def _address_name(url: str) -> str:
    """A file name for what an address serves: its host and the last part of its path."""
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    last = parts.path.rstrip("/").rpartition("/")[2]
    for suffix in (".json", ".yaml", ".yml"):
        last = last.removesuffix(suffix)
    name = re.sub(r"[^a-z0-9.-]+", "-", f"{parts.hostname or ''}-{last}".lower()).strip("-.")
    return name[:60] or "description"


def _refuse_inward(url: str, host: str, *, local: bool) -> str | None:
    """Refuse an address that names this computer or a link-local service. A description
    is published somewhere; the addresses a computer keeps for itself (its own services,
    a cloud's metadata service) hold other things, and nothing should be fetched from them
    because a page was told to. A company's own network is allowed: its descriptions live
    there. `local` is the plain-http case, which is this computer's own address by rule.
    Returns the address that was checked, for the request to be made to: asking the name
    again could be given another answer."""
    import ipaddress
    import socket

    if local:
        return None
    try:
        found = sorted(
            {str(info[4][0]) for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)},
            key=lambda text: (":" in text, text),  # an IPv4 address first, then by its text
        )
    except OSError as exc:
        raise MirrorError(
            f"{url} could not be fetched.",
            f"This computer cannot find {host}: {exc}",
            "Check the address, or download the file and choose it.",
        ) from exc
    for text in found:
        address = ipaddress.ip_address(text.partition("%")[0])
        if address.is_loopback or address.is_link_local or address.is_unspecified:
            raise MirrorError(
                f"{url} is not fetched.",
                f"{host} is an address a computer keeps for itself ({text}), not one a "
                "description is published at.",
                "Download the file and choose it.",
            )
    return found[0] if found else None


def _pinned_https(context: Any, address: str) -> Any:
    """An HTTPS handler whose connection goes to the address already checked, while the
    certificate is still verified against the name that was asked for."""
    import http.client
    import socket
    import urllib.request

    class Connection(http.client.HTTPSConnection):
        def connect(self) -> None:
            raw = socket.create_connection((address.partition("%")[0], self.port), self.timeout)
            self.sock = context.wrap_socket(raw, server_hostname=self.host)

    class Handler(urllib.request.HTTPSHandler):
        def https_open(self, req: Any) -> Any:
            return self.do_open(Connection, req, context=context)

    return Handler(context=context)


def fetch_description(project: Project, url: str) -> tuple[Path, int]:
    """A description published at a web address, fetched once from this computer and kept
    as a file in the world's `imports/` folder, as pasted text is. One request for the one
    address the person gave: nothing it links to is followed, and nothing is sent with it."""
    import urllib.error
    import urllib.request
    from urllib.parse import urlsplit

    from mirrordimensions.hostos.tls import outbound_context

    url = url.strip()
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme not in ("https", "http") or not host:
        raise MirrorError(f"{url} is not a web address.", "", "Give an https:// address.")
    if parts.scheme == "http" and host not in _LOCAL_HOSTS:
        raise MirrorError(
            f"{url} is not fetched.",
            "Only https addresses are fetched, so that what arrives is what was published.",
            "Use the https address, or download the file and choose it.",
        )
    if parts.username or parts.password:
        raise MirrorError(
            "The address holds a sign-in.",
            "A name or password in an address would be sent and could be kept in a log.",
            "Download the file yourself and choose it.",
        )
    advice = "Check the address in a browser, or download the file and choose it."
    checked = _refuse_inward(url, host, local=parts.scheme == "http")
    context = outbound_context()
    # Through a proxy the proxy looks the name up, and the connection is to the proxy.
    proxied = bool(urllib.request.getproxies().get("https")) and not urllib.request.proxy_bypass(
        host
    )
    https = (
        _pinned_https(context, checked)
        if checked is not None and not proxied
        else urllib.request.HTTPSHandler(context=context)
    )

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
            return None  # the one address given is asked, and no other

    opener = urllib.request.build_opener(NoRedirect, https)
    request = urllib.request.Request(  # noqa: S310 - the scheme and the host are checked above
        url,
        headers={
            "Accept": "application/json, application/yaml, text/yaml, */*;q=0.5",
            "User-Agent": "mirrordimensions",
        },
    )
    try:
        with opener.open(request, timeout=FETCH_TIMEOUT_S) as response:
            raw = response.read(FETCH_LIMIT + 1)
    except urllib.error.HTTPError as exc:
        why = f"The server answered {exc.code}."
        fix = advice
        if exc.code in (401, 403):
            why += " It wants a sign-in, and none is sent."
        elif exc.code in (301, 302, 303, 307, 308):
            there = str(exc.headers.get("Location") or "another address")
            why += f" It sends the request on to {there}, and only the address given is asked."
            fix = "Give that address, if it is the file you mean."
        raise MirrorError(f"{url} could not be fetched.", why, fix) from exc
    except urllib.error.URLError as exc:
        why = str(exc.reason)
        fix = advice
        if "CERTIFICATE" in why.upper():
            fix = (
                "On a company network that replaces certificates, set its root first: "
                "mirror engine company-network --detect"
            )
        raise MirrorError(f"{url} could not be fetched.", why, fix) from exc
    except (TimeoutError, OSError) as exc:
        raise MirrorError(f"{url} could not be fetched.", str(exc), advice) from exc
    if len(raw) > FETCH_LIMIT:
        raise MirrorError(
            f"{url} is larger than {FETCH_LIMIT // (1024 * 1024)} MB.",
            "That is more than a description of one service holds.",
            "Download the part you need and choose that file.",
        )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MirrorError(
            f"{url} is not a description.", "What it serves is not text.", advice
        ) from exc
    if text.lstrip()[:1] == "<":
        raise MirrorError(
            f"{url} is a web page, not a description.",
            "It serves HTML. A description is a JSON or YAML file.",
            "Find the link to the file itself (often openapi.json or swagger.json).",
        )
    return keep_pasted(project, _address_name(url), text)


def keep_pasted(project: Project, name: str, text: str) -> tuple[Path, int]:
    """Text pasted into the portal, kept as a file in the world's `imports/` folder so it
    can be read like any other. Values that look like credentials are left out of the file;
    the count of them is returned with its path."""
    import json

    from ruamel.yaml import YAML

    stem = name.strip().lower()
    if not _PASTE_NAME.match(stem):
        raise MirrorError(
            f"{name!r} cannot name a file.",
            "A name is lower-case letters, digits, dots and hyphens.",
            "Choose a name such as helpdesk-api.",
        )
    if not text.strip():
        raise MirrorError("Nothing was pasted.", "", "Paste the file's text.")
    try:
        data: Any = json.loads(text)
    except ValueError:
        try:
            data = as_json(YAML(typ="safe").load(text))  # pyright: ignore[reportUnknownMemberType]
        except Exception as exc:
            raise MirrorError(
                "What was pasted is neither JSON nor YAML.",
                str(exc).strip()[:240],
                "Paste the whole file, from its first character to its last.",
            ) from exc
    if not isinstance(data, dict):
        raise MirrorError(
            "What was pasted is not a description.",
            "A description is a set of named parts, not a single value or a list.",
            "Paste the whole file.",
        )
    kept, left_out = _without_secrets(data)
    folder = project.root / PASTED
    path = folder / f"{stem.removesuffix('.json').removesuffix('.yaml').removesuffix('.yml')}.json"
    write_text(path, json.dumps(kept, indent=2) + "\n")
    return path, left_out


def _guard(result: ImportResult) -> ImportResult:
    """The last check before a fact exists: whatever an importer kept, no string in it may
    look like a credential or hold an email address. A credential's string is emptied; a
    sentence with an address in it is removed, with the name that usually goes with it.
    Each is counted."""

    def clean(value: Any, field: str = "") -> Any:
        if isinstance(value, str):
            if EMAIL.search(value):
                # A contact's name sits beside their address: the whole sentence goes.
                result.skipped_people += 1
                kept = [p for p in re.split(r"(?<=[.!?])\s+", value) if not EMAIL.search(p)]
                return " ".join(kept)
            if secret_like(value, shape=field in SHAPE_FIELDS):
                result.skipped_secrets += 1
                return ""
            return value
        if isinstance(value, dict):
            return {k: clean(v, k) for k, v in cast(dict[str, Any], value).items()}
        if isinstance(value, list):
            return [clean(v, field) for v in cast(list[Any], value)]
        return value

    for f in result.facts:
        f.value = clean(f.value)
    return result


def get_import(project: Project) -> ImportReview:
    return review(project, _require(project))


def load_draft(project: Project) -> ImportDraft | None:
    """The draft as kept on disk: sources, facts and decisions."""
    return _load(project)


def peek_import(project: Project) -> ImportReview | None:
    """The review, or None when nothing has been imported."""
    draft = _load(project)
    return None if draft is None else review(project, draft)


def keep_company(project: Project) -> None:
    """The admin set the company by hand: the import no longer proposes its own."""
    draft = _load(project)
    if draft is not None and draft.decisions.get(COMPANY) != "keep":
        draft.decisions[COMPANY] = "keep"
        _save(project, draft)


def discard_import(project: Project) -> None:
    import shutil

    if not _dir(project).exists():
        raise MirrorError("Nothing has been imported.", "", "Run: mirror world import <file>...")
    shutil.rmtree(_dir(project))


# -- the review -------------------------------------------------------------------------------


def _source_label(f: Fact, labels: dict[str, str]) -> str:
    name = f.source.file
    if labels.get(f"crowded:{f.source.importer}/{name}"):
        # Another file of this name was read too: say which folder this one is from.
        name = f"{labels.get(f'dir:{f.source.origin}', '')}/{name}".lstrip("/")
    return f"{labels.get(f.source.importer, f.source.importer)} ({name})"


def _rank(f: Fact) -> int:
    return (
        PRECEDENCE.index(f.source.importer) if f.source.importer in PRECEDENCE else len(PRECEDENCE)
    )


def review(project: Project, draft: ImportDraft) -> ImportReview:
    labels = {s.importer: s.label for s in draft.sources}
    seen: dict[tuple[str, str], int] = {}
    for s in draft.sources:
        seen[(s.importer, s.file)] = seen.get((s.importer, s.file), 0) + 1
    for s in draft.sources:
        if seen[(s.importer, s.file)] > 1:
            labels[f"crowded:{s.importer}/{s.file}"] = "1"
            labels[f"dir:{s.origin}"] = Path(s.path).parent.name
    by_subject: dict[str, list[Fact]] = {}
    for f in draft.facts:
        by_subject.setdefault(f.subject, []).append(f)
    conflicts: list[Conflict] = []
    findings: list[Finding] = []
    systems = {s: fs for s, fs in by_subject.items() if not s.startswith(_RESOURCE_PREFIXES)}
    dns = {
        f.value["hostname"]: f for s, fs in by_subject.items() if s.startswith("dns:") for f in fs
    }
    claimed: set[str] = set()
    for subject, facts in sorted(systems.items()):
        if not any(f.kind == "system" for f in facts):
            continue
        finding, conflict = _system_finding(subject, facts, draft, labels, dns)
        # A DNS record for a system's hostname is evidence for it, not a finding of its own.
        named = {c.value for c in (conflict.choices if conflict else [])} | {finding.hostname or ""}
        claimed |= {h for h in dns if h in named}
        findings.append(finding)
        if conflict is not None:
            conflicts.append(conflict)
    included = {f.id: f for f in findings if f.decision in ("granted", "denied", "present")}
    for finding in findings:
        if finding.kind == "mcp-server":
            _map_tools(finding, by_subject[finding.id], included, draft)
    for subject, facts in sorted(by_subject.items()):
        if not subject.startswith(_RESOURCE_PREFIXES):
            continue
        if subject.startswith("dns:") and facts[0].value["hostname"] in claimed:
            continue
        findings.append(_resource_finding(subject, facts, draft, labels))
    company = _company_finding(project, findings, draft)
    if company is not None:
        findings.insert(0, company)
    _suggest_hostnames(project, findings, {c.subject for c in conflicts})
    for c in conflicts:
        c.settled = draft.settled.get(c.id)
    return ImportReview(
        sources=draft.sources,
        findings=findings,
        conflicts=conflicts,
        gaps=[{"what": w, "why": y} for w, y in GAPS],
        found=len(findings),
        buildable=sum(1 for f in findings if f.twin and f.decision != "leave-out"),
        open_conflicts=sum(1 for c in conflicts if c.settled is None),
        skipped_secrets=sum(s.skipped_secrets for s in draft.sources),
        skipped_people=sum(s.skipped_people for s in draft.sources),
    )


_RESOURCE_PREFIXES = ("database:", "queue:", "bucket:", "cache:", "dns:")
_RESOURCE_LABELS = {
    "database": "Database",
    "queue": "Queue",
    "bucket": "Storage bucket",
    "cache": "Cache",
    "dns": "DNS record",
}


_PLAIN_WORDS = frozenset(
    {"the", "a", "an", "api", "rest", "cloud", "service", "platform", "v1", "v2", "v3"}
)


def _suggest_hostnames(project: Project, findings: list[Finding], conflicted: set[str]) -> None:
    """For a system no file gave a hostname, one that would fit the world's company: the
    first telling word of its name, under the company's domain."""
    from mirrordimensions.service.agents import _manifest  # pyright: ignore[reportPrivateUsage]

    lacking = [
        f
        for f in findings
        if f.hostname is None
        and f.id not in conflicted
        and f.kind in ("system", "mcp-server", "internal-service")
    ]
    if not lacking:
        return
    try:
        domain = _manifest(project).company.domain.lower()
    except MirrorError:
        return
    taken = {f.hostname for f in findings if f.hostname}
    for finding in lacking:
        words = [
            w for w in re.findall(r"[a-z0-9]+", finding.label.lower()) if w not in _PLAIN_WORDS
        ]
        word = words[0] if words else "service"
        host, n = f"{word}.{domain}", 2
        while host in taken:
            host, n = f"{word}-{n}.{domain}", n + 1
        taken.add(host)
        finding.suggested_hostname = host


def _system_finding(
    subject: str,
    facts: list[Fact],
    draft: ImportDraft,
    labels: dict[str, str],
    dns: dict[str, Fact],
) -> tuple[Finding, Conflict | None]:
    systems = sorted((f for f in facts if f.kind == "system"), key=_rank)
    merged: dict[str, Any] = {}
    for f in reversed(systems):  # the most authoritative source last, so it wins
        merged.update(f.value)
    mcp = subject.startswith("mcp:") or merged.get("kind") == "mcp-server"
    entry: Entry | None = None if mcp else resolve(str(merged.get("product") or ""))
    twin = entry.twin if entry and entry.twin_status in ("buildable", "verified") else None
    kind = (
        "mcp-server"
        if mcp
        else ("system" if entry else str(merged.get("kind") or "internal-service"))
    )
    name = str(merged.get("name") or subject.removeprefix("mcp:"))
    # Hostnames: the same from every source, or a conflict to settle.
    hosts: dict[str, list[Fact]] = {}
    for f in facts:
        if f.kind == "hostname":
            hosts.setdefault(str(f.value["hostname"]), []).append(f)
    conflict: Conflict | None = None
    hostname: str | None = None
    if len(hosts) > 1:
        conflict = Conflict(
            id=f"{subject}.hostname",
            subject=subject,
            label=name,
            field="hostname",
            choices=[
                Choice(
                    value=h,
                    sources=sorted({_source_label(f, labels) for f in fs + _dns_for(dns, h)}),
                )
                for h, fs in sorted(hosts.items(), key=lambda kv: min(_rank(f) for f in kv[1]))
            ],
        )
        hostname = draft.settled.get(conflict.id)
    elif hosts:
        hostname = next(iter(hosts))
    else:
        # No file named it (a description whose server address is a placeholder, say): the
        # admin can give it on review.
        hostname = draft.settled.get(f"{subject}.hostname")
    endpoint = next(
        (
            str(f.value["endpoint"])
            for f in facts
            if f.kind == "hostname" and f.value.get("endpoint")
        ),
        None,
    )
    evidence = list(facts) + ([dns[hostname]] if hostname in dns else [])
    sources = sorted({_source_label(f, labels) for f in evidence})
    callable_ = any(f.source.importer in ("mcp-config", "mcp-tools", "openapi") for f in facts)
    if mcp:
        options = ["granted", "unavailable", "leave-out"]
        default = "granted"
    elif twin:
        options = ["granted", "denied", "present", "leave-out"]
        default = "granted" if callable_ else "denied"
    else:
        options = ["unavailable", "leave-out"]
        default = "unavailable"
    # A system with no twin whose own API specification was given can be built from it,
    # simulated (decision 0034). That is what an internal service's file was given for; a
    # vendor's product is offered it, and left as it was unless the admin chooses.
    described = not mcp and not twin and any(f.source.importer == "openapi" for f in facts)
    if described:
        options = ["describe", *options]
        default = "describe" if entry is None else default
    endpoints = sum(1 for f in facts if f.kind == "endpoint")
    if mcp:
        understood = f"A tool server the agent connects to{f' at {hostname}' if hostname else ''}"
    elif twin:
        understood = f"Matched to {entry.name if entry else twin}, which can be built"
    elif entry:
        understood = f"{entry.name}: no twin in this release"
    else:
        understood = (
            "An internal service: it can be built from its specification, simulated"
            if described
            else "An internal service: no twin can stand in for it"
        )
    if endpoints:
        understood += f"; {endpoints} endpoint(s) read from its specification"
    if hostname is None and not conflict:
        understood += "; no file gave its hostname"
    elif not hosts and hostname is not None:
        understood += "; its hostname is the one you gave"
    decision = draft.decisions.get(subject)
    finding = Finding(
        id=subject,
        label=entry.name if entry else name,
        kind=kind,
        kind_label="MCP server"
        if mcp
        else (_kind_label(entry.kind) if entry else "Internal service"),
        product=entry.slug if entry else None,
        twin=twin,
        hostname=hostname,
        endpoint=endpoint,
        sources=sources,
        understood=understood,
        options=options,
        decision=decision if decision in options else default,
        proposed=decision not in options,
        facts=[f.id for f in evidence],
        endpoints=endpoints,
    )
    return finding, conflict


COMPANY = "company"


# Public suffixes of two labels that are common enough to matter. No list is bundled: this
# only keeps `acme.co.uk` from being read as the domain `co.uk`.
_TWO_LEVEL = frozenset(
    {
        "co.uk", "org.uk", "ac.uk", "gov.uk", "com.au", "net.au", "org.au", "edu.au",
        "co.nz", "co.jp", "ne.jp", "or.jp", "co.in", "co.za", "com.br", "com.mx", "com.ar",
        "com.cn", "com.hk", "com.sg", "com.tr", "com.tw", "co.kr", "co.il", "co.id",
    }
)  # fmt: skip


def _registrable(host: str) -> str:
    labels = host.split(".")
    last_two = ".".join(labels[-2:])
    return ".".join(labels[-3:]) if last_two in _TWO_LEVEL and len(labels) >= 3 else last_two


def _company_finding(
    project: Project, findings: list[Finding], draft: ImportDraft
) -> Finding | None:
    """When the imported hostnames share one domain the world's company does not use, the
    invented people would have addresses elsewhere than the systems they work in. Propose
    the company take that domain, and a name to match."""
    from collections import Counter

    from mirrordimensions.service.agents import _manifest  # pyright: ignore[reportPrivateUsage]

    hosts = [
        f.hostname
        for f in findings
        if f.hostname and f.kind in ("system", "mcp-server", "internal-service")
    ]
    if not hosts:
        return None
    counts = Counter(_registrable(h) for h in hosts)
    domain, _ = counts.most_common(1)[0]
    current = _manifest(project).company
    now = current.domain.lower()
    if now == domain or now.endswith("." + domain) or domain in _TWO_LEVEL:
        return None
    name = " ".join(w.capitalize() for w in domain.split(".")[0].replace("_", "-").split("-"))
    if not 2 <= len(name) <= 80:
        return None  # the manifest would refuse the company's name
    options = ["use-domain", "keep"]
    decision = draft.decisions.get(COMPANY)
    return Finding(
        id=COMPANY,
        label=f"{name} ({domain})",
        kind="company",
        kind_label="Company",
        sources=[f"hostnames of {len(hosts)} system(s)"],
        understood=(
            f"The systems are under {domain}; the world's company is {current.name} "
            f"({current.domain}). Using {domain} gives the invented people addresses where "
            "they work, and the company the matching name. Its people stay invented."
        ),
        options=options,
        # Only where every system is under the one domain is changing the company a default.
        decision=decision if decision in options else "use-domain" if len(counts) == 1 else "keep",
        proposed=decision not in options,
        facts=[],
    )


def _dns_for(dns: dict[str, Fact], host: str) -> list[Fact]:
    return [dns[host]] if host in dns else []


def _kind_label(kind: str) -> str:
    return kind.replace("-", " ").capitalize()


def _resource_finding(
    subject: str, facts: list[Fact], draft: ImportDraft, labels: dict[str, str]
) -> Finding:
    value = facts[0].value
    category = str(value["category"])
    label = str(value.get("hostname") or value.get("name") or subject)
    detail = f", {value['engine']}" if value.get("engine") else ""
    options = ["present", "leave-out"]
    decision = draft.decisions.get(subject)
    return Finding(
        id=subject,
        label=label,
        kind=category,
        kind_label=_RESOURCE_LABELS.get(category, category),
        sources=sorted({_source_label(f, labels) for f in facts}),
        understood=(
            f"{value.get('type', category)}{detail}: recorded under infrastructure, not built"
        ),
        options=options,
        decision=decision if decision in options else "present",
        proposed=decision not in options,
        facts=[f.id for f in facts],
    )


# -- tools: what each imported tool calls in a twin ------------------------------------------

_ARG = re.compile(r"\{([A-Za-z_][\w]*)(?:![a-z0-9]+)?\}")  # {name} or {name!b64}: no default


def tool_library(product: str) -> dict[str, Any]:
    """The MCP tools a twin can serve (`twins/<product>/mcp_tools.yaml`), or nothing."""
    import importlib

    from ruamel.yaml import YAML

    from mirrordimensions.twins.base import get_twin

    twin = get_twin(product)
    if twin is None:
        return {}
    package = type(twin).__module__.rsplit(".", 1)[0]
    path = Path(str(importlib.import_module(package).__file__)).parent / "mcp_tools.yaml"
    if not path.is_file():
        return {}
    return cast(dict[str, Any], YAML(typ="safe").load(path.read_text(encoding="utf-8")) or {})  # pyright: ignore[reportUnknownMemberType]


def _required(surface: dict[str, Any]) -> set[str]:
    return set(_ARG.findall(json.dumps(surface.get("steps", []))))


def _map_tools(
    finding: Finding, facts: list[Fact], included: dict[str, Finding], draft: ImportDraft
) -> None:
    tools = [f.value for f in facts if f.kind == "tool"]
    backing = [f for f in included.values() if f.twin and f.kind == "system"]
    libraries = {f.id: tool_library(str(f.twin)) for f in backing}
    for tool in tools:
        name = str(tool["name"])
        props = set(cast(dict[str, Any], tool.get("inputSchema", {})).get("properties", {}) or {})
        found: ToolMapping | None = None
        for system in backing:
            surface = cast(dict[str, Any], libraries[system.id].get("tools", {})).get(name)
            if surface is None:
                continue
            missing = sorted(_required(cast(dict[str, Any], surface)) - props)
            if missing:
                found = ToolMapping(
                    name=name,
                    mapped=False,
                    reason=(
                        f"{system.label} serves {name}, but this tool has no " + ", ".join(missing)
                    ),
                )
                continue
            found = ToolMapping(name=name, mapped=True, backed_by=system.id)
            break
        finding.tools.append(
            found
            or ToolMapping(name=name, mapped=False, reason="no system in this import serves it")
        )
    mapped = sum(1 for t in finding.tools if t.mapped)
    if not tools:
        finding.understood += "; no tool list was imported (export its tools/list)"
    else:
        finding.understood += (
            f"; {mapped} of {len(tools)} tool(s) mapped to systems that can be built"
        )
    server = next(
        (f.value for f in facts if f.kind == "system" and f.value.get("server_info")), None
    )
    if not mapped or server is None:
        if "granted" in finding.options:
            finding.options.remove("granted")
        if finding.decision == "granted":
            finding.decision = "unavailable"
        if server is None and tools:
            finding.understood += "; the export has no serverInfo with a name and version"


# -- deciding ---------------------------------------------------------------------------------


def decide(project: Project, subject: str, decision: str) -> ImportReview:
    """Settle a conflict (`<subject>.hostname` and the value to keep), or change a finding's
    decision (`<subject>` and one of its options)."""
    draft = _require(project)
    current = review(project, draft)
    conflict = next((c for c in current.conflicts if c.id == subject), None)
    if conflict is not None:
        values = [c.value for c in conflict.choices]
        if decision not in values:
            raise MirrorError(
                f"{decision!r} is not one of the values the sources give.",
                f"For {conflict.label}'s {conflict.field}: {', '.join(values)}.",
                f"Run: mirror world import decide {subject} <one of them>",
            )
        draft.settled[subject] = decision
        _save(project, draft)
        return review(project, draft)
    base = subject.removesuffix(".hostname")
    named = next((f for f in current.findings if f.id == base), None)
    if subject.endswith(".hostname") and named is not None:
        # A system no file gave a hostname for: the admin's own.
        host = decision.strip().lower().rstrip(".")
        if not _HOSTNAME.match(host) or not host.rsplit(".", 1)[-1][:1].isalpha():
            raise MirrorError(
                f"{decision!r} is not a hostname.",
                "A hostname is names joined by dots, such as wiki.northfield-logistics.com.",
                f"Run: mirror world import decide {subject} <hostname>",
            )
        taken = next((f for f in current.findings if f.hostname == host and f.id != base), None)
        if taken is not None:
            raise MirrorError(
                f"{host} is already the hostname of {taken.label}.",
                "Two systems cannot answer at one name.",
                "Give another.",
            )
        draft.settled[subject] = host
        _save(project, draft)
        return review(project, draft)
    finding = next((f for f in current.findings if f.id == subject), None)
    if finding is None:
        known = [f.id for f in current.findings] + [c.id for c in current.conflicts]
        raise MirrorError(
            f"Nothing in the import is called {subject!r}.",
            f"Findings and conflicts: {', '.join(known)}.",
            "Run: mirror world import show",
        )
    if decision not in finding.options:
        raise MirrorError(
            f"{decision!r} is not a decision for {finding.label}.",
            f"Choose one of: {', '.join(finding.options)}.",
            f"Run: mirror world import decide {subject} <decision>",
        )
    draft.decisions[subject] = decision
    _save(project, draft)
    return review(project, draft)


# -- applying ---------------------------------------------------------------------------------


def ready(project: Project, draft: ImportDraft | None = None) -> ImportReview:
    """The review, if it can be applied: every disagreement settled and every system kept
    has a hostname. Refuses, saying what is left, otherwise."""
    draft = draft or _require(project)
    current = review(project, draft)
    open_ = [c for c in current.conflicts if c.settled is None]
    if open_:
        raise MirrorError(
            f"{len(open_)} disagreement(s) between sources are not settled.",
            "; ".join(
                f"{c.label}'s {c.field}: " + " or ".join(ch.value for ch in c.choices)
                for c in open_
            ),
            f"Settle each: mirror world import decide {open_[0].id} <value>",
        )
    missing = [
        f.label
        for f in current.findings
        if f.kind in ("system", "mcp-server", "internal-service")
        and f.decision != "leave-out"
        and not f.hostname
    ]
    if missing:
        raise MirrorError(
            f"No file gave a hostname for {', '.join(missing)}.",
            "Every system in the world needs the hostname the agent uses for it.",
            "Give it one: mirror world import decide <subject>.hostname <hostname>; "
            "or leave it out: mirror world import decide <subject> leave-out",
        )
    return current


def apply_import(project: Project) -> list[Change]:
    """Write the reviewed import into mirror.yaml. Systems already defined are updated in
    place (matched by product); new ones are added; nothing else is removed."""
    from mirrordimensions.service.systems import edit_manifest

    draft = _require(project)
    current = ready(project, draft)
    changes: list[Change] = []
    applied: dict[str, list[str]] = {}
    tool_files: dict[str, tuple[str, str]] = {}
    # A system built from its specification keeps the file in the world's folder: where
    # each was read, by the finding it describes. Each is read again now, so that one
    # that cannot be used stops the import before anything is written.
    specs: dict[str, str] = {}
    for finding in current.findings:
        if finding.decision == "describe":
            specs[finding.id] = _specification(draft, finding)
    copies: dict[str, str] = {}

    def edit(data: Any) -> None:
        company = next((f for f in current.findings if f.id == COMPANY), None)
        if company is not None and company.decision == "use-domain":
            name, _, domain = company.label.rpartition(" (")
            before = {"name": data["company"]["name"], "domain": data["company"]["domain"]}
            data["company"]["name"], data["company"]["domain"] = name, domain.rstrip(")")
            applied["company"] = sorted({i for f in current.findings for i in f.facts})
            changes.append(
                Change(
                    kind="company",
                    target="company",
                    what=f"Company: {company.label}, as its systems' hostnames are",
                    before=before,
                    applies="rebuild",
                )
            )
        if not data.get("apps"):  # a world started from the import has none yet
            data["apps"] = []
        apps = cast(list[dict[str, Any]], data["apps"])
        ids_for: dict[str, str] = {}
        for finding in current.findings:
            if finding.kind == "mcp-server" or finding.decision == "leave-out":
                continue
            if finding.kind in ("system", "internal-service"):
                app_id = _put_system(apps, finding, changes)
                ids_for[finding.id] = app_id
                if finding.id in specs:
                    kept = f"specs/{app_id}.yaml"
                    made = next(a for a in apps if a.get("id") == app_id)
                    made.pop("build", None)
                    made.pop("product", None)
                    made["kind"] = "described-service"
                    made["visibility"] = "granted"
                    made["described"] = {"spec": kept}
                    copies[kept] = specs[finding.id]
                applied[f"apps.{app_id}"] = finding.facts
        for finding in current.findings:
            if finding.kind != "mcp-server" or finding.decision == "leave-out":
                continue
            app_id, files = _put_mcp(apps, finding, ids_for, draft, changes)
            applied[f"apps.{app_id}"] = finding.facts
            tool_files.update(files)
        infra = cast(list[dict[str, Any]], data.setdefault("infrastructure", []))
        for finding in current.findings:
            if finding.kind not in _RESOURCE_LABELS or finding.decision == "leave-out":
                continue
            name = finding.label
            entry = {"name": name, "kind": finding.kind, "source": "import"}
            fact = next(f for f in draft.facts if f.id == finding.facts[0])
            if fact.value.get("type"):
                entry["type"] = fact.value["type"]
            if fact.value.get("engine"):
                entry["engine"] = fact.value["engine"]
            if not any(i.get("name") == name and i.get("kind") == finding.kind for i in infra):
                infra.append(entry)
                changes.append(
                    Change(
                        kind="system",
                        target=name,
                        what=f"{finding.kind_label} {name}: recorded under infrastructure",
                        applies="rebuild",
                    )
                )
            applied[f"infrastructure.{name}"] = finding.facts

    edit_manifest(project, edit)
    for rel, (text, _) in tool_files.items():  # gathered while mirror.yaml was edited
        make_dir((project.root / rel).parent)
        write_text(project.root / rel, text)
    for rel, text in copies.items():
        make_dir((project.root / rel).parent)
        write_text(project.root / rel, text)
    draft.applied = applied
    _save(project, draft)
    return changes


def _specification(draft: ImportDraft, finding: Finding) -> str:
    """The description a system is to be built from, as it is kept with the world
    (decision 0034): its shapes only. Prose, examples and contacts are left out, like every
    secret and person an import meets, and what is left is checked to be usable."""
    from io import StringIO

    from ruamel.yaml import YAML

    from mirrordimensions.importers.scrub import person_like, secret_like
    from mirrordimensions.twins.base import (
        compile_description,
        description_shapes,
        read_description,
    )

    wanted = {
        (f.source.file, f.source.origin)
        for f in draft.facts
        if f.id in finding.facts and f.source.importer == "openapi"
    }
    read = next(
        (s for s in draft.sources if s.importer == "openapi" and (s.file, s.origin) in wanted),
        None,
    )
    path = Path(read.path) if read and read.path else None
    if path is None or not path.is_file():
        raise MirrorError(
            f"The specification of {finding.label} is no longer where it was read.",
            f"It was read from {read.path if read else 'a file that was not recorded'}.",
            "Read it again: mirror world import <file>; or decide otherwise: "
            f"mirror world import decide {finding.id} unavailable",
        )

    def unwanted(value: str, name: str) -> bool:
        # Names of fields and of operations are shapes; values that could be a credential
        # or reach a person are not kept.
        if name in ("name", "operationId", "summary", "url", "$ref", "type", "format", "in"):
            return False
        return secret_like(value) or person_like(value)

    kept = description_shapes(read_description(path), unwanted)
    compile_description(kept, path.name)
    out = StringIO()
    writer = YAML()
    writer.default_flow_style = False
    writer.dump(kept, out)  # pyright: ignore[reportUnknownMemberType]
    return (
        f"# {finding.label}, as read from {path.name}: its shapes only. Descriptions, examples\n"
        "# and contacts were left out. Edit it here; the world is built from this file.\n"
        + out.getvalue()
    )


def _unique_id(apps: list[dict[str, Any]], wanted: str) -> str:
    taken = {str(a.get("id", "")).lower() for a in apps}
    base = (slug(wanted) or "system")[:20].strip("-")
    if not base[:1].isalpha():
        base = f"system-{base}"[:20].strip("-")  # an id starts with a letter
    candidate, n = base, 2
    while candidate.lower() in taken:
        candidate, n = f"{base[:17]}-{n}", n + 1
    return candidate


def _put_system(apps: list[dict[str, Any]], finding: Finding, changes: list[Change]) -> str:
    entry = resolve(finding.product or "") if finding.product else None
    kind = entry.kind if entry else "internal-service"
    product = finding.twin or (entry.slug if entry else None)
    # The same system already in mirror.yaml: by product, then by hostname (an internal
    # service has no product, and applying twice must not add it twice).
    existing = (
        next((a for a in apps if product and a.get("product") == product), None)
        or next(
            (
                a
                for a in apps
                if finding.hostname
                and str(a.get("hostname", "")).lower() == finding.hostname
                and a.get("kind") != "mcp-server"
            ),
            None,
        )
        or next(
            (a for a in apps if finding.twin and a.get("kind") == kind and not a.get("product")),
            None,
        )
    )
    visibility = finding.decision if finding.decision in ("granted", "denied", "present") else None
    if existing is not None:
        before = {k: existing.get(k) for k in ("hostname", "visibility")}
        existing["hostname"] = finding.hostname
        if visibility:
            existing["visibility"] = visibility
        if finding.decision == "unavailable":
            existing["build"] = "unavailable"
        changes.append(
            Change(
                kind="system",
                target=str(existing["id"]),
                what=f"{finding.label}: hostname {finding.hostname}"
                + (f", {visibility}" if visibility else "")
                + (
                    ", built from its specification (simulated)"
                    if finding.decision == "describe"
                    else ""
                ),
                before=before,
                applies="rebuild",
            )
        )
        return str(existing["id"])
    app_id = _unique_id(apps, KIND_IDS.get(kind, "") or finding.product or finding.label)
    app: dict[str, Any] = {"id": app_id, "kind": kind}
    if product:
        app["product"] = product
    app["hostname"] = finding.hostname
    app["visibility"] = visibility or "present"
    if finding.decision == "unavailable":
        app["build"] = "unavailable"
    apps.append(app)
    changes.append(
        Change(
            kind="system",
            target=app_id,
            what=f"{finding.label} added at {finding.hostname}"
            + (
                " (recorded, not built: no twin yet)"
                if finding.decision == "unavailable"
                else ", built from its specification (simulated)"
                if finding.decision == "describe"
                else f", {visibility}"
            ),
            applies="rebuild",
        )
    )
    return app_id


def _put_mcp(
    apps: list[dict[str, Any]],
    finding: Finding,
    ids_for: dict[str, str],
    draft: ImportDraft,
    changes: list[Change],
) -> tuple[str, dict[str, tuple[str, str]]]:
    """An MCP server: its served tool list is the export's, cut to the tools that map; its
    surfaces say what each calls in the systems backing it."""
    from io import StringIO

    from ruamel.yaml import YAML

    name = finding.id.removeprefix("mcp:")
    existing = next(
        (
            a
            for a in apps
            if a.get("kind") == "mcp-server" and a.get("hostname") == finding.hostname
        ),
        None,
    )
    app_id = str(existing["id"]) if existing else _unique_id(apps, name)
    app: dict[str, Any] = existing if existing is not None else {"id": app_id}
    app.update({"kind": "mcp-server", "hostname": finding.hostname, "visibility": "granted"})
    files: dict[str, tuple[str, str]] = {}
    mapped = [t for t in finding.tools if t.mapped and ids_for.get(str(t.backed_by))]
    server = next(
        (
            f.value
            for f in draft.facts
            if f.subject == finding.id and f.kind == "system" and f.value.get("server_info")
        ),
        None,
    )
    if finding.decision == "granted" and mapped and server is not None:
        defs = {
            str(f.value["name"]): f.value
            for f in draft.facts
            if f.subject == finding.id and f.kind == "tool"
        }
        export = {
            "serverInfo": server["server_info"],
            "protocolVersions": server.get("protocol_versions") or ["2025-06-18"],
            "instructions": server.get("instructions", ""),
            "tools": [defs[t.name] for t in mapped],
        }
        backends: dict[str, Any] = {}
        surfaces: dict[str, Any] = {}
        for t in mapped:
            system_id = ids_for[str(t.backed_by)]
            library = tool_library(_twin_of(apps, system_id))
            backends[system_id] = {"auth": library.get("auth", "Bearer")}
            surface = json.loads(json.dumps(library["tools"][t.name]))
            for step in surface.get("steps", []):
                if step.get("app") == "self":
                    step["app"] = system_id
            surfaces[t.name] = surface
        mapping = {"endpoint": finding.endpoint or "/mcp", "backends": backends, "tools": surfaces}
        yaml = YAML()
        yaml.default_flow_style = False
        buffer = StringIO()
        yaml.dump(mapping, buffer)  # pyright: ignore[reportUnknownMemberType]
        tools_rel, surfaces_rel = f"tools/{app_id}.json", f"tools/{app_id}.surfaces.yaml"
        header = (
            "# Written by `mirror world import apply` from the imported tool list\n"
            "# (decision 0025):\n"
            "# what each tool calls in the systems that back it.\n"
        )
        files[tools_rel] = (json.dumps(export, indent=2) + "\n", "tools")
        files[surfaces_rel] = (header + buffer.getvalue(), "surfaces")
        app["serves"] = {
            "tools_from": {"file": tools_rel},
            "surfaces": surfaces_rel,
            "backed_by": sorted(backends),
        }
        app.pop("build", None)
        what = f"MCP server {name} at {finding.hostname}, {len(mapped)} tool(s)"
        unmapped = [t.name for t in finding.tools if not t.mapped]
        if unmapped:
            what += f"; not served (no system backs them): {', '.join(unmapped)}"
    else:
        app["build"] = "unavailable"
        app.pop("serves", None)
        what = (
            f"MCP server {name} at {finding.hostname}: recorded, not built "
            "(no tool maps to a system that can be built)"
        )
    if existing is None:
        apps.append(app)
    changes.append(Change(kind="system", target=app_id, what=what, applies="rebuild"))
    return app_id, files


def _twin_of(apps: list[dict[str, Any]], app_id: str) -> str:
    return str(next(a for a in apps if a.get("id") == app_id).get("product") or "")


def provenance(project: Project) -> dict[str, list[dict[str, Any]]]:
    """For each entry the import wrote to mirror.yaml, the facts it came from."""
    draft = _require(project)
    by_id = {f.id: f for f in draft.facts}
    return {
        entry: [by_id[i].model_dump() for i in ids if i in by_id]
        for entry, ids in draft.applied.items()
    }
