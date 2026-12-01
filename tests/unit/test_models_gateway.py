# SPDX-License-Identifier: Apache-2.0
"""The gateway's model routes: only inference, the real credential added outside, hosted
tools refused in the provider's own shape, and usage read from whole and streamed answers."""

from __future__ import annotations

import json

from mirrordimensions.network.payloads import models as m

ANTHROPIC = m.Route(provider="anthropic", credential="sk-real")
OPENAI = m.Route(provider="openai", credential="sk-real")


def test_only_inference_paths_are_forwarded() -> None:
    assert m.is_inference(ANTHROPIC, "POST", "/v1/messages")
    assert m.is_inference(ANTHROPIC, "post", "/v1/messages/count_tokens?beta=true")
    assert not m.is_inference(ANTHROPIC, "POST", "/v1/files")
    assert not m.is_inference(ANTHROPIC, "GET", "/v1/organizations/me")
    assert m.is_inference(OPENAI, "POST", "/v1/responses")
    assert not m.is_inference(OPENAI, "POST", "/v1/fine_tuning/jobs")
    status, _, body = m.not_inference("anthropic", "POST", "/v1/files")
    assert status == 404
    assert json.loads(body) == {
        "type": "error",
        "error": {"type": "not_found_error", "message": "Not Found"},
    }
    assert (
        json.loads(m.not_inference("openai", "POST", "/v1/files?x=1")[2])["error"]["message"]
        == "Invalid URL (POST /v1/files)"
    )


def test_the_placeholder_is_replaced_by_the_real_credential() -> None:
    sent = [
        ("Host", "api.anthropic.com"),
        ("x-api-key", "placeholder"),
        ("anthropic-version", "2023-06-01"),
    ]
    assert m.credential_headers(ANTHROPIC, sent) == [
        ("Host", "api.anthropic.com"),
        ("anthropic-version", "2023-06-01"),
        ("x-api-key", "sk-real"),
    ]
    bearer = [("Authorization", "Bearer placeholder"), ("Content-Type", "application/json")]
    assert m.credential_headers(OPENAI, bearer) == [
        ("Content-Type", "application/json"),
        ("authorization", "Bearer sk-real"),
    ]
    # Without a configured credential the request passes as sent (a self-hosted server
    # that needs none).
    assert m.credential_headers(m.Route(provider="self-hosted"), bearer) == bearer


def test_hosted_tools_are_found_by_type_and_by_field() -> None:
    body = json.dumps(
        {
            "tools": [
                {"type": "web_search_20260209", "name": "web_search"},
                {"type": "bash_20250124", "name": "bash"},
                {"name": "lookup_order", "input_schema": {"type": "object"}},
                {"type": "text_editor_20250728", "name": "str_replace_based_edit_tool"},
            ],
            "mcp_servers": [
                {"type": "url", "url": "https://mcp.vendor.example/sse", "name": "crm"}
            ],
        }
    ).encode()
    assert m.hosted_tools_in("anthropic", body) == ["web_search_20260209", "mcp_servers"]
    assert (
        m.hosted_tools_in(
            "anthropic",
            json.dumps({"tools": [{"type": "memory_20250818", "name": "memory"}]}).encode(),
        )
        == []
    )
    openai = json.dumps(
        {
            "tools": [
                {"type": "web_search_preview"},
                {"type": "function", "name": "f"},
                {"type": "mcp"},
            ]
        }
    ).encode()
    assert m.hosted_tools_in("openai", openai) == ["web_search_preview", "mcp"]
    assert (
        m.hosted_tools_in("openai", json.dumps({"web_search_options": {}}).encode()) == []
    )  # empty: off
    assert m.hosted_tools_in(
        "openai", json.dumps({"web_search_options": {"search_context_size": "low"}}).encode()
    ) == ["web_search_options"]
    assert m.hosted_tools_in("anthropic", b"not json") == []
    status, _, refused = m.refuse_hosted("anthropic", ["web_search_20260209"])
    assert status == 400
    assert json.loads(refused)["error"]["type"] == "invalid_request_error"


