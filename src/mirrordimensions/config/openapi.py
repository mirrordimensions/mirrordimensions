# SPDX-License-Identifier: Apache-2.0
"""A Swagger 2.0 description read as the OpenAPI 3 one it corresponds to.

Many vendors still publish their API in the older form. Everything that reads a description
reads OpenAPI 3, so a 2.0 file is rewritten into that form as it is read: where the host
and base path are, where shared shapes are kept, how a request's body and a response's
shape are declared. Nothing is fetched and nothing is run; what the file does not say is
not made up.
"""

# A description is untyped JSON.
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false

from __future__ import annotations

import re
from typing import Any

_METHODS = ("get", "put", "post", "delete", "options", "head", "patch")
_MOVED = (
    ("#/definitions/", "#/components/schemas/"),
    ("#/parameters/", "#/components/parameters/"),
    ("#/responses/", "#/components/responses/"),
)
# What a 2.0 parameter says about its value, which OpenAPI 3 keeps under `schema`.
_VALUE = (
    "type",
    "format",
    "items",
    "enum",
    "default",
    "minimum",
    "maximum",
    "minLength",
    "maxLength",
    "pattern",
)
_FORM = "application/x-www-form-urlencoded"
_UPLOAD = "multipart/form-data"
_JSON = "application/json"


