# SPDX-License-Identifier: Apache-2.0
"""An OpenAPI 3 description (YAML or JSON) of an API the agent calls.

The API's title names the product (through the catalog) or, failing that, an internal
service; its first absolute server URL is the production hostname; each operation is an
endpoint. Contact details and descriptions are not read: only titles, servers, methods,
paths, operation ids and summaries.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, cast

from mirrordimensions.config.openapi import as_openapi3, is_swagger2
from mirrordimensions.importers import ImportResult
from mirrordimensions.importers._common import fact, host_of, product, subject_for

METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")


_STAND_IN = re.compile(
    r"^(your|my|some|sample)[-_]?"
    r"(domain|company|org|organization|instance|subdomain|site|tenant|server|host|workspace"
    r"|account|api|name)$"
)


def placeholder(host: str) -> bool:
    """Whether a server address is a stand-in for the reader's own (`your-domain.atlassian.net`,
    `api.example.com`) and so names no host a system could be given. A description published
    for many customers is written this way, and the world's own hostname is asked for."""
    labels = host.lower().split(".")
    reserved = labels[-1] in ("example", "test", "invalid", "localhost") or (
        len(labels) >= 2 and labels[-2] == "example" and labels[-1] in ("com", "org", "net")
    )
    return reserved or any(
        _STAND_IN.match(label) or label in ("example", "placeholder") for label in labels
    )


class OpenApi:
    name = "openapi"
    label = "API specification"

    def detect(self, path: Path, data: Any) -> bool:
        return is_swagger2(data) or (
            isinstance(data, dict)
            and str(cast(dict[str, Any], data).get("openapi", "")).startswith("3.")
        )

    def read(self, path: Path, data: Any) -> ImportResult:
        doc = cast(dict[str, Any], as_openapi3(data))
        title = str(cast(dict[str, Any], doc.get("info") or {}).get("title") or path.stem)
        entry = product(title)
        subject = subject_for(entry, title)
        out = ImportResult(importer=self.name, file=path.name)
        system: dict[str, Any] = {"name": entry.name if entry else title}
        if entry is not None:
            system["product"] = entry.slug
        else:
            system["kind"] = "internal-service"
        out.facts.append(fact(self.name, path.name, "info.title", "system", subject, system))
        for i, server in enumerate(cast(list[dict[str, Any]], doc.get("servers") or [])):
            url = str(server.get("url", ""))
            for var, spec in cast(dict[str, Any], server.get("variables") or {}).items():
                url = url.replace(
                    "{" + var + "}", str(cast(dict[str, Any], spec).get("default", ""))
                )
            found = host_of(url)
            if found and not placeholder(found[0]):
                out.facts.append(
                    fact(
                        self.name,
                        path.name,
                        f"servers[{i}].url",
                        "hostname",
                        subject,
                        {"hostname": found[0], "base_path": found[1]},
                    )
                )
                break
        count = 0
        for route, item in sorted(cast(dict[str, Any], doc.get("paths") or {}).items()):
            path_item = cast(dict[str, Any], item or {})
            for method in METHODS:
                if method not in path_item:
                    continue
                op = cast(dict[str, Any], path_item.get(method) or {})
                value = {"method": method.upper(), "path": route}
                if op.get("operationId"):
                    value["operation"] = str(op["operationId"])
                if op.get("summary"):
                    value["summary"] = str(op["summary"])
                out.facts.append(
                    fact(
                        self.name, path.name, f"paths.{route}.{method}", "endpoint", subject, value
                    )
                )
                count += 1
        out.summary = f"{count} endpoint(s) of {system['name']}"
        return out
