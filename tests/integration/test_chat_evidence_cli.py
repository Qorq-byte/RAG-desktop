from pathlib import Path

from typer.testing import CliRunner

from ragdb.application.chat import NO_EVIDENCE_ANSWER
from ragdb.application.evaluation import OfflineEmbedding
from ragdb.cli import app
from ragdb.domain.models import ChatCompletion
from ragdb.infrastructure.database import SQLiteCollectionRepository, SQLiteConversationRepository, SQLiteDatabase


def test_cli_guard_saves_refusal_without_requesting_chat_completion(tmp_path: Path, monkeypatch):
    chat_calls = []

    class Model:
        provider_name = "test"
        model_name = "synthetic-chat"

        def complete(self, messages):
            chat_calls.append(messages)
            return ChatCompletion(content="参考资料 [1]。")

    monkeypatch.setattr("ragdb.runtime.create_embedding_provider", lambda _: OfflineEmbedding())
    monkeypatch.setattr("ragdb.runtime.create_chat_model", lambda _: Model())
    monkeypatch.setenv("RAGDB_CHAT__EVIDENCE_POLICY", "guarded")
    config = tmp_path / "config.toml"
    data_dir = tmp_path / "library"
    config.write_text(f'[storage]\ndata_dir = "{data_dir.as_posix()}"\n', encoding="utf-8")
    runner = CliRunner()

    def run(*args):
        result = runner.invoke(app, ["--config", str(config), *args])
        assert result.exit_code == 0, result.output
        return result.output

    run("collection", "create", "资料库")
    run("ingest", "text", "读取失败时可重新启动本地服务。", "--collection", "资料库")
    question = "出现 ERR_UNKNOWN_551 时怎么处理？"
    assert NO_EVIDENCE_ANSWER in run("chat", "ask", question, "--collection", "资料库")
    assert chat_calls == []

    database = SQLiteDatabase(data_dir / "ragdb.sqlite3")
    collection = SQLiteCollectionRepository(database).get_by_name("资料库")
    repository = SQLiteConversationRepository(database)
    conversation, = repository.list_for_collection(collection.id)
    assistant = repository.list_messages(conversation.id)[-1]
    assert assistant.content == NO_EVIDENCE_ANSWER
    assert repository.list_citations(assistant.id) == []

    monkeypatch.setenv("RAGDB_CHAT__EVIDENCE_POLICY", "unfiltered")
    assert "参考资料 [1]" in run("chat", "ask", question, "--collection", "资料库")
    assert len(chat_calls) == 1
