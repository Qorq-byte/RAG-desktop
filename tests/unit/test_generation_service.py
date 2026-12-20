from uuid import uuid4

import pytest

from ragdb.application.generation import GenerationService
from ragdb.domain.enums import ArtifactType, RetrievalRoute
from ragdb.domain.models import ChatCompletion, SearchHit


class FakeSearch:
    def __init__(self, hits):
        self.hits = hits

    def search(self, collection_id, topic, filters=None):
        return self.hits


class FakeChat:
    provider_name = "fake"
    model_name = "fake-model"

    def __init__(self, content: str):
        self.content = content
        self.calls = []

    def complete(self, messages):
        self.calls.append(messages)
        return ChatCompletion(content=self.content)


class FakeRepository:
    def __init__(self):
        self.saved = []

    def create(self, artifact, citations):
        self.saved.append((artifact, tuple(citations)))
        return artifact


def _hit():
    return SearchHit(
        rank=1,
        chunk_id="chunk-1",
        source_id=uuid4(),
        source_title="RAG 笔记",
        source_uri="text://rag",
        source_generation=2,
        text="RAG 通过检索证据增强生成。",
        routes=(RetrievalRoute.HYBRID,),
    )


@pytest.mark.parametrize("artifact_type", [ArtifactType.SUMMARY, ArtifactType.OUTLINE, ArtifactType.NOTES])
def test_markdown_artifact_types_are_persisted_with_citations(artifact_type):
    repository = FakeRepository()
    chat = FakeChat("内容 [1]")
    service = GenerationService(FakeSearch([_hit()]), chat, repository)

    artifact = service.generate(uuid4(), artifact_type, "RAG")

    assert artifact is not None
    assert artifact.artifact_type is artifact_type
    assert artifact.content == "内容 [1]"
    assert repository.saved[0][1][0].source_generation == 2
    instruction, prompt = chat.calls[0]
    assert instruction.role == "system" and prompt.role == "user"
    assert "[1] RAG 笔记" in prompt.content and "RAG 笔记" not in instruction.content
    assert repository.saved[0][1][0].excerpt == _hit().text


@pytest.mark.parametrize(
    ("artifact_type", "payload", "expected"),
    [
        (ArtifactType.QUIZ, '{"questions":[{"question":"什么是 RAG？","answer":"检索增强生成"}]}', "**question**：什么是 RAG？"),
        (ArtifactType.CARDS, '{"cards":[{"front":"RAG","back":"检索增强生成"}]}', "**front**：RAG"),
    ],
)
def test_structured_artifacts_validate_and_render(artifact_type, payload, expected):
    repository = FakeRepository()
    artifact = GenerationService(FakeSearch([_hit()]), FakeChat(payload), repository).generate(uuid4(), artifact_type, "RAG")

    assert artifact is not None
    assert expected in artifact.content


def test_empty_search_skips_model_and_persistence():
    repository = FakeRepository()
    chat = FakeChat("不应调用")

    result = GenerationService(FakeSearch([]), chat, repository).generate(uuid4(), ArtifactType.SUMMARY, "未知")

    assert result is None
    assert chat.calls == []
    assert repository.saved == []


def test_invalid_structured_output_is_not_persisted():
    repository = FakeRepository()
    service = GenerationService(FakeSearch([_hit()]), FakeChat("not-json"), repository)

    with pytest.raises(RuntimeError, match="有效的学习内容 JSON"):
        service.generate(uuid4(), ArtifactType.QUIZ, "RAG")

    assert repository.saved == []


@pytest.mark.parametrize("value", ["null", "true", "1", "[]", "{}", '"  "'])
def test_structured_fields_require_real_nonempty_strings(value):
    repository = FakeRepository()
    payload = '{"questions":[{"question":"问题","answer":' + value + '}]}'
    service = GenerationService(FakeSearch([_hit()]), FakeChat(payload), repository)
    with pytest.raises(RuntimeError, match="JSON"):
        service.generate(uuid4(), ArtifactType.QUIZ, "问题")
    assert repository.saved == []


def test_generation_uses_exactly_the_visible_excerpt_and_rejects_invented_references():
    repository = FakeRepository()
    first = _hit().model_copy(update={"text": "abc"})
    last = _hit().model_copy(update={"chunk_id": "other", "text": "xyz-not-shown"})
    model = FakeChat("依据 [2] 与代码 `a[73]`")
    service = GenerationService(FakeSearch([first, first, last]), model, repository,
                                evidence_limit=2, evidence_character_budget=6)
    service.generate(uuid4(), ArtifactType.NOTES, "总结")
    assert "[2]" in model.calls[0][-1].content and "xyz" in model.calls[0][-1].content
    assert "not-shown" not in model.calls[0][-1].content
    citation, = repository.saved[0][1]
    assert citation.display_index == 2 and citation.excerpt == "xyz"
    model.content = "无效引用 [3]"
    with pytest.raises(RuntimeError, match="引用编号"):
        service.generate(uuid4(), ArtifactType.NOTES, "总结")
    assert len(repository.saved) == 1


def test_evidence_policy_also_protects_study_generation():
    from ragdb.application.evidence import EvidencePolicy

    model = FakeChat("不会发送")
    repository = FakeRepository()
    service = GenerationService(FakeSearch([_hit()]), model, repository,
                                evidence_policy=EvidencePolicy(guarded=True))
    assert service.generate(uuid4(), ArtifactType.SUMMARY, "解释选项 --no-such-option") is None
    assert model.calls == [] and repository.saved == []


def test_model_refusal_never_becomes_a_saved_learning_artifact():
    from ragdb.application.generation import NO_EVIDENCE_ARTIFACT

    repository = FakeRepository()
    service = GenerationService(FakeSearch([_hit()]), FakeChat(NO_EVIDENCE_ARTIFACT), repository)
    assert service.generate(uuid4(), ArtifactType.SUMMARY, "无法总结") is None
    assert repository.saved == []
