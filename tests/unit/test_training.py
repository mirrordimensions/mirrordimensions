# SPDX-License-Identifier: Apache-2.0
"""Keeping worlds out of training data (decision 0050): the catalog's terms, the gateway's
refusal of models that are trained on and its opt-out, and the guard before a run."""

from __future__ import annotations

import json

import pytest

from mirrordimensions.catalog import models as catalog
from mirrordimensions.config.manifest import ModelRoute
from mirrordimensions.errors import MirrorError
from mirrordimensions.network.payloads import models as m
from mirrordimensions.service import training


def test_every_service_s_training_terms_are_dated_and_sourced_once_read() -> None:
    for service in catalog.services():
        t = service.training
        if t.status == "unknown":
            assert not t.checked and not t.trained_models and not t.request, service.id
        else:
            assert t.checked and t.sources and t.account, service.id


def test_the_terms_read_so_far() -> None:
    def status(host: str) -> str:
        return catalog.training_for("openai", host).status

    assert status("api.anthropic.com") == "opt-in"
    assert status("api.openai.com") == "opt-in"
    assert status("generativelanguage.googleapis.com") == "account"
    assert status("openrouter.ai") == "account"
    assert status("api.meta.ai") == "opt-in"
    assert status("api.example-unlisted.ai") == "unknown"
    assert catalog.training_for("self-hosted", "10.0.0.5").status == "no"


def test_meta_s_contributor_models_are_the_ones_trained_on() -> None:
    meta = catalog.get("meta").training
    assert meta.trains("muse-spark-1.3-contributor")
    assert meta.trains("MUSE-SPARK-1.2-CONTRIBUTOR")
    assert not meta.trains("muse-spark-1.3")


def test_the_model_a_call_asks_for_is_read_from_its_body_or_its_path() -> None:
    body = json.dumps({"model": "muse-spark-1.3-contributor", "input": "hi"}).encode()
    assert m.requested_model("openai", body, "/v1/responses") == "muse-spark-1.3-contributor"
    assert m.requested_model("anthropic", b'{"model":"claude-opus-5-5"}', "/v1/messages") == (
        "claude-opus-5-5"
    )
    path = "/v1beta/models/gemini-3-pro:streamGenerateContent?alt=sse"
    assert m.requested_model("gemini", b"{}", path) == "gemini-3-pro"
    bedrock = "/model/us.anthropic.claude-opus-5-5-v1%3A0/converse"
    assert m.requested_model("aws-bedrock", b"{}", bedrock) == "us.anthropic.claude-opus-5-5-v1:0"
    assert m.requested_model("openai", b"not json", "/v1/responses") == ""


def test_a_route_refuses_the_models_its_service_trains_on() -> None:
    route = m.route_from({"provider": "openai", "trained": ["*-contributor"]})
    assert m.is_trained(route, "muse-spark-1.3-contributor")
    assert not m.is_trained(route, "muse-spark-1.3")
    assert not m.is_trained(route, "")
    assert not m.is_trained(m.route_from({"provider": "openai"}), "muse-spark-1.3-contributor")


def test_a_refused_model_is_answered_as_one_the_provider_does_not_offer() -> None:
    status, _, raw = m.no_such_model("openai", "muse-spark-1.3-contributor")
    assert status == 404
    assert json.loads(raw)["error"]["message"] == (
        "The model 'muse-spark-1.3-contributor' does not exist"
    )
    status, _, raw = m.no_such_model("anthropic", "claude-x")
    assert (status, json.loads(raw)["error"]["type"]) == (404, "not_found_error")


def test_the_opt_out_is_merged_over_what_the_agent_sent() -> None:
    opt_out = {"provider": {"data_collection": "deny"}}
    sent = json.dumps({"model": "x", "provider": {"order": ["a"], "data_collection": "allow"}})
    merged = json.loads(m.with_opt_out(sent.encode(), opt_out) or b"")
    assert merged == {"model": "x", "provider": {"order": ["a"], "data_collection": "deny"}}
    # Nothing to add, already there, or not a JSON object: the body is left as it was.
    assert m.with_opt_out(sent.encode(), {}) is None
    assert m.with_opt_out(json.dumps(merged).encode(), opt_out) is None
    assert m.with_opt_out(b"[1, 2]", opt_out) is None
    assert m.with_opt_out(b"not json", opt_out) is None


def _route(host: str, provider: str = "openai") -> ModelRoute:
    return ModelRoute.model_validate({"name": "cloud", "provider": provider, "host": host})


def test_a_route_to_a_service_that_trains_by_default_is_refused_unless_allowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trains = catalog.Training(status="yes", account="Free use is trained on.")
    monkeypatch.setattr(catalog, "training_for", lambda provider, host: trains)
    with pytest.raises(MirrorError, match="trains its models on what it is sent") as caught:
        training.guard(_route("api.trains.example"), allow=False)
    assert training.FLAG in caught.value.fix
    allowed = training.guard(_route("api.trains.example"), allow=True)
    assert (allowed.status, allowed.allowed) == ("yes", True)
    assert "as you allowed" in (training.caution(allowed) or "")


def test_routes_that_do_not_train_pass_quietly_and_unread_ones_are_named() -> None:
    quiet = training.guard(_route("api.anthropic.com", "anthropic"), allow=False)
    assert (quiet.status, training.caution(quiet)) == ("opt-in", None)
    unread = training.guard(_route("api.fireworks.ai"), allow=False)
    assert "has not been checked" in (training.caution(unread) or "")
    account = training.guard(_route("openrouter.ai"), allow=False)
    assert "Privacy" in (training.caution(account) or "")
