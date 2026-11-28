from ragdb.config import AppSettings, EmbeddingSettings, RerankSettings, StorageSettings
from ragdb.infrastructure.database import SQLiteDatabase
from ragdb.runtime import ApplicationRuntime


class FakeProvider:
    provider_name = "local"
    model_name = "fake"

    def __init__(self):
        self.closed = 0

    def close(self):
        self.closed += 1


class FakeReranker:
    def __init__(self, model_name, batch_size):
        self.model_name = model_name
        self.batch_size = batch_size
        self.closed = 0

    def close(self):
        self.closed += 1


def make_runtime(tmp_path, *, rerank=None):
    database = SQLiteDatabase(tmp_path / "ragdb.sqlite3")
    database.initialize()
    settings = AppSettings(
        storage=StorageSettings(data_dir=tmp_path),
        rerank=rerank or RerankSettings(),
    )
    return ApplicationRuntime(settings, database)


def test_runtime_reuses_embedding_provider_across_services_and_closes_it(tmp_path, monkeypatch):
    providers = []

    def factory(_settings):
        provider = FakeProvider()
        providers.append(provider)
        return provider

    monkeypatch.setattr("ragdb.runtime.create_embedding_provider", factory)
    runtime = make_runtime(tmp_path)

    runtime.search_service()
    runtime.search_service()
    runtime.ingestion_service()

    assert len(providers) == 1
    runtime.close()
    assert providers[0].closed == 1


def test_runtime_reuses_reranker_and_closes_it(tmp_path, monkeypatch):
    provider = FakeProvider()
    rerankers = []
    monkeypatch.setattr("ragdb.runtime.create_embedding_provider", lambda _settings: provider)

    def reranker_factory(model_name, batch_size):
        item = FakeReranker(model_name, batch_size)
        rerankers.append(item)
        return item

    monkeypatch.setattr("ragdb.runtime.CrossEncoderReranker", reranker_factory)
    runtime = make_runtime(
        tmp_path,
        rerank=RerankSettings(enabled=True, model="cross-encoder/test"),
    )

    first = runtime.search_service()
    second = runtime.search_service()

    assert first.reranker is second.reranker
    assert len(rerankers) == 1
    runtime.close()
    assert rerankers[0].closed == 1


def test_embedding_cache_key_changes_with_model_profile(tmp_path, monkeypatch):
    providers = []
    monkeypatch.setattr(
        "ragdb.runtime.create_embedding_provider",
        lambda _settings: providers.append(FakeProvider()) or providers[-1],
    )
    runtime = make_runtime(tmp_path)
    first = EmbeddingSettings(provider="local", local_model="model-a")
    second = first.model_copy(update={"local_model": "model-b"})

    assert runtime._embedding_provider(first) is runtime._embedding_provider(first)
    assert runtime._embedding_provider(first) is not runtime._embedding_provider(second)
    assert len(providers) == 2
