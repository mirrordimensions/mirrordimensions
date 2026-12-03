# SPDX-License-Identifier: Apache-2.0
"""A CloudFormation template, in JSON or YAML: one written by hand, by the Serverless
Application Model, or by `cdk synth` (the templates an AWS CDK app writes to `cdk.out`).

It is read as Terraform state is: databases, queues, buckets, caches and DNS records become
resources, and a resource type of a vendor the catalog knows says that product is in use.

A template is a plan, not what exists. A name the template leaves to AWS, or builds from
parameters, is not known here: the resource is then named from its logical id (for a CDK
template, from its construct path, without the hash CDK appends), and the fact says it was
derived. Parameters marked NoEcho, secrets, access keys, references that resolve to a secret
and every value that looks like one are dropped and counted before anything is kept; users,
groups and other resources about people are skipped whole.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, cast

from mirrordimensions.importers import Fact, ImportResult
from mirrordimensions.importers._common import fact, product, subject_for
from mirrordimensions.importers.scrub import person_like, secret_like

CATEGORIES: dict[str, tuple[str, ...]] = {
    "database": (
        "AWS::RDS::DBInstance",
        "AWS::RDS::DBCluster",
        "AWS::DynamoDB::Table",
        "AWS::DynamoDB::GlobalTable",
        "AWS::Serverless::SimpleTable",
        "AWS::DocDB::DBCluster",
        "AWS::Neptune::DBCluster",
        "AWS::Redshift::Cluster",
    ),
    "queue": (
        "AWS::SQS::Queue",
        "AWS::SNS::Topic",
        "AWS::Kinesis::Stream",
        "AWS::MSK::Cluster",
    ),
    "bucket": ("AWS::S3::Bucket",),
    "cache": (
        "AWS::ElastiCache::CacheCluster",
        "AWS::ElastiCache::ReplicationGroup",
        "AWS::MemoryDB::Cluster",
    ),
    "dns": ("AWS::Route53::RecordSet", "AWS::Route53::RecordSetGroup"),
}
CATEGORY = {t: c for c, types in CATEGORIES.items() for t in types}
NAME_KEYS = (
    "DBInstanceIdentifier",
    "DBClusterIdentifier",
    "ClusterIdentifier",
    "TableName",
    "QueueName",
    "TopicName",
    "BucketName",
    "ReplicationGroupId",
    "ClusterName",
    "Name",
)
ENGINE_KEYS = ("Engine", "EngineVersion")
# Resources about people: never read.
PEOPLE_TYPES = re.compile(
    r"^AWS::(IAM::(User|Group|UserToGroupAddition)|IdentityStore::|SSO::Assignment|"
    r"Cognito::UserPool(User|Group|UserToGroupAttachment))"
)
# Resources that are a secret, or hold one: never read, and counted.
SECRET_TYPES = ("AWS::SecretsManager::Secret", "AWS::IAM::AccessKey")
# A reference CloudFormation replaces with a secret's value when the stack is deployed.
SECRET_REFERENCE = re.compile(r"\{\{resolve:(secretsmanager|ssm-secure):")
# Not vendors: AWS's own namespaces, and the template's own custom resources.
OWN_NAMESPACES = ("AWS", "Alexa", "Custom")
CDK_HASH = re.compile(r"[0-9A-F]{8}$")


class CloudFormation:
    name = "cloudformation"
    label = "CloudFormation template (or AWS CDK output)"

    def detect(self, path: Path, data: Any) -> bool:
        if not isinstance(data, dict):
            return False
        resources = cast(dict[str, Any], data).get("Resources")
        if not isinstance(resources, dict) or not resources:
            return False
        # Every resource of a template is a mapping with a Type such as AWS::S3::Bucket.
        return all(
            isinstance(r, dict) and "::" in str(cast(dict[str, Any], r).get("Type", ""))
            for r in cast(dict[str, Any], resources).values()
        )

    def read(self, path: Path, data: Any) -> ImportResult:
        doc = cast(dict[str, Any], data)
        out = ImportResult(importer=self.name, file=path.name)
        for parameter in cast(dict[str, Any], doc.get("Parameters") or {}).values():
            # Parameters are not read; one marked NoEcho is a secret, and counted as skipped.
            if isinstance(parameter, dict) and _true(cast(dict[str, Any], parameter).get("NoEcho")):
                out.skipped_secrets += 1
        resources = cast(dict[str, Any], doc.get("Resources") or {})
        from_cdk = "CDKMetadata" in resources or any(
            _cdk_path(cast(dict[str, Any], r)) for r in resources.values() if isinstance(r, dict)
        )
        kept = 0
        for logical, resource in resources.items():
            if not isinstance(resource, dict) or logical == "CDKMetadata":
                continue
            facts = self._resource(
                str(logical), cast(dict[str, Any], resource), from_cdk, path.name, out
            )
            kept += bool(facts)
            out.facts += facts
        out.summary = (
            f"{kept} resource(s) kept of {kept + sum(out.skipped.values()) + out.skipped_people}"
        )
        return out

    def _resource(
        self, logical: str, r: dict[str, Any], from_cdk: bool, file: str, out: ImportResult
    ) -> list[Fact]:
        kind = str(r.get("Type", ""))
        where = f"Resources.{logical}"
        props_any: Any = r.get("Properties")
        props = cast(dict[str, Any], props_any) if isinstance(props_any, dict) else {}
        if PEOPLE_TYPES.search(kind):
            out.skipped_people += 1
            return []
        if kind in SECRET_TYPES:
            out.skipped_secrets += 1
            return []
        out.skipped_secrets += _count_secrets(props)
        safe = {
            k: v
            for k, v in props.items()
            if isinstance(v, str) and v and not _secret(v, k) and not person_like(v, k)
        }
        category = CATEGORY.get(kind)
        if category == "dns":
            records: Any = props.get("RecordSets") if kind.endswith("Group") else [props]
            found: list[Fact] = []
            for record in cast(list[Any], records) if isinstance(records, list) else []:
                name: Any = (
                    cast(dict[str, Any], record).get("Name") if isinstance(record, dict) else None
                )
                host = name.rstrip(".").lower() if isinstance(name, str) else ""
                if "." not in host or _secret(host, "Name") or person_like(host, "Name"):
                    out.skipped["dns records without a full name"] = (
                        out.skipped.get("dns records without a full name", 0) + 1
                    )
                    continue
                found.append(
                    fact(
                        self.name,
                        file,
                        where,
                        "resource",
                        f"dns:{host}",
                        {"category": "dns", "hostname": host, "type": kind},
                    )
                )
            return found
        if category is not None:
            stated = next((safe[k] for k in NAME_KEYS if safe.get(k)), None)
            label = stated or _name_from(logical, r, from_cdk)
            value: dict[str, Any] = {"category": category, "name": label, "type": kind}
            engine = safe.get("Engine")
            if engine:
                value["engine"] = engine
            return [
                fact(
                    self.name,
                    file,
                    where,
                    "resource",
                    f"{category}:{label}",
                    value,
                    confidence="stated" if stated else "derived",
                )
            ]
        vendor = kind.split("::", 1)[0]
        if vendor and vendor not in OWN_NAMESPACES:
            entry = product(vendor)
            if entry is not None:
                return [
                    fact(
                        self.name,
                        file,
                        where,
                        "system",
                        subject_for(entry, vendor),
                        {
                            "product": entry.slug,
                            "name": entry.name,
                            "via": f"CloudFormation resource type {kind}",
                        },
                        confidence="derived",
                    )
                ]
        out.skipped["other resources"] = out.skipped.get("other resources", 0) + 1
        return []


def _true(value: Any) -> bool:
    return value is True or (isinstance(value, str) and value.strip().lower() == "true")


def _secret(value: str, key: str) -> bool:
    return bool(SECRET_REFERENCE.search(value)) or secret_like(value, key)


def _count_secrets(value: Any, key: str = "") -> int:
    """Values dropped as secret anywhere in a resource's properties: secret-looking by name or
    value, or a reference that resolves to a secret."""
    if isinstance(value, str):
        return int(_secret(value, key))
    if isinstance(value, dict):
        return sum(_count_secrets(v, str(k)) for k, v in cast(dict[Any, Any], value).items())
    if isinstance(value, list):
        return sum(_count_secrets(v, key) for v in cast(list[Any], value))
    return 0


def _cdk_path(r: dict[str, Any]) -> str:
    meta: Any = r.get("Metadata")
    path: Any = cast(dict[str, Any], meta).get("aws:cdk:path") if isinstance(meta, dict) else None
    return path if isinstance(path, str) else ""


def _name_from(logical: str, r: dict[str, Any], from_cdk: bool) -> str:
    """A name for a resource the template does not name: its CDK construct, or its logical id,
    written the way such resources are usually named (OrdersQueue4F2A9C1B: orders-queue). CDK
    appends its hash only to a construct below the stack's top level, so it is removed only
    where it is there."""
    base = logical
    parts = [p for p in _cdk_path(r).split("/") if p]
    if len(parts) >= 2:
        base = parts[-2] if parts[-1] in ("Resource", "Default") and len(parts) >= 3 else parts[-1]
    elif from_cdk and len(logical) > 8 and CDK_HASH.search(logical):
        base = logical[:-8]
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "-", base)
    return re.sub(r"[^a-z0-9]+", "-", words.lower()).strip("-") or logical.lower()
