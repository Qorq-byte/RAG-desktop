import json
from importlib.resources import files
from uuid import UUID

import pytest
from typer.testing import CliRunner

import ragdb.cli as cli
from ragdb.application.evaluation import OfflineEmbedding
from ragdb.auth import AuthError, AuthSession, account_settings
from ragdb.cli import app
from ragdb.config import AppSettings, StorageSettings
from ragdb.runtime import ApplicationRuntime


def test_offline_benchmark_uses_isolated_library_and_reports_metrics(tmp_path):
    output = tmp_path / "report.json"
    result = CliRunner().invoke(app, ["evaluate", "run", str(output), "--offline"])
    assert result.exit_code == 0, result.output
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["query_count"] == 16
    assert report["passed"]
    assert report["scope"] == "offline pipeline smoke test"
    assert report["metrics"]["recall"] >= .8
    assert set(report["metrics_at_k"]) == {"1", "3", "5", "10"}
    assert set(report["stage_recall"]) == {"vector", "keyword", "fusion", "results", "evidence"}
    evidence = report["queries"][0]["ranked_chunks"]["evidence"]
    assert evidence and all(item["chunk_id"] and item["characters"] > 0 for item in evidence)
    before = output.read_bytes()
    result = CliRunner().invoke(app, ["evaluate", "run", str(output), "--offline"])
    assert result.exit_code == 2
    assert output.read_bytes() == before


def test_structured_document_benchmark_parses_markdown_docx_and_pdf(tmp_path):
    dataset = files("ragdb").joinpath("evaluation_data/complex_documents.json")
    output = tmp_path / "structured-report.json"
    result = CliRunner().invoke(app, ["evaluate", "run", str(output), "--dataset", str(dataset), "--offline"])
    assert result.exit_code == 0, result.output
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["dataset"] == "ragdb-structured-documents-v1"
    assert report["query_count"] == 8
    assert report["passed"]
    assert report["metrics"]["recall"] >= .8
    assert report["metrics"]["mrr"] >= .75
    assert {query["id"] for query in report["queries"]} == {
        "markdown_heading", "markdown_failure", "word_paragraph", "word_table",
        "pdf_checksum", "pdf_credential", "secret_storage", "chunk_overlap",
    }


def test_chinese_keyword_benchmark_covers_long_questions_exact_terms_and_negatives(tmp_path, monkeypatch):
    dataset = files("ragdb").joinpath("evaluation_data/chinese_keyword.json")
    output = tmp_path / "chinese-keyword.json"
    monkeypatch.setenv("RAGDB_RETRIEVAL__KEYWORD_MATCH", "layered")
    result = CliRunner().invoke(app, ["evaluate", "run", str(output), "--dataset", str(dataset), "--offline"])

    assert result.exit_code == 0, result.output
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["retrieval"]["keyword_match"] == "layered"
    assert report["stage_recall"]["keyword"] == 1.0
    assert report["no_answer_queries"]["with_keyword_candidates"] == 0
    for row in report["queries"]:
        if row["relevant"]:
            assert row["ranked_chunks"]["keyword"][0]["source"] in row["relevant"], row["id"]


@pytest.mark.real_auth
def test_synthetic_evaluation_does_not_authenticate_or_create_account_library(tmp_path, monkeypatch):
    data_dir = tmp_path / "library"
    settings = AppSettings(storage=StorageSettings(data_dir=data_dir))
    monkeypatch.setattr(cli, "load_settings", lambda **_: settings)

    def forbid_auth(*_):
        pytest.fail("synthetic evaluation must not open account credentials")

    monkeypatch.setattr(cli, "AuthService", forbid_auth)
    dataset = tmp_path / "labels.json"
    dataset.write_text(json.dumps({"documents": [
        {"id": "valid", "text": "SQLite indexing reference."},
        {"id": "empty", "format": "markdown", "text": ""},
    ], "queries": [
        {"id": "q", "query": "SQLite", "relevant": {"valid": 1, "empty": 1}},
        {"id": "negative", "query": "weather forecast", "expect_no_answer": True},
    ]}), encoding="utf-8")
    output = tmp_path / "offline.json"
    result = CliRunner().invoke(app, ["evaluate", "run", str(output), "--offline", "--dataset", str(dataset)])

    assert result.exit_code == 1, result.output  # The missing labeled source lowers recall.
    assert not data_dir.exists()
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["imports"]["empty"]["status"] == "failed"
    assert report["queries"][0]["diagnosis"] == {"valid": "in_prompt", "empty": "not_indexed"}
    assert report["no_answer_queries"]["with_prompt_evidence"] == 1


@pytest.mark.real_auth
def test_existing_collection_evaluation_keeps_verification_and_uses_active_library(tmp_path, monkeypatch):
    user_id = UUID("c8db60d1-4896-407f-a233-49eb07c0a0c1")
    settings = AppSettings(storage=StorageSettings(data_dir=tmp_path / "library"))
    config = tmp_path / "current.toml"
    config.write_text("# retained config\n", encoding="utf-8")
    monkeypatch.setattr("ragdb.runtime.create_embedding_provider", lambda _: OfflineEmbedding())
    monkeypatch.setattr("ragdb.infrastructure.embeddings.create_embedding_provider", lambda _: OfflineEmbedding())
    runtime = ApplicationRuntime.from_config(config, settings=account_settings(settings, user_id))
    collection = runtime.collection_service().create("labelled")
    item = runtime.ingestion_service().ingest_text(collection, "SQLite labelled reference.")
    dataset = tmp_path / "labels.json"
    dataset.write_text(json.dumps({"queries": [{"id": "q", "query": "SQLite", "relevant": {item.uri: 1}}]}), encoding="utf-8")
    output = tmp_path / "existing.json"
    args = ["--config", str(config), "evaluate", "run", str(output), "--collection", "labelled", "--dataset", str(dataset)]

    class Auth:
        offline = True

        def __init__(self, _settings):
            pass

        def restore(self):
            if self.offline:
                raise AuthError("未登录")
            return AuthSession(user_id, "test@example.test", "access", "refresh", 2**31)

        def close(self):
            pass

    # The configured profile differs from the stored one. Evaluation must read
    # the active profile without synchronizing these preferences back to TOML.
    configured = settings.model_copy(deep=True)
    configured.embedding.local_model = "configured-but-inactive"
    monkeypatch.setattr(cli, "load_settings", lambda **_: configured)
    monkeypatch.setattr(cli, "AuthService", Auth)
    denied = CliRunner().invoke(app, args)
    assert denied.exit_code == 2 and "登录要求" in denied.output
    assert not output.exists()

    original_config = config.read_bytes()
    original_database = runtime.database.path.read_bytes()
    Auth.offline = False
    accepted = CliRunner().invoke(app, args)
    assert accepted.exit_code == 0, accepted.output
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["scope"] == "existing library labelled queries"
    assert report["queries"][0]["diagnosis"] == {item.uri: "in_prompt"}
    assert report["index"][item.uri] == {"sqlite_chunks": 1, "keyword_chunks": 1, "vector_chunks": 1}
    assert config.read_bytes() == original_config
    assert runtime.database.path.read_bytes() == original_database
