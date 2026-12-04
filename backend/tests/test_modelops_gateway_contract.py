"""Focused contract tests for a shared OpenAI-compatible AI gateway."""

from __future__ import annotations

from unittest.mock import patch

import httpx
import pytest

from app.ai.providers.errors import AIProviderError
from app.ai.providers.llm import OpenAICompatibleLLMProvider
from app.ai.providers.openai_compat import (
    _json_headers,
    normalize_chat_completions_url,
    post_chat_completions,
    normalize_embeddings_url,
    post_embeddings,
)
from app.ai.providers.vlm import OpenAICompatibleVLMProvider
from app.core.config import Settings


_GATEWAY = "https://gateway.example.test"
_MODELOPS_GATEWAY = "https://modelops-gateway.openlink.kr"
_SYNTHETIC_KEY = "synthetic-gateway-key"


def test_shared_gateway_paths_are_openai_compatible() -> None:
    assert normalize_chat_completions_url(_GATEWAY) == (
        "https://gateway.example.test/v1/chat/completions"
    )
    assert normalize_embeddings_url(_GATEWAY) == (
        "https://gateway.example.test/v1/embeddings"
    )


def test_llm_gateway_uses_configured_alias_without_interface_change() -> None:
    captured: dict[str, object] = {}

    def fake_post_chat_completions(**kwargs):
        captured.update(kwargs)
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": '{"schema_version":"profile-candidate-v1"}'},
                }
            ]
        }

    settings = Settings(
        llm_base_url=_GATEWAY,
        llm_api_key="",
        llm_model="llm-alias",
    )
    provider = OpenAICompatibleLLMProvider(settings)

    with patch(
        "app.ai.providers.llm.post_chat_completions",
        side_effect=fake_post_chat_completions,
    ):
        result = provider.complete_json(system_prompt="system", user_prompt="user")

    assert result["schema_version"] == "profile-candidate-v1"
    assert captured["base_url"] == _GATEWAY
    assert captured["payload"]["model"] == "llm-alias"


def test_vlm_gateway_keeps_alias_and_image_url_payload() -> None:
    captured: dict[str, object] = {}

    def fake_post_chat_completions(**kwargs):
        captured.update(kwargs)
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": "visible text"},
                }
            ]
        }

    settings = Settings(
        vlm_base_url=_GATEWAY,
        vlm_api_key="",
        vlm_model="vlm-alias",
    )
    provider = OpenAICompatibleVLMProvider(settings)

    with patch(
        "app.ai.providers.vlm.post_chat_completions",
        side_effect=fake_post_chat_completions,
    ):
        text = provider.transcribe_image(
            image_bytes=b"fake-image",
            mime_type="image/png",
        )

    assert text == "visible text"
    assert captured["base_url"] == _GATEWAY
    payload = captured["payload"]
    assert payload["model"] == "vlm-alias"
    content = payload["messages"][1]["content"]
    assert content[0]["type"] == "text"
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_embedding_gateway_keeps_alias_and_1024_dimensions(
    monkeypatch,
) -> None:
    captured: dict[str, object] = {}

    def fake_post(self, url, *, headers=None, json=None, **kwargs):
        captured["url"] = url
        captured["payload"] = json
        return httpx.Response(
            200,
            json={
                "data": [{"index": 0, "embedding": [0.01] * 1024}],
                "model": "embedding-alias",
            },
        )

    monkeypatch.setattr(httpx.Client, "post", fake_post)
    settings = Settings(
        embedding_base_url=_GATEWAY,
        embedding_api_key="",
        embedding_model="embedding-alias",
        embedding_dimensions=1024,
    )

    data = post_embeddings(
        base_url=settings.embedding_base_url,
        api_key=settings.embedding_api_key,
        payload={
            "model": settings.embedding_model,
            "input": ["gateway compatibility"],
        },
        timeout_seconds=settings.embedding_request_timeout_seconds,
    )

    assert settings.embedding_dimensions == 1024
    assert captured["url"] == "https://gateway.example.test/v1/embeddings"
    assert captured["payload"]["model"] == "embedding-alias"
    assert captured["payload"]["input"] == ["gateway compatibility"]
    assert len(data["data"][0]["embedding"]) == 1024


