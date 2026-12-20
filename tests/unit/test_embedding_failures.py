"""Separate model failures from parsing defects without logging service replies."""

import json
from urllib.request import HTTPRedirectHandler

import httpx
import pytest
from typer.testing import CliRunner

from ragdb.cli import app
from ragdb.infrastructure.embeddings.local import LocalEmbeddingProvider
from ragdb.infrastructure.embeddings.ollama import OllamaEmbeddingProvider
from ragdb.infrastructure.embeddings.openai_compatible import OpenAICompatibleEmbeddingProvider


def test_embedding_outage_leaves_a_useful_failed_report_without_provider_message(tmp_path, monkeypatch):
    def unavailable(request):
        raise httpx.ConnectError("private-model-response", request=request)

    settings = tmp_path / "config.toml"
    settings.write_text('[embedding]\nprovider = "ollama"\n', encoding="utf8")
    data = {
        "documents": [{"id": "only", "text": "The reader stores text."}],
        "queries": [{"id": "q", "query": "reader", "relevant": {"only": 1}}],
    }
    dataset = tmp_path / "data.json"
    dataset.write_text(json.dumps(data), encoding="utf8")
    output = tmp_path / "out.json"
    with httpx.Client(transport=httpx.MockTransport(unavailable)) as client:
        provider = OllamaEmbeddingProvider("fake", "http://localhost:11434", client=client)
        monkeypatch.setattr("ragdb.infrastructure.embeddings.create_embedding_provider", lambda _: provider)
        result = CliRunner().invoke(app, [
            "--config", str(settings), "evaluate", "run", str(output), "--dataset", str(dataset),
            "--min-recall", "0", "--min-mrr", "0",
        ])
    assert result.exit_code == 1, result.output
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["imports"]["only"]["error_type"] == "EmbeddingConnectionError"
    assert report["import_failures"] == {"EmbeddingConnectionError": 1}
    assert not report["passed"] and not report["index"]
    assert "嵌入" in result.output and "模型" in result.output
    assert "private-model-response" not in result.output + json.dumps(report)


def test_local_load_failure_is_safe_and_retryable():
    def load(_):
        raise OSError("private-model-response")

    provider = LocalEmbeddingProvider("fake", model_loader=load)
    with pytest.raises(RuntimeError, match="本地嵌入") as caught:
        provider.embed_texts(["test"])
    assert "private-model-response" not in str(caught.value)


@pytest.mark.parametrize("bad", [True, "1", 10**400])
def test_ollama_rejects_nonnumeric_and_out_of_range_entries(bad):
    def fake(_):
        return httpx.Response(200, json={"embeddings": [[bad]]})

    with httpx.Client(transport=httpx.MockTransport(fake)) as client:
        provider = OllamaEmbeddingProvider("test", "http://localhost", client=client)
        with pytest.raises(RuntimeError, match="向量"):
            provider.embed_texts(["test"])


def test_ollama_rejects_dimension_drift_between_calls():
    sizes = iter([2, 1])

    def respond(_):
        return httpx.Response(200, json={"embeddings": [[0.5] * next(sizes)]})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        provider = OllamaEmbeddingProvider("test", "http://localhost", client=client)
        provider.embed_texts(["first"])
        with pytest.raises(RuntimeError, match="维度"):
            provider.embed_texts(["second"])
        assert provider.dimension == 2


def test_only_initial_embedding_request_receives_authorization(monkeypatch):
    from types import SimpleNamespace
    from contextlib import nullcontext

    def fake_open(request, timeout):
        assert request.get_header("Authorization") == "Bearer local-example"
        follow = HTTPRedirectHandler().redirect_request(request, None, 302, "", {}, "https://other.invalid/")
        assert not follow.has_header("Authorization")
        return nullcontext(SimpleNamespace(read=lambda: b'{"data": [{"embedding": [1.0]}]}'))

    monkeypatch.setattr("ragdb.infrastructure.embeddings.openai_compatible.urlopen", fake_open)
    provider = OpenAICompatibleEmbeddingProvider("test", "https://provider.invalid", "local-example")
    assert provider.embed_texts(["test"]) == [[1.0]]
