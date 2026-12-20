import os
import time
from threading import Event
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QThread
from PySide6.QtWidgets import QApplication, QLineEdit

from ragdb.application.model_settings import ModelSettingsService
from ragdb.application.embedding_rebuild import EmbeddingRebuildCancelled, EmbeddingRebuildProgress
from ragdb.config import AppSettings, StorageSettings, load_settings
from ragdb.desktop.model_settings_page import ModelSettingsPage
from ragdb.desktop.window import MainWindow, PAGES
from ragdb.infrastructure.database import SQLiteDatabase
from ragdb.runtime import ApplicationRuntime


APPLICATION = QApplication.instance() or QApplication([])


class Credentials:
    def __init__(self):
        self.values = {}

    def get(self, name):
        return self.values.get(name)

    def set(self, name, value):
        self.values[name] = value

    def delete(self, name):
        self.values.pop(name, None)


@pytest.fixture
def page(tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    config.write_text(f"[storage]\ndata_dir = '{tmp_path.as_posix()}'\n", encoding="utf-8")
    database = SQLiteDatabase(tmp_path / "ragdb.sqlite3")
    database.initialize()
    credentials = Credentials()
    monkeypatch.setattr("ragdb.runtime.SystemCredentialStore", lambda: credentials)
    monkeypatch.setattr("ragdb.application.model_settings.SystemCredentialStore", lambda: credentials)
    runtime = ApplicationRuntime(AppSettings(storage=StorageSettings(data_dir=tmp_path)), database, config)
    service = ModelSettingsService(config, tmp_path / ".env", credentials)
    widget = ModelSettingsPage(runtime, service)
    widget.show()
    yield widget
    widget._cancel.set()
    if widget.busy:
        finish(widget)
    widget.close()
    APPLICATION.processEvents()


def finish(page):
    deadline = time.monotonic() + 10
    while page.busy and time.monotonic() < deadline:
        APPLICATION.processEvents()
        time.sleep(0.005)
    APPLICATION.processEvents()
    assert not page.busy, "model settings task did not finish"


def test_navigation_opens_real_settings_page(page):
    window = MainWindow(page.runtime)
    window.navigation.select_page(PAGES.index("模型设置"))
    assert window.pages.currentWidget() is window.model_settings_page
    window.close()


def test_form_provider_visibility_password_and_rebuild_difference(page):
    assert page.chat.local_panel.isVisible()
    page.chat.provider.setCurrentIndex(1)
    assert page.chat.cloud_panel.isVisible()
    assert page.chat.local_panel.isHidden()
    assert page.chat.key.echoMode() == QLineEdit.EchoMode.Password
    assert page.chat.key.text() == ""
    assert not page.embedding.apply.isEnabled()
    page.embedding.local_model.setCurrentText("replacement")
    assert page.embedding.apply.isEnabled()
    assert "需要重建 0 个集合" in page.embedding.note.text()
    assert page.runtime.settings.embedding.local_model != "replacement"


def test_query_validation_progress_explains_publication_gate(page):
    from uuid import uuid4

    page.show_progress(EmbeddingRebuildProgress(8, 8, uuid4(), phase="verifying"))
    assert "可查询性" in page.feedback.text()
    assert "通过后才切换" in page.feedback.text()


@pytest.mark.parametrize("outcome", ["query_failure", "cancel"])
def test_real_query_validation_failure_or_cancel_can_retry(page, monkeypatch, outcome):
    from ragdb.application.embedding_rebuild import EmbeddingRebuildService
    from ragdb.domain.enums import SourceStatus, SourceType
    from ragdb.domain.errors import StorageError
    from ragdb.domain.models import Chunk, Collection, Source
    from ragdb.infrastructure.database import SQLiteSourceRepository, SQLiteChunkRepository, SQLiteKeywordIndex
    from ragdb.infrastructure.vectorstore import ChromaVectorStore

    database = page.runtime.database
    collection = page.runtime.collections.create(Collection(name="synthetic"))
    source = SQLiteSourceRepository(database).create(Source(
        collection_id=collection.id, source_type=SourceType.MANUAL_TEXT,
        title="synthetic", uri="manual://synthetic", content_hash="a" * 64,
        status=SourceStatus.READY, current_generation=1,
        embedding_provider="local", embedding_model=page.active_embedding.local_model,
    ))
    chunk = Chunk(id="synthetic", collection_id=collection.id, source_id=source.id,
                  source_content_hash="a" * 64, generation=1, ordinal=0,
                  text="synthetic", normalized_text="synthetic")
    SQLiteChunkRepository(database).add_many([chunk])
    SQLiteKeywordIndex(database).index([chunk])
    directory = page.runtime.settings.storage.data_dir / "chroma"
    with ChromaVectorStore(directory) as old:
        old.upsert([chunk], [[0.1, 0.2]])
    provider = SimpleNamespace(embed_texts=lambda texts: [[0.1, 0.2, 0.3] for _ in texts])
    monkeypatch.setattr("ragdb.application.embedding_rebuild.create_embedding_provider", lambda _: provider)
    monkeypatch.setattr(page, "confirm", lambda *args: True)
    page.embedding.local_model.setCurrentText("replacement")
    original_verify = EmbeddingRebuildService._verify_query

    def verify(service, *args):
        if outcome == "query_failure":
            raise StorageError("synthetic validation failure")
        original_verify(service, *args)
        page._cancel.set()

    with monkeypatch.context() as patcher:
        patcher.setattr(EmbeddingRebuildService, "_verify_query", verify)
        page.rebuild()
        finish(page)
    assert page.active_embedding.local_model != "replacement"
    assert ("查询校验未完成" if outcome == "query_failure" else "已取消") in page.feedback.text()
    assert page.embedding.apply.isEnabled() and page.refresh.isEnabled()
    with ChromaVectorStore(directory) as old:
        assert old.search(collection.id, [0.1, 0.2], 1)
    page.rebuild()
    finish(page)
    assert page.active_embedding.local_model == "replacement"
    assert "已切换" in page.feedback.text()
    assert not page.embedding.apply.isEnabled()


def test_chat_save_is_immediate_and_restores_after_restart(page):
    page.chat.local_model.setCurrentText("local-chat-new")
    page.save_chat()
    finish(page)
    assert page.runtime.settings.chat.local_model == "local-chat-new"
    assert ApplicationRuntime.from_config(page.service.config_path).settings.chat.local_model == "local-chat-new"
    assert "已保存" in page.feedback.text()


def test_cloud_key_stays_in_vault_and_is_not_repopulated(page):
    page.chat.provider.setCurrentIndex(1)
    page.chat.fields["cloud_model"].setText("cloud-chat")
    page.chat.key.setText("private-test-key")
    page.save_chat()
    finish(page)
    assert page.runtime.settings.chat.cloud_api_key.get_secret_value() == "private-test-key"
    assert "private-test-key" not in page.service.config_path.read_text(encoding="utf-8")
    assert page.chat.key.text() == ""
    restarted = ApplicationRuntime.from_config(page.service.config_path)
    assert restarted.settings.chat.cloud_api_key.get_secret_value() == "private-test-key"
    page.reload()
    finish(page)
    assert page.chat.key.text() == ""


def test_test_then_save_retains_new_key_and_uses_cloud_after_restart(page, monkeypatch):
    from ragdb.infrastructure.chat.factory import create_chat_model
    from ragdb.infrastructure.chat.openai_compatible import OpenAICompatibleChatModel

    page.chat.provider.setCurrentIndex(page.chat.provider.findData("cloud"))
    page.chat.fields["cloud_base_url"].setText("https://api.deepseek.com")
    page.chat.fields["cloud_model"].setText("test-chat")
    page.chat.key.setText("new-unsaved-test-key")
    monkeypatch.setattr(page, "confirm", lambda *args: True)
    tested = []
    monkeypatch.setattr(page.service, "test_chat", lambda settings: tested.append(settings))
    page.test_connection(page.chat)
    finish(page)
    assert tested[0].cloud_api_key.get_secret_value() == "new-unsaved-test-key"
    assert page.runtime.settings.chat.provider == "local"
    assert not page.service.credentials.values
    assert page.chat.key.text() == "new-unsaved-test-key"
    page.save_chat()
    finish(page)
    assert "已保存" in page.feedback.text()
    assert page.chat.key.text() == ""
    restarted = ApplicationRuntime.from_config(page.service.config_path)
    model = create_chat_model(restarted.settings.chat)
    assert isinstance(model, OpenAICompatibleChatModel)
    assert model.base_url == "https://api.deepseek.com"
    assert model.api_key == "new-unsaved-test-key"
    assert "new-unsaved-test-key" not in page.service.config_path.read_text(encoding="utf-8")
    import httpx
    from ragdb.domain.models import ChatPromptMessage
    def respond(request):
        assert str(request.url) == "https://api.deepseek.com/chat/completions"
        assert request.headers["authorization"] == "Bearer new-unsaved-test-key"
        return httpx.Response(200, json={"choices": [{"message": {"content": "cloud answer"}}]})
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        model._client = client
        assert model.complete([ChatPromptMessage(role="user", content="test")]).content == "cloud answer"


def test_embedding_test_retains_draft_and_unrelated_chat_key(page, monkeypatch):
    page.embedding.provider.setCurrentIndex(page.embedding.provider.findData("cloud"))
    page.embedding.key.setText("embedding-test-key")
    page.chat.key.setText("chat-draft-key")
    monkeypatch.setattr(page, "confirm", lambda *args: True)
    monkeypatch.setattr(page.service, "test_embedding", lambda _: None)
    page.test_connection(page.embedding)
    finish(page)
    assert page.embedding.key.text() == "embedding-test-key"
    assert page.chat.key.text() == "chat-draft-key"


def test_failed_save_preserves_draft_key_for_retry(page, monkeypatch):
    page.chat.provider.setCurrentIndex(page.chat.provider.findData("cloud"))
    page.chat.key.setText("retry-test-key")
    original = page.service.save_chat
    monkeypatch.setattr(page.service, "save_chat", lambda *args: (_ for _ in ()).throw(RuntimeError("vault unavailable")))
    page.save_chat()
    finish(page)
    assert "保存失败" in page.feedback.text()
    assert page.chat.key.text() == "retry-test-key"
    monkeypatch.setattr(page.service, "save_chat", original)
    page.save_chat()
    finish(page)
    assert "已保存" in page.feedback.text()
    assert page.chat.key.text() == ""


def test_environment_fields_and_dotenv_sources_are_locked(page, monkeypatch):
    page.service.env_file.write_text("RAGDB_CHAT__LOCAL_MODEL=dotenv-chat\n", encoding="utf-8")
    monkeypatch.setenv("RAGDB_CHAT__LOCAL_MODEL", "env-chat")
    monkeypatch.setenv("RAGDB_CHAT", '{"local_timeout_seconds": 17}')
    page.reload()
    finish(page)
    assert page.chat.local_model.currentText() == "env-chat"
    assert not page.chat.local_model.isEnabled()
    assert not page.chat.fields["local_timeout_seconds"].isEnabled()
    assert "环境变量" in page.chat.override_note.text()
    monkeypatch.delenv("RAGDB_CHAT__LOCAL_MODEL")
    page.reload()
    finish(page)
    assert page.chat.local_model.currentText() == "dotenv-chat"
    assert ".env" in page.chat.override_note.text()


def test_connection_runs_in_worker_and_suppresses_secret_errors(page, monkeypatch):
    called = []
    def fail(settings):
        called.append(QThread.currentThread() != APPLICATION.thread())
        raise RuntimeError("provider response private-test-key")
    page.chat.provider.setCurrentIndex(1)
    page.chat.key.setText("private-test-key")
    monkeypatch.setattr(page, "confirm", lambda *args: True)
    monkeypatch.setattr(page.service, "test_chat", fail)
    before = page.service.config_path.read_bytes()
    page.test_connection(page.chat)
    finish(page)
    assert called == [True]
    assert "失败" in page.feedback.text()
    assert "private-test-key" not in page.feedback.text()
    assert page.service.config_path.read_bytes() == before


def test_declining_cloud_confirmation_does_not_send_request(page, monkeypatch):
    page.chat.provider.setCurrentIndex(1)
    page.chat.key.setText("private-test-key")
    monkeypatch.setattr(page, "confirm", lambda *args: False)
    monkeypatch.setattr(page.service, "test_chat", lambda _: pytest.fail("unexpected request"))
    page.test_connection(page.chat)
    assert not page.busy


def test_ollama_list_retains_manual_selection(page, monkeypatch):
    page.chat.local_model.setCurrentText("manual-model")
    monkeypatch.setattr(page.service, "ollama_models", lambda *args: ["installed-a", "installed-b"])
    page.ollama_models()
    finish(page)
    assert page.chat.local_model.currentText() == "manual-model"
    assert page.chat.local_model.findText("installed-a") >= 0


@pytest.mark.parametrize("section", ["chat", "embedding"])
def test_discovery_can_fill_a_blank_model_but_rejects_bad_addresses(page, monkeypatch, section):
    form = getattr(page, section)
    if section == "embedding":
        form.provider.setCurrentIndex(form.provider.findData("ollama"))
    prefix = "ollama" if section == "embedding" else "local"
    box = form.fields[prefix + "_model"]
    box.setCurrentText("")
    calls = []

    def discover(url, timeout):
        calls.append(url)
        return ["available"]

    monkeypatch.setattr(page.service, "ollama_models", discover)
    form.refresh_models.click()
    finish(page)
    assert calls == ["http://127.0.0.1:11434"]
    assert box.findText("available") >= 0
    assert box.currentText() == ""  # Discovery must not choose a model for the user.
    form.fields[prefix + "_base_url"].setText("http://name:secret@example.test/")
    form.refresh_models.click()
    finish(page)
    assert len(calls) == 1
    assert "地址" in page.feedback.text() and "secret" not in page.feedback.text()


def test_save_local_model_does_not_store_inactive_cloud_draft(page):
    original = page.chat.fields["cloud_base_url"].text()
    page.chat.provider.setCurrentIndex(page.chat.provider.findData("cloud"))
    page.chat.fields["cloud_base_url"].setText("https://temporary.invalid/v1")
    page.chat.key.setText("unsaved-hidden-key")
    page.chat.provider.setCurrentIndex(page.chat.provider.findData("local"))
    page.chat.local_model.setCurrentText("local-model")
    page.chat.apply.click()
    finish(page)
    assert page.runtime.settings.chat.local_model == "local-model"
    assert not page.service.credentials.values
    assert page.service.load().chat.cloud_base_url == original
    assert "unsaved-hidden-key" not in page.service.config_path.read_text(encoding="utf-8")


def test_typing_in_settings_does_not_query_collections_or_expose_raw_field_names(page, monkeypatch):
    from ragdb.infrastructure.database import SQLiteCollectionRepository

    calls = []
    monkeypatch.setattr(SQLiteCollectionRepository, "list_all", lambda *_: calls.append("list") or [])
    monkeypatch.setattr(SQLiteCollectionRepository, "count", lambda *_: calls.append("count") or 0)
    for model in ("new", "new-model", "new-model-v2"):
        page.embedding.local_model.setCurrentText(model)
    assert not calls
    for form in (page.chat, page.embedding):
        assert "必填" in form.fields["cloud_base_url"].accessibleName()
        assert "可选" in form.fields["cloud_timeout_seconds"].accessibleName()
        assert "密钥" in form.key.accessibleName()
        assert all("_" not in field.accessibleName() for field in form.fields.values())


def test_settings_job_reported_even_on_another_page(page, monkeypatch):
    window = MainWindow(page.runtime)
    started, release = Event(), Event()
    form_page = window.model_settings_page

    def probe(_candidate):
        started.set()
        assert release.wait(5)

    monkeypatch.setattr(form_page.service, "test_chat", probe)
    try:
        window.navigation.select_page(6)
        form_page.chat.test.click()
        assert started.wait(3)
        window.navigation.select_page(0)
        assert window.top_bar.task_status.text() == "正在测试连接"
    finally:
        release.set()
        finish(form_page)
        window.close()
    assert window.top_bar.task_status.text() == "后台空闲"


def test_ollama_embedding_form_refresh_and_candidate(page, monkeypatch):
    form = page.embedding
    form.provider.setCurrentIndex(form.provider.findData("ollama"))
    assert form.ollama_panel.isVisible()
    assert form.local_panel.isHidden() and form.cloud_panel.isHidden()
    assert form.refresh_models.isVisible()
    form.ollama_model.setCurrentText("embeddinggemma:latest")
    assert form.draft().provider == "ollama"
    assert form.draft().ollama_model == "embeddinggemma:latest"
    monkeypatch.setattr(page.service, "ollama_models", lambda *args: ["embeddinggemma:latest"])
    page.ollama_models(form)
    finish(page)
    assert form.ollama_model.currentText() == "embeddinggemma:latest"


def test_busy_task_blocks_duplicates_and_cancellation_preserves_active_model(page, monkeypatch):
    started, release = Event(), Event()
    def rebuild(settings, on_progress, should_cancel):
        started.set()
        on_progress(EmbeddingRebuildProgress(1, 2))
        assert release.wait(5)
        if should_cancel():
            raise EmbeddingRebuildCancelled()
        raise AssertionError("expected cancellation")
    monkeypatch.setattr(page.runtime, "rebuild_embeddings", rebuild)
    monkeypatch.setattr(page, "confirm", lambda *args: True)
    page.embedding.local_model.setCurrentText("replacement")
    page.rebuild()
    try:
        assert started.wait(5)
        deadline = time.monotonic() + 5
        while page.progress.value() != 1 and time.monotonic() < deadline:
            APPLICATION.processEvents()
            time.sleep(0.005)
        assert not page.chat.isEnabled() and not page.refresh.isEnabled()
        assert page.progress.value() == 1
        assert not page._run("duplicate", lambda: None, lambda _: None, "error")
        page.cancel_rebuild()
    finally:
        release.set()
    finish(page)
    assert "已取消" in page.feedback.text()
    assert page.runtime.settings.embedding.local_model != "replacement"
    assert page.embedding.apply.isEnabled()


def test_real_empty_rebuild_updates_active_model_and_persisted_config(page, monkeypatch):
    monkeypatch.setattr(page, "confirm", lambda *args: True)
    provider = SimpleNamespace(embed_texts=lambda texts: [[0.1, 0.2] for _ in texts])
    monkeypatch.setattr("ragdb.application.embedding_rebuild.create_embedding_provider", lambda _: provider)
    page.embedding.local_model.setCurrentText("replacement")
    page.rebuild()
    finish(page)
    assert page.active_embedding.local_model == "replacement"
    assert "已切换" in page.feedback.text()
    assert load_settings(page.service.config_path).embedding.local_model == "replacement"
    assert not page.embedding.apply.isEnabled()


def test_embedding_test_apply_restart_and_key_rotation(page, monkeypatch):
    import json
    from io import BytesIO
    from urllib.error import HTTPError
    from ragdb.infrastructure.embeddings.factory import create_embedding_provider
    from ragdb.infrastructure.database.repository import embedding_profile_fingerprint

    calls = []
    def respond(request, timeout):
        body = json.loads(request.data)
        calls.append((request.full_url, request.get_header("Authorization"), body["model"]))
        if request.get_header("Authorization") == "Bearer invalid-key":
            raise HTTPError(request.full_url, 401, "private-response", {}, BytesIO())
        return BytesIO(json.dumps({"data": [{"index": i, "embedding": [0.1, 0.2]} for i, _ in enumerate(body["input"])]}).encode())
    monkeypatch.setattr("ragdb.infrastructure.embeddings.openai_compatible.urlopen", respond)
    monkeypatch.setattr(page, "confirm", lambda *args: True)
    form = page.embedding
    form.provider.setCurrentIndex(form.provider.findData("cloud"))
    form.fields["cloud_base_url"].setText("https://embedding.example/v1")
    form.fields["cloud_model"].setText("test-vector")
    form.key.setText("first-key")
    page.test_connection(form)
    finish(page)
    assert "成功" in page.feedback.text()
    assert form.key.text() == "first-key"
    assert not page.service.credentials.values
    form.apply.click()
    finish(page)
    assert page.active_embedding.provider == "cloud"
    assert form.key.text() == ""
    restarted = ApplicationRuntime.from_config(page.service.config_path)
    active, _, _ = restarted._embedding_context()
    assert create_embedding_provider(active).embed_texts(["query"]) == [[0.1, 0.2]]
    assert calls[-1] == ("https://embedding.example/v1/embeddings", "Bearer first-key", "test-vector")
    fingerprint = embedding_profile_fingerprint(active)
    before_config = page.service.config_path.read_bytes()
    before_namespace = page.runtime.embedding_namespace
    for key in ("invalid-key", "rotated-key"):
        form.key.setText(key)
        assert form.apply.isEnabled()
        assert form.apply.text() == "保存密钥"
        form.apply.click()
        finish(page)
        if key == "invalid-key":
            assert "失败" in page.feedback.text()
            assert page.service.credentials.get(f"embedding.{fingerprint}.cloud_api_key") == "first-key"
            assert form.key.text() == key
    assert page.service.credentials.get(f"embedding.{fingerprint}.cloud_api_key") == "rotated-key"
    assert page.runtime.embedding_namespace == before_namespace
    assert page.service.config_path.read_bytes() == before_config
    assert page.runtime.search_service().embedding_provider.api_key == "rotated-key"
    restarted = ApplicationRuntime.from_config(page.service.config_path)
    active, _, _ = restarted._embedding_context()
    create_embedding_provider(active).embed_texts(["query after restart"])
    assert calls[-1][1] == "Bearer rotated-key"
    assert form.key.text() == ""


def test_failed_rebuild_can_retry_without_applying_candidate(page, monkeypatch):
    monkeypatch.setattr(page, "confirm", lambda *args: True)
    def fail(*args, **kwargs):
        raise RuntimeError("disk failure")
    monkeypatch.setattr(page.runtime, "rebuild_embeddings", fail)
    page.embedding.local_model.setCurrentText("replacement")
    page.rebuild()
    finish(page)
    assert "未完成" in page.feedback.text()
    assert page.active_embedding.local_model != "replacement"
    assert page.embedding.apply.isEnabled()
    assert page.embedding.local_model.currentText() == "replacement"
    assert page.progress.isHidden()


def test_clear_key_respects_vault_and_external_management(page, monkeypatch):
    page.chat.provider.setCurrentIndex(1)
    page.chat.key.setText("private-test-key")
    page.save_chat()
    finish(page)
    monkeypatch.setattr(page, "confirm", lambda *args: True)
    page.clear_credential(page.chat)
    finish(page)
    assert not page.service.credentials.values
    assert page.runtime.settings.chat.cloud_api_key is None
    monkeypatch.setenv("RAGDB_CHAT__CLOUD_API_KEY", "external-key")
    page.reload()
    finish(page)
    assert not page.chat.clear_key.isEnabled()
    assert not page.chat.key.isEnabled()
    assert page.chat.key.text() == ""


def test_external_target_change_after_confirmation_does_not_send(page, monkeypatch):
    monkeypatch.setenv("RAGDB_CHAT__PROVIDER", "cloud")
    monkeypatch.setenv("RAGDB_CHAT__CLOUD_API_KEY", "external-key")
    monkeypatch.setattr(page.service, "test_chat", lambda _: pytest.fail("unconfirmed cloud request"))
    page.test_connection(page.chat)
    finish(page)
    assert "失败" in page.feedback.text()


def test_close_during_rebuild_waits_and_requests_cancel(page):
    window = MainWindow(page.runtime)
    window.show()
    widget = window.model_settings_page
    started, release = Event(), Event()
    def work():
        started.set()
        assert release.wait(5)
    widget._run("rebuild", work, lambda _: None, "failed")
    try:
        assert started.wait(5)
        assert not window.close()
        assert window.isVisible()
        assert widget._cancel.is_set()
    finally:
        release.set()
        finish(widget)
        window.close()