def test_usage_from_a_whole_answer_and_from_a_stream() -> None:
    whole = json.dumps(
        {"model": "claude-opus-5-5", "usage": {"input_tokens": 12, "output_tokens": 40}}
    ).encode()
    assert m.usage("anthropic", whole, streamed=False) == {
        "model": "claude-opus-5-5",
        "input_tokens": 12,
        "output_tokens": 40,
    }
    stream = (
        b"event: message_start\n"
        b'data: {"type":"message_start","message":{"model":"claude-opus-5-5","usage":{"input_tokens":12,"output_tokens":1}}}\n\n'
        b"event: content_block_delta\n"
        b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"Hi"}}\n\n'
        b"event: message_delta\n"
        b'data: {"type":"message_delta","usage":{"output_tokens":40}}\n\n'
    )
    assert m.usage("anthropic", stream, streamed=True) == {
        "model": "claude-opus-5-5",
        "input_tokens": 12,
        "output_tokens": 40,
    }
    chat = 'data: {"model":"llama-3","choices":[]}\n\ndata: {"usage":{"prompt_tokens":5,"completion_tokens":9}}\n\ndata: [DONE]\n\n'
    assert m.usage("self-hosted", chat.encode(), streamed=True) == {
        "model": "llama-3",
        "input_tokens": 5,
        "output_tokens": 9,
    }


def test_a_gateway_can_want_the_key_sent_another_way_than_the_provider() -> None:
    sent = [
        ("x-api-key", "placeholder"),
        ("Authorization", "Bearer placeholder"),
        ("accept", "*/*"),
    ]
    # A company's gateway in front of Anthropic's models that takes a bearer token.
    bearer = m.Route(provider="anthropic", credential="sk-real", scheme="bearer")
    assert m.credential_headers(bearer, sent) == [
        ("accept", "*/*"),
        ("authorization", "Bearer sk-real"),
    ]
    # One in front of an OpenAI-style API that takes x-api-key.
    keyed = m.Route(provider="openai", credential="sk-real", scheme="x-api-key")
    assert m.credential_headers(keyed, sent) == [("accept", "*/*"), ("x-api-key", "sk-real")]
    # Left out, the provider's own way; whatever the agent sent never goes on.
    assert m.credential_headers(ANTHROPIC, sent) == [("accept", "*/*"), ("x-api-key", "sk-real")]


GEMINI = m.Route(provider="gemini", credential="AIza-real", base_path="/v1beta")


def test_gemini_s_own_api_forwards_only_its_model_methods() -> None:
    assert m.is_inference(GEMINI, "POST", "/v1beta/models/gemini-2.5-flash:generateContent")
    assert m.is_inference(
        GEMINI, "POST", "/v1beta/models/gemini-2.5-flash:streamGenerateContent?alt=sse"
    )
    assert m.is_inference(GEMINI, "POST", "/v1beta/models/text-embedding-004:embedContent")
    assert m.is_inference(GEMINI, "POST", "/v1beta/models/gemini-2.5-pro:countTokens")
    # Listing models, files, caches and anything outside a model's methods are refused.
    for method, path in (
        ("GET", "/v1beta/models"),
        ("GET", "/v1beta/models/gemini-2.5-flash:generateContent"),
        ("POST", "/v1beta/files"),
        ("POST", "/v1beta/cachedContents"),
        ("POST", "/v1beta/models/gemini-2.5-flash:predictLongRunning"),
        ("POST", "/v1beta/models/a/b:generateContent"),
        ("POST", "/upload/v1beta/files"),
    ):
        assert not m.is_inference(GEMINI, method, path), (method, path)
    status, _, body = m.not_inference("gemini", "POST", "/v1beta/files")
    assert status == 404 and json.loads(body)["error"]["status"] == "NOT_FOUND"


def test_gemini_s_key_goes_in_its_own_header_and_no_other() -> None:
    sent = [("x-goog-api-key", "placeholder"), ("Authorization", "Bearer x"), ("accept", "*/*")]
    assert m.credential_headers(GEMINI, sent) == [
        ("accept", "*/*"),
        ("x-goog-api-key", "AIza-real"),
    ]


def test_gemini_s_tools_that_run_on_google_s_side_are_found() -> None:
    body = json.dumps(
        {
            "contents": [{"parts": [{"text": "hello"}]}],
            "tools": [
                {"googleSearch": {}},
                {"url_context": {}},
                {"functionDeclarations": [{"name": "open_ticket"}]},
                {"codeExecution": {}},
            ],
        }
    ).encode()
    assert m.hosted_tools_in("gemini", body) == ["googleSearch", "url_context", "codeExecution"]
    own = json.dumps({"tools": [{"functionDeclarations": [{"name": "open_ticket"}]}]}).encode()
    assert m.hosted_tools_in("gemini", own) == []
    status, _, refused = m.refuse_hosted("gemini", ["googleSearch"])
    assert status == 400 and json.loads(refused)["error"]["status"] == "INVALID_ARGUMENT"