def _map(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def is_swagger2(doc: Any) -> bool:
    return isinstance(doc, dict) and str(doc.get("swagger", "")).startswith("2.")


def _refs(node: Any) -> Any:
    """A copy with each reference pointing at where OpenAPI 3 keeps what it names."""
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        for key, value in node.items():
            if key == "$ref" and isinstance(value, str):
                for old, new in _MOVED:
                    if value.startswith(old):
                        value = new + value[len(old) :]
                        break
                out[key] = value
            else:
                out[str(key)] = _refs(value)
        return out
    if isinstance(node, list):
        return [_refs(v) for v in node]
    return node


def _kinds(given: Any, fallback: Any) -> list[str]:
    for listed in (given, fallback):
        if isinstance(listed, list) and listed:
            return [str(k) for k in listed]
    return [_JSON]


def _parameter(param: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in param.items() if k in ("name", "in", "required", "description")}
    schema = {k: param[k] for k in _VALUE if k in param}
    if schema:
        out["schema"] = schema
    return out


def _response(response: Any, produces: list[str]) -> Any:
    if not isinstance(response, dict) or "$ref" in response:
        return response
    out: dict[str, Any] = {"description": str(response.get("description", ""))}
    schema = response.get("schema")
    examples = _map(response.get("examples"))
    if isinstance(schema, dict) and schema.get("type") != "file":
        content: dict[str, Any] = {}
        for kind in produces:
            media: dict[str, Any] = {"schema": schema}
            if kind in examples:
                media["example"] = examples[kind]
            content[kind] = media
        out["content"] = content
    elif isinstance(schema, dict):
        out["content"] = {"application/octet-stream": {}}
    if isinstance(response.get("headers"), dict):
        out["headers"] = response["headers"]
    return out


def _operation(
    op: dict[str, Any], shared: list[Any], doc: dict[str, Any], named: dict[str, Any]
) -> dict[str, Any]:
    consumes = _kinds(op.get("consumes"), doc.get("consumes"))
    produces = _kinds(op.get("produces"), doc.get("produces"))
    out = {k: v for k, v in op.items() if k not in ("parameters", "consumes", "produces")}
    params: list[Any] = []
    body: dict[str, Any] | None = None
    fields: dict[str, Any] = {}
    needed: list[str] = []
    upload = False
    own = _list(op.get("parameters"))
    for raw in [*shared, *own]:
        param = raw
        if isinstance(raw, dict) and str(raw.get("$ref", "")).startswith("#/parameters/"):
            param = named.get(str(raw["$ref"])[len("#/parameters/") :])
        if not isinstance(param, dict):
            continue
        where = param.get("in")
        if where == "body":
            body = param
        elif where == "formData":
            name = str(param.get("name", ""))
            upload = upload or param.get("type") == "file"
            fields[name] = (
                {"type": "string", "format": "binary"}
                if param.get("type") == "file"
                else {k: param[k] for k in _VALUE if k in param}
            )
            if param.get("required"):
                needed.append(name)
        elif raw is param:
            params.append(_parameter(param))
        else:
            params.append(raw)  # a shared one, kept by its reference
    if params:
        out["parameters"] = params
    if body is not None:
        schema = _map(body.get("schema"))
        kinds = [k for k in consumes if k not in (_FORM, _UPLOAD)] or [_JSON]
        out["requestBody"] = {
            "required": bool(body.get("required")),
            "content": {kind: {"schema": schema} for kind in kinds},
        }
    elif fields:
        form: dict[str, Any] = {"type": "object", "properties": fields}
        if needed:
            form["required"] = needed
        kind = _UPLOAD if upload or (_UPLOAD in consumes and _FORM not in consumes) else _FORM
        out["requestBody"] = {"required": bool(needed), "content": {kind: {"schema": form}}}
    responses = _map(op.get("responses"))
    out["responses"] = {str(code): _response(r, produces) for code, r in responses.items()}
    return out


def _security(scheme: Any) -> Any:
    if not isinstance(scheme, dict):
        return scheme
    kind = scheme.get("type")
    if kind == "basic":
        return {"type": "http", "scheme": "basic"}
    if kind == "oauth2":
        return {"type": "oauth2", "flows": {}}
    return {k: v for k, v in scheme.items() if k in ("type", "name", "in", "description")}


def _servers(doc: dict[str, Any]) -> list[dict[str, str]]:
    host = str(doc.get("host") or "")
    base = str(doc.get("basePath") or "").rstrip("/")
    if base and not base.startswith("/"):
        base = "/" + base
    if host and re.fullmatch(r"[A-Za-z0-9.{}_-]+(:[0-9]+)?", host):
        schemes = _list(doc.get("schemes"))
        scheme = "https" if not schemes or "https" in schemes else str(schemes[0])
        return [{"url": f"{scheme}://{host}{base}"}]
    return [{"url": base}] if base else []


def as_openapi3(doc: Any) -> Any:
    """A Swagger 2.0 description as OpenAPI 3. Anything else is returned as it is."""
    if not is_swagger2(doc):
        return doc
    named = _map(doc.get("parameters"))
    produces = _kinds(None, doc.get("produces"))
    paths: dict[str, Any] = {}
    for path, item in _map(doc.get("paths")).items():
        if not isinstance(item, dict):
            continue
        shared = _list(item.get("parameters"))
        kept: dict[str, Any] = {}
        for key, value in item.items():
            if key in _METHODS and isinstance(value, dict):
                kept[key] = _operation(value, shared, doc, named)
            elif key != "parameters":
                kept[str(key)] = value
        paths[str(path)] = kept
    components: dict[str, Any] = {}
    if isinstance(doc.get("definitions"), dict):
        components["schemas"] = doc["definitions"]
    plain = {
        str(k): _parameter(v)
        for k, v in named.items()
        if isinstance(v, dict) and v.get("in") not in ("body", "formData")
    }
    if plain:
        components["parameters"] = plain
    if isinstance(doc.get("responses"), dict):
        components["responses"] = {
            str(k): _response(v, produces) for k, v in doc["responses"].items()
        }
    if isinstance(doc.get("securityDefinitions"), dict):
        components["securitySchemes"] = {
            str(k): _security(v) for k, v in doc["securityDefinitions"].items()
        }
    out: dict[str, Any] = {"openapi": "3.0.3", "info": doc.get("info") or {}}
    servers = _servers(doc)
    if servers:
        out["servers"] = servers
    out["paths"] = paths
    if components:
        out["components"] = components
    for key in ("security", "tags", "externalDocs"):
        if key in doc:
            out[key] = doc[key]
    return _refs(out)
