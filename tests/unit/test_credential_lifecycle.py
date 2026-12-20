"""Provider and configuration changes must not leave stale credentials behind."""

from concurrent.futures import ThreadPoolExecutor
import logging
from threading import Barrier
from time import sleep
from types import SimpleNamespace
from unittest.mock import Mock

from pydantic import SecretStr
import pytest

from ragdb import logging as app_logging
from ragdb.application.embedding_rebuild import EmbeddingRebuildCancelled
from ragdb.application.model_settings import ModelSettingsService, chat_credential_name
from ragdb.config import AppSettings, ChatSettings, EmbeddingSettings, StorageSettings
from ragdb.infrastructure.database.repository import embedding_profile_fingerprint
from ragdb.runtime import ApplicationRuntime


@pytest.fixture
def vault(monkeypatch):
    values = {}
    store = SimpleNamespace(
        set=values.__setitem__, get=values.get, delete=lambda key: values.pop(key, None),
    )
    monkeypatch.setattr("ragdb.runtime.SystemCredentialStore", lambda: store)
    monkeypatch.setattr("ragdb.application.model_settings.SystemCredentialStore", lambda: store)
    return store


@pytest.fixture
def runtime(tmp_path, vault):
    settings = AppSettings(storage=StorageSettings(data_dir=tmp_path))
    app = ApplicationRuntime.from_config(tmp_path / "test.toml", settings=settings)
    yield app
    app.close()


def test_cleared_embedding_cannot_reuse_old_provider(tmp_path, vault):
    cfg = tmp_path / "test.toml"
    settings = AppSettings(
        storage=StorageSettings(data_dir=tmp_path),
        embedding=EmbeddingSettings(provider="cloud", cloud_api_key=SecretStr("old")),
    )
    app = ApplicationRuntime.from_config(cfg, settings=settings)
    original = app.search_service().embedding_provider
    assert original.api_key == "old"
    app.settings.embedding = app.settings.embedding.model_copy(update={"cloud_api_key": None})
    cleared = app.search_service().embedding_provider
    assert cleared is not original
    assert cleared.api_key is None
    assert original.api_key is None
    with pytest.raises(RuntimeError, match="API Key"):
        original.embed_texts(["synthetic"])
    app.close()


def test_concurrent_service_creation_reuses_one_provider(monkeypatch, runtime):
    barrier = Barrier(5)
    provider = Mock()

    def factory(_):
        sleep(.05)
        return provider

    build = Mock(side_effect=factory)
    monkeypatch.setattr("ragdb.runtime.create_embedding_provider", build)

    def load(_):
        barrier.wait(timeout=10)
        return runtime._embedding_provider(runtime.settings.embedding)

    with ThreadPoolExecutor(5) as pool:
        assert list(pool.map(load, range(5))) == [provider] * 5
    assert build.call_count == 1
    runtime.close()
    provider.close.assert_called_once()


@pytest.mark.parametrize("section", ["chat", "embedding"])
def test_environment_secret_cannot_follow_a_changed_service(tmp_path, monkeypatch, vault, section):
    monkeypatch.setenv(f"RAGDB_{section.upper()}__CLOUD_API_KEY", "managed")
    service = ModelSettingsService(tmp_path / "config.toml", tmp_path / ".env", vault)
    model = ChatSettings if section == "chat" else EmbeddingSettings
    with pytest.raises(ValueError, match="地址"):
        service.prepare(section, model(provider="cloud", cloud_base_url="https://other.example/v1"))
    assert service.prepare(section, model(provider="cloud")).cloud_api_key.get_secret_value() == "managed"


def test_failed_save_does_not_replace_legacy_or_current_key(tmp_path, vault, monkeypatch):
    service = ModelSettingsService(tmp_path / "config.toml", tmp_path / ".env", vault)
    target = ChatSettings(provider="cloud")
    vault.set(chat_credential_name(target), "original")
    vault.set("chat.cloud_api_key", "legacy")
    monkeypatch.setattr(service, "_save_section", Mock(side_effect=PermissionError))
    with pytest.raises(PermissionError):
        service.save_chat(target, "replacement")
    assert vault.get(chat_credential_name(target)) == "original"
    assert vault.get("chat.cloud_api_key") == "legacy"


