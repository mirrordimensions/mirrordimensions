# SPDX-License-Identifier: Apache-2.0
"""The gateway's model routes: only inference, the real credential added outside, hosted
tools refused in the provider's own shape, and usage read from whole and streamed answers."""

from __future__ import annotations

import base64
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


def _frame(payload: dict[str, object], kind: str = "chunk") -> bytes:
    """One of Amazon's binary stream frames, as its documentation lays them out."""
    name, value = b":event-type", kind.encode()
    headers = bytes([len(name)]) + name + b"\x07" + len(value).to_bytes(2, "big") + value
    body = json.dumps(payload).encode()
    total = 12 + len(headers) + len(body) + 4
    prelude = total.to_bytes(4, "big") + len(headers).to_bytes(4, "big")
    return prelude + b"\x00" * 4 + headers + body + b"\x00" * 4


def test_bedrock_s_own_api_is_inference_only_and_takes_a_bearer_key() -> None:
    route = m.route_from(
        {
            "provider": "openai",
            "base_path": "/openai/v1",
            "credential": "bedrock-key",
            "also": [
                {"provider": "anthropic", "base_path": "/anthropic/v1"},
                {"provider": "aws-bedrock"},
            ],
        }
    )
    model = "us.anthropic.claude-sonnet-4-5-20250929-v1:0"
    for operation in ("invoke", "invoke-with-response-stream", "converse", "converse-stream"):
        shape = m.shape_for(route, "POST", f"/model/{model}/{operation}")
        assert shape is not None and shape.provider == "aws-bedrock", operation
        assert m.credential_headers(shape, []) == [("authorization", "Bearer bedrock-key")]
    named = "/model/arn%3Aaws%3Abedrock%3Aus-east-1%3A111122223333%3Ainference-profile%2Fx/converse"
    assert m.shape_for(route, "POST", named) is not None
    # Nothing else of Bedrock's is forwarded: not other operations, not other methods.
    for method, path in (
        ("POST", f"/model/{model}/invoke-with-bidirectional-stream"),
        ("POST", "/guardrail/abc/version/1/apply"),
        ("POST", "/async-invoke"),
        ("GET", f"/model/{model}/converse"),
        ("POST", f"/model/{model}/converse/more"),
        ("POST", "/model/a/b/converse"),
    ):
        assert m.shape_for(route, method, path) is None, path
    status, headers, body = m.not_inference("aws-bedrock", "POST", "/async-invoke")
    assert status == 404 and json.loads(body) == {"message": "Unknown operation"}
    assert ["x-amzn-ErrorType", "UnknownOperationException"] in headers


def test_bedrock_s_hosted_tools_are_seen_in_both_request_shapes() -> None:
    own = {"toolSpec": {"name": "lookup", "inputSchema": {"json": {}}}}
    converse = {"messages": [], "toolConfig": {"tools": [own, {"cachePoint": {"type": "default"}}]}}
    assert m.hosted_tools_in("aws-bedrock", json.dumps(converse).encode()) == []
    converse["toolConfig"]["tools"].append({"systemTool": {"name": "nova_grounding"}})  # type: ignore[index]
    assert m.hosted_tools_in("aws-bedrock", json.dumps(converse).encode()) == ["systemTool"]
    # A Claude model through invoke takes Anthropic's request.
    invoke = {
        "anthropic_version": "bedrock-2023-05-31",
        "tools": [{"type": "web_search_20250305", "name": "web_search"}, {"name": "lookup"}],
    }
    assert m.hosted_tools_in("aws-bedrock", json.dumps(invoke).encode()) == ["web_search_20250305"]
    status, _, body = m.refuse_hosted("aws-bedrock", ["systemTool"])
    assert status == 400 and "systemTool" in json.loads(body)["message"]


def test_usage_is_read_from_bedrock_s_answers_whole_and_streamed() -> None:
    whole = {
        "output": {"message": {"role": "assistant", "content": [{"text": "Booked."}]}},
        "usage": {
            "inputTokens": 31,
            "outputTokens": 7,
            "totalTokens": 38,
            "cacheReadInputTokens": 4,
        },
    }
    assert m.usage("aws-bedrock", json.dumps(whole).encode(), False) == {
        "input_tokens": 31,
        "output_tokens": 7,
        "cache_read_tokens": 4,
    }
    assert m.answer_text(json.dumps(whole).encode(), False) == "Booked."
    # converse-stream: frames that hold the events themselves.
    stream = (
        _frame({"role": "assistant"}, "messageStart")
        + _frame({"contentBlockIndex": 0, "delta": {"text": "Boo"}}, "contentBlockDelta")
        + _frame({"contentBlockIndex": 0, "delta": {"text": "ked."}}, "contentBlockDelta")
        + _frame({"usage": {"inputTokens": 31, "outputTokens": 7}, "metrics": {}}, "metadata")
    )
    assert m.usage("aws-bedrock", stream, True) == {"input_tokens": 31, "output_tokens": 7}
    assert m.answer_text(stream, True) == "Booked."
    # invoke-with-response-stream: each frame wraps one of the model's own events.
    wrap = lambda event: _frame({"bytes": base64.b64encode(json.dumps(event).encode()).decode()})  # noqa: E731
    start = {"type": "message_start", "message": {"model": "claude", "usage": {"input_tokens": 12}}}
    invoked = (
        wrap(start)
        + wrap({"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Done"}})
        + wrap({"type": "message_delta", "usage": {"output_tokens": 3}})
    )
    assert m.usage("aws-bedrock", invoked, True) == {
        "model": "claude",
        "input_tokens": 12,
        "output_tokens": 3,
    }
    # A stream cut short, or bytes that are not frames at all, reads as nothing more.
    assert m.usage("aws-bedrock", stream[:-9], True) == {}
    assert m.usage("aws-bedrock", b"\x00\x00\x00\x05junk", True) == {}
    assert m.usage("aws-bedrock", b"\xff" * 64, True) == {}