@pytest.mark.parametrize(
    ("client_key", "expected"),
    [
        (None, None),
        ("", None),
        ("   ", None),
        ("  test-talent-scope  ", "test-talent-scope"),
    ],
)
@pytest.mark.parametrize("gateway_key", [None, "", "synthetic-gateway-key"])
def test_modelops_client_identity_header_covers_all_gateway_endpoints(
    monkeypatch: pytest.MonkeyPatch,
    client_key: str | None,
    expected: str | None,
    gateway_key: str | None,
) -> None:
    """Same optional ID on Chat (LLM/VLM), Embedding, count, capabilities."""
    from app.ai.providers.model_capabilities import fetch_model_capabilities
    from app.ai.providers.token_count import count_chat_prompt_tokens

    if gateway_key is None:
        monkeypatch.delenv("MODELOPS_API_KEY", raising=False)
    else:
        monkeypatch.setenv("MODELOPS_API_KEY", gateway_key)
    provider_key = "change-me" if gateway_key else "api-auth"
    expected_auth = gateway_key or "api-auth"

    if client_key is None:
        monkeypatch.delenv("MODELOPS_CLIENT_KEY", raising=False)
    else:
        monkeypatch.setenv("MODELOPS_CLIENT_KEY", client_key)

    calls: list[tuple[str, dict[str, str], str | None]] = []

    def fake_post(self, url, *, headers=None, json=None, **kwargs):
        headers_copy = dict(headers or {})
        model = json.get("model") if isinstance(json, dict) else None
        calls.append((url, headers_copy, model))
        if url.endswith("/token-count"):
            return httpx.Response(
                200,
                json={
                    "status": "VERIFIED",
                    "model": model,
                    "prompt_tokens": 42,
                    "context_window": 8192,
                },
            )
        if url.endswith("/embeddings"):
            return httpx.Response(200, json={"data": []})
        content = "visible text" if model == "vlm-alias" else '{"status":"ok"}'
        return httpx.Response(
            200,
            json={"choices": [{"finish_reason": "stop", "message": {"content": content}}]},
        )

    def fake_get(self, url, *, headers=None, **kwargs):
        calls.append((url, dict(headers or {}), None))
        return httpx.Response(
            200,
            json={"status": "VERIFIED", "id": "llm-alias", "context_window": 8192},
        )

    monkeypatch.setattr(httpx.Client, "post", fake_post)
    monkeypatch.setattr(httpx.Client, "get", fake_get)

    settings = Settings(
        llm_base_url=_MODELOPS_GATEWAY,
        llm_api_key=provider_key,
        llm_model="llm-alias",
        vlm_base_url=_MODELOPS_GATEWAY,
        vlm_api_key=provider_key,
        vlm_model="vlm-alias",
    )

    assert OpenAICompatibleLLMProvider(settings).complete_json(
        system_prompt="system", user_prompt="user"
    ) == {"status": "ok"}
    assert OpenAICompatibleVLMProvider(settings).transcribe_image(
        image_bytes=b"fake-image"
    ) == "visible text"
    assert post_embeddings(
        base_url=_MODELOPS_GATEWAY,
        api_key=provider_key,
        payload={"model": "bge-m3", "input": ["text"]},
        timeout_seconds=1,
    ) == {"data": []}
    count = count_chat_prompt_tokens(
        settings,
        system_prompt="system",
        user_prompt="user",
        enable_thinking=False,
    )
    assert count.prompt_tokens == 42
    caps = fetch_model_capabilities(settings)
    assert caps.context_window == 8192

    assert len(calls) == 5
    assert {url for url, _, _ in calls} == {
        _MODELOPS_GATEWAY + "/v1/chat/completions",
        _MODELOPS_GATEWAY + "/v1/embeddings",
        _MODELOPS_GATEWAY + "/v1/token-count",
        _MODELOPS_GATEWAY + "/v1/models/llm-alias/capabilities",
    }
    assert {model for _, _, model in calls if model} == {
        "llm-alias",
        "vlm-alias",
        "bge-m3",
    }
    for _url, headers, _model in calls:
        assert headers["Content-Type"] == "application/json"
        assert headers["Authorization"] == f"Bearer {expected_auth}"
        if expected is None:
            assert "X-AI-Client" not in headers
        else:
            assert headers["X-AI-Client"] == expected


@pytest.mark.parametrize("suffix", ["", ":443", "/v1", "/v1/chat/completions"])
def test_gateway_auth_key_and_conflict(monkeypatch, suffix):
    url = _MODELOPS_GATEWAY + suffix
    monkeypatch.setenv("MODELOPS_API_KEY", _SYNTHETIC_KEY)
    monkeypatch.setenv("MODELOPS_CLIENT_KEY", "synthetic-client")
    for legacy in ("", "change-me", _SYNTHETIC_KEY):
        headers = _json_headers(legacy, base_url=url, request_url=url)
        assert headers["Authorization"] == f"Bearer {_SYNTHETIC_KEY}"
        assert headers["X-AI-Client"] == "synthetic-client"
    with pytest.raises(AIProviderError, match="Conflicting"):
        _json_headers("other-key", base_url=url, request_url=url)


