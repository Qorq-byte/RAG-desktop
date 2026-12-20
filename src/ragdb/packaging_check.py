"""Offline frozen-package integration check, always using synthetic data."""

def run():
    import json
    from importlib.resources import files
    from pathlib import Path
    import tempfile
    from uuid import uuid4

    import PySide6.QtWidgets
    from PySide6.QtGui import QImage
    import docx
    import pptx
    import pymupdf
    import keyring
    import sentence_transformers
    from ragdb.auth import account_settings
    from ragdb.config import AppSettings, StorageSettings, load_settings
    from ragdb.desktop.theme import LIGHT, build_stylesheet
    from ragdb.application.backup import BackupService
    from ragdb.application.evaluation import benchmark
    from ragdb.infrastructure.database import SQLiteDatabase
    from ragdb.infrastructure.vectorstore.clients import open_client, close_client
    from ragdb.infrastructure.vectorstore.query import read_collection
    from chromadb.errors import InternalError

    assert all(callable(entry) for entry in (
        PySide6.QtWidgets.QApplication, docx.Document, pptx.Presentation, pymupdf.open,
        keyring.get_password, sentence_transformers.SentenceTransformer,
    ))
    dataset = json.loads(files("ragdb").joinpath("evaluation_data/benchmark.json").read_text(encoding="utf-8"))
    assert len(list(files("ragdb").joinpath("desktop/assets/welcome").iterdir())) >= 20
    assert "chevron-down.svg" in build_stylesheet(LIGHT)
    for direction in ("up", "down"):
        icon = files("ragdb").joinpath(f"desktop/assets/chevron-{direction}.svg")
        assert not QImage(str(icon)).isNull()
    for name in ("chinese_keyword", "complex_documents", "mixed_retrieval", "evidence_locations"):
        assert files("ragdb").joinpath(f"evaluation_data/{name}.json").is_file()
    with tempfile.TemporaryDirectory(prefix="ragdb-package-check-") as directory:
        root = Path(directory)
        settings = AppSettings(storage=StorageSettings(data_dir=root / "library"))
        report = benchmark(dataset, settings, root / "benchmark", offline=True)
        assert report["passed"]
        SQLiteDatabase(settings.storage.data_dir / "ragdb.sqlite3").initialize()
        client = open_client(settings.storage.data_dir / "chroma")
        try:
            collection = client.create_collection("package_check", embedding_function=None)
            collection.add(ids=["a"], embeddings=[[1., 0.]])
            class Stale:
                name = collection.name
                id = collection.id
                def get(self, **kwargs):
                    raise InternalError("Nothing found on disk")
            assert read_collection(Stale(), settings.storage.data_dir / "chroma", "get", {"include": ["embeddings"]})["ids"] == ["a"]
        finally:
            close_client(client)
        archive = root / "backup.zip"
        BackupService(settings).create(archive)
        assert BackupService.verify(archive)["valid"]
        user = uuid4()
        restored = BackupService.restore(archive, root / "restored", user_id=user, auth=settings.auth)
        scoped = account_settings(load_settings(restored, root / "empty.env"), user)
        assert (scoped.storage.data_dir / scoped.storage.sqlite_filename).is_file()
    print(json.dumps({"status": "passed", "checks": ["imports", "offline assets", "retrieval evaluation", "isolated reader", "backup restore"]}))
    return 0
