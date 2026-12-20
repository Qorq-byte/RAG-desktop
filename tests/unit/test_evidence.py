from types import SimpleNamespace
from uuid import uuid4

import pytest

from ragdb.application.evidence import EvidencePolicy, select_evidence
from ragdb.config import ChatSettings
from ragdb.domain.models import SearchHit, SearchScores


def candidate(text, *, score=.8, keyword=False):
    return SearchHit(rank=1, chunk_id="chunk", source_id=uuid4(), source_title="资料", source_uri="text://source",
                     text=text, routes=("vector", "keyword") if keyword else ("vector",),
                     scores=SearchScores(semantic=score, keyword=-1 if keyword else None))


def test_floors_are_model_specific_and_can_be_overridden():
    bge = SimpleNamespace(provider_name="local", model_name="BAAI/bge-small-zh-v1.5")
    ollama = SimpleNamespace(provider_name="ollama", model_name="embeddinggemma:latest")
    settings = ChatSettings()

    assert EvidencePolicy.for_embedding(settings, bge) == EvidencePolicy(True, .54)
    assert EvidencePolicy.for_embedding(settings, ollama) == EvidencePolicy(True, None)
    assert EvidencePolicy.for_embedding(ChatSettings(evidence_min_semantic_score=.63), ollama) == EvidencePolicy(True, .63)
    assert EvidencePolicy.for_embedding(ChatSettings(evidence_policy="unfiltered", evidence_min_semantic_score=.63), bge) == EvidencePolicy()


@pytest.mark.parametrize(("question", "text"), [
    ("如何处理 ERR_VAULT_9831？", "系统记录了 ERR_VAULT_98310。"),
    ("--offline 如何使用？", "使用 --offline-only 打开高级配置。"),
    ("HTTP 429 如何处理？", "认证失败时返回 HTTP 401。"),
    ("请比较 AZ710 与 AZ720 的接口", "AZ710 和 AZ7200 接口互通。"),
    ("ＱＲ８５ 的电源接口？", "QR850 电源采用双口。"),
    ("Does BX39 use USB?", "Parts for CBX39 are available."),
])
def test_nearby_identifiers_cannot_satisfy_literal_requirement(question, text):
    selection = select_evidence([candidate(text, keyword=True)], limit=5, character_budget=1200,
                                question=question, policy=EvidencePolicy(guarded=True))
    assert selection.reason == "missing_identifier"
    assert selection.excerpts == []


def test_explicit_product_reference_respects_visibility_normalization_and_policy():
    hit = candidate("设备带有蓝色指示灯。条码为 qr85。")
    kwargs = dict(limit=1, question="ＱＲ８５ 指示灯是什么颜色？", policy=EvidencePolicy(guarded=True))
    assert select_evidence([hit], character_budget=80, **kwargs).reason == "selected"
    assert select_evidence([hit], character_budget=8, **kwargs).reason == "missing_identifier"
    assert select_evidence([hit], limit=1, character_budget=8, question="QR85").reason == "selected"
    for query in ("支持 IPv6 吗？", "What is the setup in 2026?", "如何安装 python311？"):
        assert select_evidence([hit], limit=1, character_budget=8, question=query,
                               policy=EvidencePolicy(guarded=True)).reason == "selected"


def test_literal_must_be_present_in_actual_excerpt():
    hit = candidate("处理方法见后文。若出现 err_vault_9831，请重新登录。")
    question = "ERR_VAULT_9831 如何处理？"
    policy = EvidencePolicy(guarded=True, min_semantic_score=.54)

    assert select_evidence([hit], limit=5, character_budget=7, question=question, policy=policy).excerpts == []
    selected = select_evidence([hit], limit=5, character_budget=1200, question=question, policy=policy)
    assert selected.excerpts == [(hit, hit.text)]
    assert selected.reason == "selected"