@pytest.mark.parametrize("url", [
    "http://modelops-gateway.openlink.kr",
    _MODELOPS_GATEWAY + ":444",
    _MODELOPS_GATEWAY + ".evil.test",
    "https://user@modelops-gateway.openlink.kr",
    "https://modelops-gateway.openlink.kr@evil.test",
    _MODELOPS_GATEWAY + "?query=1",
    _MODELOPS_GATEWAY + "#fragment",
    _MODELOPS_GATEWAY + "\\evil.test",
    "https://provider.example.test",
])
def test_non_gateway_never_gets_modelops_credentials(monkeypatch, url):
    monkeypatch.setenv("MODELOPS_API_KEY", _SYNTHETIC_KEY)
    monkeypatch.setenv("MODELOPS_CLIENT_KEY", "synthetic-client")
    for legacy in ("", "change-me"):
        assert _json_headers(legacy, base_url=url, request_url=url) == {
            "Content-Type": "application/json"
        }
    assert _json_headers("legacy-key", base_url=url, request_url=url) == {
        "Content-Type": "application/json", "Authorization": "Bearer legacy-key"
    }
    with pytest.raises(AIProviderError, match="cannot be used"):
        _json_headers(_SYNTHETIC_KEY, base_url=url, request_url=url)


def test_gateway_requires_both_configured_and_request_origin(monkeypatch):
    monkeypatch.setenv("MODELOPS_API_KEY", _SYNTHETIC_KEY)
    monkeypatch.setenv("MODELOPS_CLIENT_KEY", "synthetic-client")
    other = "https://provider.example.test"
    for base, url in ((_MODELOPS_GATEWAY, other), (other, _MODELOPS_GATEWAY)):
        assert _json_headers("", base_url=base, request_url=url) == {
            "Content-Type": "application/json"
        }


@pytest.mark.parametrize("key", ["change-me", "bad key", "bad\nkey", "bad\u2603key"])
def test_malformed_gateway_key_is_rejected_without_echo(monkeypatch, key):
    monkeypatch.setenv("MODELOPS_API_KEY", key)
    with pytest.raises(AIProviderError) as exc:
        _json_headers("", base_url=_MODELOPS_GATEWAY, request_url=_MODELOPS_GATEWAY)
    assert str(exc.value) == "Invalid ModelOps Gateway credential format"
    assert key not in str(exc.value)


@pytest.mark.parametrize("kind", ["llm", "vlm", "embedding", "capabilities", "token-count"])
@pytest.mark.parametrize("status", [302, 307, 401, 403, 503])
def test_gateway_http_failure_does_not_redirect_retry_or_echo(monkeypatch, kind, status, caplog):
    from app.ai.providers.model_capabilities import fetch_model_capabilities
    from app.ai.providers.token_count import count_chat_prompt_tokens

    monkeypatch.setenv("MODELOPS_API_KEY", _SYNTHETIC_KEY)
    monkeypatch.setenv("MODELOPS_CLIENT_KEY", "synthetic-client")
    calls = []

    def handler(request):
        calls.append(request)
        assert request.url.host == "modelops-gateway.openlink.kr"
        assert request.headers["authorization"] == f"Bearer {_SYNTHETIC_KEY}"
        assert request.headers["x-ai-client"] == "synthetic-client"
        return httpx.Response(
            status,
            json={"status": _SYNTHETIC_KEY, "error": "synthetic-document-body"},
            headers={"Location": "https://provider.example.test"},
        )

    original_client = httpx.Client

    def client_factory(*args, **kwargs):
        assert kwargs.get("follow_redirects") is False
        return original_client(*args, transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "Client", client_factory)
    settings = Settings(
        llm_base_url=_MODELOPS_GATEWAY, llm_api_key="", llm_model="llm-alias",
        vlm_base_url=_MODELOPS_GATEWAY, vlm_api_key="", vlm_model="vlm-alias",
    )
    with pytest.raises(AIProviderError) as exc:
        if kind == "llm":
            OpenAICompatibleLLMProvider(settings).complete_json(
                system_prompt="system", user_prompt="user"
            )
        elif kind == "vlm":
            OpenAICompatibleVLMProvider(settings).transcribe_image(image_bytes=b"test")
        elif kind == "embedding":
            post_embeddings(
                base_url=_MODELOPS_GATEWAY, api_key="",
                payload={"model": "bge-m3", "input": ["test"]}, timeout_seconds=1,
            )
        elif kind == "capabilities":
            fetch_model_capabilities(settings)
        else:
            count_chat_prompt_tokens(
                settings, system_prompt="system", user_prompt="user", enable_thinking=False,
            )
    assert len(calls) == 1
    assert f"HTTP {status}" in str(exc.value)
    assert _SYNTHETIC_KEY not in str(exc.value) + caplog.text
    assert "synthetic-document-body" not in str(exc.value) + caplog.text
