import httpx
import pytest

from ragdb.domain.models import ChatPromptMessage
from ragdb.infrastructure.chat.ollama import OllamaChatModel
from ragdb.infrastructure.chat.openai_compatible import OpenAICompatibleChatModel


def test_openai_compatible_chat_uses_expected_request() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        return httpx.Response(200, json={"choices": [{"message": {"content": "答案"}}]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    model = OpenAICompatibleChatModel("gpt-test", "https://example.test/v1/", "secret", 12, client)
    assert model.complete([ChatPromptMessage(role="user", content="问题")]).content == "答案"
    assert seen["url"] == "https://example.test/v1/chat/completions"
    assert seen["auth"] == "Bearer secret"


def test_cloud_chat_requires_api_key() -> None:
    model = OpenAICompatibleChatModel("gpt-test", "https://example.test/v1", None, 12)
    with pytest.raises(RuntimeError, match="RAGDB_CHAT__CLOUD_API_KEY"):
        model.complete([ChatPromptMessage(role="user", content="问题")])


def test_ollama_chat_uses_expected_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://localhost:11434/api/chat"
        return httpx.Response(200, json={"message": {"content": "本地答案"}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    model = OllamaChatModel("qwen", "http://localhost:11434/", 12, client)
    assert model.complete([ChatPromptMessage(role="system", content="规则")]).content == "本地答案"


def test_chat_adapters_normalize_invalid_responses() -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={})))
    model = OllamaChatModel("qwen", "http://localhost:11434", 12, client)
    with pytest.raises(RuntimeError, match="响应格式错误"):
        model.complete([ChatPromptMessage(role="user", content="问题")])


@pytest.mark.parametrize("body,expected", [
    ({"error": "model 'qwen2.5:7b' not found"}, "未安装"),
    ({"error": "unknown route"}, "服务地址"),
])
def test_ollama_404_explains_how_to_configure_chat(body, expected):
    client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(404, json=body)))
    model = OllamaChatModel("qwen2.5:7b", "http://localhost:11434", 12, client)
    with pytest.raises(RuntimeError) as failure:
        model.complete([ChatPromptMessage(role="user", content="问题")])
    assert expected in str(failure.value)
    assert "模型设置" in str(failure.value)
    assert "Client error" not in str(failure.value)


@pytest.mark.parametrize(("local", "payload"), [
    (True, {"done": False}),
    (True, {"done": True, "done_reason": "length"}),
    (True, {"error": "synthetic-private-value"}),
    (False, {"finish_reason": "length"}),
    (False, {"finish_reason": "content_filter"}),
    (False, {"finish_reason": "tool_calls"}),
])
def test_incomplete_nonstreaming_responses_are_not_answers(local, payload):
    record = {"message": {"content": "partial"}, **payload}
    response = record if local else {"choices": [record]}
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=response))) as client:
        model = (OllamaChatModel("m", "https://example.test", 5, client) if local else
                 OpenAICompatibleChatModel("m", "https://example.test", "key", 5, client))
        with pytest.raises(RuntimeError) as failure:
            model.complete([ChatPromptMessage(role="user", content="问题")])
        assert "synthetic-private-value" not in str(failure.value)


@pytest.mark.parametrize("local", [True, False])
def test_chat_connection_failure_omits_raw_errors(local):
    def fail(request):
        raise httpx.ConnectError("synthetic-private-value", request=request)

    with httpx.Client(transport=httpx.MockTransport(fail)) as client:
        model = (OllamaChatModel("m", "https://example.test", 5, client) if local else
                 OpenAICompatibleChatModel("m", "https://example.test", "key", 5, client))
        with pytest.raises(RuntimeError) as failure:
            model.complete([ChatPromptMessage(role="user", content="问题")])
        assert "synthetic-private-value" not in str(failure.value)