def test_cancelled_rebuild_does_not_replace_key(runtime, vault):
    cloud = EmbeddingSettings(provider="cloud", cloud_api_key=SecretStr("replacement"))
    key = f"embedding.{embedding_profile_fingerprint(cloud)}.cloud_api_key"
    vault.set(key, "original")
    with pytest.raises(EmbeddingRebuildCancelled):
        runtime.rebuild_embeddings(cloud, should_cancel=lambda: True)
    assert vault.get(key) == "original"


def test_managed_credential_not_copied_to_vault(tmp_path, monkeypatch, vault):
    monkeypatch.setenv("RAGDB_EMBEDDING__CLOUD_API_KEY", "managed")
    cloud = EmbeddingSettings(provider="cloud", cloud_api_key=SecretStr("managed"))
    service = ModelSettingsService(tmp_path / "config.toml", tmp_path / ".env", vault)
    service.store_embedding_credential(cloud)
    assert vault.get(f"embedding.{embedding_profile_fingerprint(cloud)}.cloud_api_key") is None


def test_activation_failure_restores_the_previous_credential(runtime, monkeypatch, vault):
    cloud = EmbeddingSettings(provider="cloud", cloud_api_key=SecretStr("replacement"))
    key = f"embedding.{embedding_profile_fingerprint(cloud)}.cloud_api_key"
    vault.set(key, "original")
    provider = Mock()
    provider.embed_texts.return_value = [[.1, .2]]
    monkeypatch.setattr("ragdb.application.embedding_rebuild.create_embedding_provider", lambda _: provider)

    def storage_failure(*args):
        assert vault.get(key) == "replacement"
        raise OSError("cannot commit")

    monkeypatch.setattr("ragdb.application.embedding_rebuild.SQLiteEmbeddingProfileRepository.activate", storage_failure)
    with pytest.raises(OSError, match="cannot commit"):
        runtime.rebuild_embeddings(cloud)
    assert runtime.active_embedding_settings().provider == "local"
    assert vault.get(key) == "original"
    provider.close.assert_called_once()


@pytest.mark.parametrize("action", ["test_chat", "test_embedding"])
def test_failed_model_probe_releases_owned_adapter(action, monkeypatch, tmp_path, vault):
    service = ModelSettingsService(tmp_path / "config.toml", tmp_path / ".env", vault)
    client = Mock()
    client.complete.side_effect = client.embed_texts.side_effect = RuntimeError("offline")
    monkeypatch.setattr("ragdb.application.model_settings.create_embedding_provider", lambda _: client)
    monkeypatch.setattr("ragdb.application.model_settings.create_chat_model", lambda _: client)
    with pytest.raises(RuntimeError, match="offline"):
        getattr(service, action)(ChatSettings() if action == "test_chat" else EmbeddingSettings())
    client.close.assert_called_once()


def test_failed_rebuild_releases_temporary_provider(runtime, monkeypatch):
    provider = Mock()
    provider.embed_texts.side_effect = RuntimeError("offline")
    monkeypatch.setattr("ragdb.application.embedding_rebuild.create_embedding_provider", lambda _: provider)
    with pytest.raises(RuntimeError, match="offline"):
        runtime.rebuild_embeddings(EmbeddingSettings(local_model="new"))
    provider.close.assert_called_once()


def test_exception_trace_is_redacted_and_account_log_can_be_released(tmp_path):
    log_file = tmp_path / "account.log"
    app_logging.configure_logging(log_file=log_file, sensitive_values=["synthetic-key"])
    try:
        raise ValueError("synthetic-key")
    except ValueError:
        logging.getLogger("ragdb.test").exception("synthetic failure")
    text = log_file.read_text(encoding="utf-8")
    assert "synthetic-key" not in text
    assert "ValueError" in text
    app_logging.close_file_handlers()
    log_file.rename(tmp_path / "closed.log")