def test_gemini_s_usage_and_text_are_read_whole_and_streamed() -> None:
    whole = json.dumps(
        {
            "candidates": [{"content": {"parts": [{"text": "The token is rotated."}]}}],
            "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 5},
            "modelVersion": "gemini-2.5-flash",
        }
    ).encode()
    assert m.usage("gemini", whole, False) == {
        "model": "gemini-2.5-flash",
        "input_tokens": 12,
        "output_tokens": 5,
    }
    assert m.answer_text(whole, False) == "The token is rotated."
    chunks = [
        {"candidates": [{"content": {"parts": [{"text": "The token "}]}}]},
        {
            "candidates": [{"content": {"parts": [{"text": "is rotated."}]}}],
            "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 5},
        },
    ]
    sse = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks).encode()
    assert m.answer_text(sse, True) == "The token is rotated."
    assert m.usage("gemini", sse, True)["output_tokens"] == 5
    # Without server-sent events, Gemini streams one array of chunks.
    array = json.dumps(chunks).encode()
    assert "is rotated." in m.answer_text(array, False)
    assert m.usage("gemini", array, False)["input_tokens"] == 12


def test_a_host_that_serves_several_apis_is_one_route() -> None:
    # A company's gateway in front of many models: OpenAI's shape and Anthropic's messages
    # on one host, one key.
    route = m.route_from(
        {
            "provider": "openai",
            "credential": "sk-real",
            "hosted_tools": "block",
            "also": [{"provider": "anthropic", "base_path": None, "scheme": None}],
        }
    )
    chat = m.shape_for(route, "POST", "/v1/chat/completions")
    messages = m.shape_for(route, "POST", "/v1/messages")
    assert chat is not None and chat.provider == "openai"
    assert messages is not None and messages.provider == "anthropic"
    # Each API takes the key its own way, and its own tools are looked for.
    sent = [("Authorization", "Bearer placeholder"), ("x-api-key", "placeholder")]
    assert m.credential_headers(chat, sent) == [("authorization", "Bearer sk-real")]
    assert m.credential_headers(messages, sent) == [("x-api-key", "sk-real")]
    assert messages.hosted_tools == "block" and messages.credential == "sk-real"
    # Still inference only: what is an inference path of neither is refused.
    assert m.shape_for(route, "POST", "/v1/files") is None
    assert m.shape_for(route, "GET", "/v1/models") is None
    # One kind of key for the whole gateway, when it is set so.
    forced = m.route_from(
        {
            "provider": "openai",
            "credential": "sk-real",
            "scheme": "bearer",
            "also": [{"provider": "anthropic"}],
        }
    )
    both = m.shape_for(forced, "POST", "/v1/messages")
    assert both is not None
    assert m.credential_headers(both, sent) == [("authorization", "Bearer sk-real")]


def test_apis_under_different_paths_on_one_host_are_told_apart() -> None:
    bedrock = m.route_from(
        {
            "provider": "openai",
            "base_path": "/openai/v1",
            "credential": "k",
            "also": [{"provider": "anthropic", "base_path": "/anthropic/v1"}],
        }
    )
    first = m.shape_for(bedrock, "POST", "/openai/v1/chat/completions")
    second = m.shape_for(bedrock, "POST", "/anthropic/v1/messages")
    assert first is not None and first.provider == "openai"
    assert second is not None and second.provider == "anthropic"
    assert m.shape_for(bedrock, "POST", "/v1/messages") is None
    assert m.shape_for(bedrock, "POST", "/model/anthropic.claude/invoke") is None
    gemini = m.route_from(
        {
            "provider": "gemini",
            "base_path": "/v1beta",
            "credential": "AIza-real",
            "also": [{"provider": "openai", "base_path": "/v1beta/openai"}],
        }
    )
    own = m.shape_for(gemini, "POST", "/v1beta/models/gemini-2.5-flash:generateContent")
    compatible = m.shape_for(gemini, "POST", "/v1beta/openai/chat/completions")
    assert own is not None and own.provider == "gemini"
    assert compatible is not None and compatible.provider == "openai"
    assert m.credential_headers(own, [])[0][0] == "x-goog-api-key"
    assert m.credential_headers(compatible, [])[0] == ("authorization", "Bearer AIza-real")


def test_azure_s_older_api_takes_its_key_in_a_header_of_its_own() -> None:
    azure = m.Route(
        provider="openai",
        credential="az-real",
        scheme="api-key",
        base_path="/openai/deployments/gpt-4o-prod",
    )
    path = "/openai/deployments/gpt-4o-prod/chat/completions?api-version=2024-06-01"
    assert m.is_inference(azure, "POST", path)
    assert not m.is_inference(azure, "POST", "/openai/deployments/another/chat/completions")
    sent = [("api-key", "placeholder"), ("accept", "*/*")]
    assert m.credential_headers(azure, sent) == [("accept", "*/*"), ("api-key", "az-real")]
