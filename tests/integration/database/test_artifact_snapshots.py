"""Verify actual persisted evidence across replacement, deletion and reopening."""

from types import SimpleNamespace

from ragdb.application.generation import GenerationService
from ragdb.config import AppSettings
from ragdb.domain.enums import ArtifactType
from ragdb.domain.models import ArtifactCitation, ChatCompletion, Collection, LearningArtifact, SearchHit
from ragdb.infrastructure.database import SQLiteArtifactRepository, SQLiteChunkRepository, SQLiteDatabase
from ragdb.runtime import ApplicationRuntime


def test_new_snapshots_outlive_sources_legacy_citations_require_the_exact_chunk(tmp_path, monkeypatch):
    db = SQLiteDatabase(tmp_path / "artifacts.sqlite3")
    db.initialize()
    runtime = ApplicationRuntime(AppSettings(storage={"data_dir": tmp_path}), db)
    monkeypatch.setattr(runtime, "_embedding_context", lambda: (runtime.settings.embedding, None, None))
    monkeypatch.setattr("ragdb.runtime.create_embedding_provider", lambda _: None)
    collection = runtime.collections.create(Collection(name="讲义"))
    other = runtime.collections.create(Collection(name="其他"))
    path = tmp_path / "lecture.txt"
    path.write_text("原代内容留存，后文不应进入快照", encoding="utf-8")
    service = runtime.ingestion_service()
    source = service.ingest_file(collection, path).source
    chunk, = SQLiteChunkRepository(db).list_for_source(source.id)
    hit = SearchHit(rank=1, chunk_id=chunk.id, source_id=source.id, source_generation=1,
                    source_title=source.title, source_uri=source.uri, text=chunk.text,
                    position=chunk.position, routes=("keyword",))
    model = SimpleNamespace(provider_name="test", model_name="test",
                            complete=lambda *_: ChatCompletion(content="原代 [1]"))
    generator = GenerationService(SimpleNamespace(search=lambda *_: [hit]), model, runtime.artifacts,
                                  evidence_character_budget=6)
    artifact = generator.generate(collection.id, ArtifactType.NOTES, "第一版")

    def legacy(collection_id):
        previous = LearningArtifact(collection_id=collection_id, artifact_type=ArtifactType.SUMMARY,
                                    title="旧版", content="摘录 [1]", provider="test", model="test")
        link = ArtifactCitation(artifact_id=previous.id, display_index=1, source_id=source.id, chunk_id=chunk.id,
                                source_generation=1, source_title=source.title, source_uri=source.uri)
        return runtime.artifacts.create(previous, [link])

    old = legacy(collection.id)
    wrong_scope = legacy(other.id)
    assert runtime.artifacts.list_citations(artifact.id)[0].excerpt == "原代内容留存"
    assert runtime.artifacts.list_citations(old.id)[0].excerpt == chunk.text
    assert runtime.artifacts.list_citations(wrong_scope.id)[0].excerpt is None
    path.write_text("更新后完全不同的内容", encoding="utf-8")
    assert service.ingest_file(collection, path).source.current_generation == 2
    assert runtime.artifacts.list_citations(old.id)[0].excerpt is None
    runtime.source_service().delete(source.id)
    runtime.close()
    reopened = SQLiteArtifactRepository(SQLiteDatabase(db.path))
    saved, = reopened.list_citations(artifact.id)
    assert saved.excerpt == "原代内容留存"
    assert saved.position == chunk.position and saved.source_generation == 1
    assert reopened.list_citations(old.id)[0].excerpt is None