def test_claude_on_vertex_is_anthropic_s_request_under_google_s_path() -> None:
    route = m.route_from(
        {
            "provider": "openai",
            "base_path": "/v1/projects/northfield-ops/locations/global/endpoints/openapi",
            "credential": "ya29.token",
            "also": [{"provider": "google-vertex"}],
        }
    )
    base = "/v1/projects/northfield-ops/locations/global/publishers/anthropic/models/"
    for call in ("claude-sonnet-4-5@20250929:rawPredict", "claude-opus-4-1:streamRawPredict"):
        shape = m.shape_for(route, "POST", base + call)
        assert shape is not None and shape.provider == "google-vertex", call
        assert m.credential_headers(shape, [])[0] == ("authorization", "Bearer ya29.token")
    chat = m.shape_for(route, "POST", route.base_path + "/chat/completions")  # type: ignore[operator]
    assert chat is not None and chat.provider == "openai"
    for path in (
        base + "claude-opus-4-1:predict",
        base.replace("anthropic", "google") + "gemini-2.5-flash:generateContent",
        "/v1/projects/northfield-ops/locations/global/endpoints",
        "/v1/projects/northfield-ops/locations/global/batchPredictionJobs",
        base + "claude-opus-4-1:rawPredict/more",
    ):
        assert m.shape_for(route, "POST", path) is None, path
    body = {"anthropic_version": "vertex-2023-10-16", "tools": [{"type": "web_search_20250305"}]}
    assert m.hosted_tools_in("google-vertex", json.dumps(body).encode()) == ["web_search_20250305"]
    status, _, refused = m.not_inference("google-vertex", "POST", "/v1/x")
    assert status == 404 and json.loads(refused)["error"]["status"] == "NOT_FOUND"
    sse = b'event: message_start\ndata: {"type":"message_start","message":{"model":"claude","usage":{"input_tokens":9}}}\n\n'
    assert m.usage("google-vertex", sse, True) == {"model": "claude", "input_tokens": 9}


HAIKU = {
    "type": "model",
    "id": "claude-haiku-5-5",
    "display_name": "Claude Haiku 5.5",
    "created_at": "2026-09-30T00:00:00Z",
}
SONNET = {**HAIKU, "id": "claude-sonnet-5-5", "display_name": "Claude Sonnet 5.5"}


def test_a_request_for_the_list_of_models_is_answered_with_the_worlds_own() -> None:
    """Decision 0048: the list, and each model in it, in the provider's own shape, from the
    entries the provider gave on the host; nothing is forwarded."""
    route = m.Route(provider="anthropic", credential="sk-real", listed=[HAIKU, SONNET])
    status, headers, body = m.model_list(route, "GET", "/v1/models?limit=1000") or (0, [], b"")
    assert status == 200 and ["Content-Type", "application/json"] in headers
    assert json.loads(body) == {
        "data": [HAIKU, SONNET],
        "first_id": "claude-haiku-5-5",
        "has_more": False,
        "last_id": "claude-sonnet-5-5",
    }
    one = m.model_list(route, "GET", "/v1/models/claude-sonnet-5-5")
    assert one is not None and json.loads(one[2]) == SONNET
    missing = m.model_list(route, "GET", "/v1/models/claude-opus-5-5")
    assert missing is not None and missing[0] == 404
    assert json.loads(missing[2])["error"] == {
        "type": "not_found_error",
        "message": "model: claude-opus-5-5",
    }
    # Anything else is not a list request: it is refused as before.
    assert m.model_list(route, "POST", "/v1/models") is None
    assert m.model_list(route, "GET", "/v1/files") is None
    assert m.model_list(route, "GET", "/v1/models/a/b") is None
    assert m.model_list(m.Route(provider="anthropic"), "GET", "/v1/models") is None
    gemini = m.Route(provider="gemini", listed=[HAIKU])
    assert m.model_list(gemini, "GET", "/v1/models") is None


def test_the_openai_shape_and_a_route_under_another_prefix() -> None:
    entry = {"id": "gpt-5.5", "object": "model", "created": 1767225600, "owned_by": "openai"}
    route = m.Route(provider="openai", base_path="/openai/v1", listed=[entry])
    found = m.model_list(route, "GET", "/openai/v1/models")
    assert found is not None and json.loads(found[2]) == {"object": "list", "data": [entry]}
    assert m.model_list(route, "GET", "/v1/models") is None
    assert m.route_from({"provider": "openai", "listed": [entry]}).listed == [entry]


def test_tokens_written_to_the_cache_are_counted() -> None:
    """Anthropic counts cache writes apart from input; a stream reports them at its start."""
    stream = (
        b'event: message_start\ndata: {"type":"message_start","message":{"model":"claude-haiku-5-5",'
        b'"usage":{"input_tokens":12,"cache_creation_input_tokens":17780,'
        b'"cache_read_input_tokens":62083,"cache_creation":{"ephemeral_5m_input_tokens":17780},'
        b'"output_tokens":1}}}\n\n'
        b'event: message_delta\ndata: {"type":"message_delta","usage":{"output_tokens":1671}}\n\n'
    )
    found = m.usage("anthropic", stream, True)
    assert found["input_tokens"] == 12
    assert found["cache_write_tokens"] == 17780
    assert found["cache_read_tokens"] == 62083
    assert found["output_tokens"] == 1671
