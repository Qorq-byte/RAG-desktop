"""Select answer evidence using retrieval support and explicit identifiers."""

from collections.abc import Sequence
from dataclasses import dataclass
from math import isfinite
import re
from unicodedata import normalize

from ragdb.config import ChatSettings
from ragdb.domain.enums import RetrievalRoute
from ragdb.domain.models import SearchHit
from ragdb.domain.ports import EmbeddingProvider


# Chroma's similarity transform is distance- and embedding-dependent.
_CALIBRATED_FLOORS = {("local", "BAAI/bge-small-zh-v1.5"): 0.54}
_CODE = re.compile(r"(?<![a-z0-9_])(?:--[a-z][a-z0-9_-]*|[a-z][a-z0-9]*_[a-z0-9_]+)(?![a-z0-9_])")
_HTTP_STATUS = re.compile(r"(?<![a-z0-9_])http[ /:-]+([1-5][0-9]{2})(?![a-z0-9_])")


@dataclass(frozen=True)
class EvidencePolicy:
    guarded: bool = False
    min_semantic_score: float | None = None

    @classmethod
    def for_embedding(cls, settings: ChatSettings, provider: EmbeddingProvider) -> "EvidencePolicy":
        if settings.evidence_policy == "unfiltered":
            return cls()
        floor = settings.evidence_min_semantic_score
        if floor is None:
            floor = _CALIBRATED_FLOORS.get((provider.provider_name, provider.model_name))
        return cls(guarded=True, min_semantic_score=floor)


@dataclass(frozen=True)
class EvidenceSelection:
    excerpts: list[tuple[SearchHit, str]]
    reason: str
    similarity_rejected: int = 0


def _has_retrieval_support(hit: SearchHit, floor: float) -> bool:
    if hit.scores.keyword is not None or any(route in hit.routes for route in (RetrievalRoute.KEYWORD, RetrievalRoute.HYBRID)):
        return True
    score = hit.scores.semantic
    return score is not None and isfinite(score) and score >= floor


def _contains_identifiers(question: str, excerpts: Sequence[tuple[SearchHit, str]]) -> bool:
    normalized = normalize("NFKC", question).casefold()
    identifiers = {*_CODE.findall(normalized), *_HTTP_STATUS.findall(normalized)}
    if not identifiers:
        return True
    evidence = normalize("NFKC", "\n".join(f"{hit.source_title}\n{hit.source_uri}\n{text}" for hit, text in excerpts)).casefold()
    for identifier in identifiers:
        boundary = r"a-z0-9_-" if identifier.startswith("--") else r"a-z0-9_"
        if re.search(rf"(?<![{boundary}]){re.escape(identifier)}(?![{boundary}])", evidence) is None:
            return False
    return True


def select_evidence(
    hits: Sequence[SearchHit], *, limit: int, character_budget: int, question: str = "",
    policy: EvidencePolicy = EvidencePolicy(),
) -> EvidenceSelection:
    if not hits:
        return EvidenceSelection([], "no_results")
    floor = policy.min_semantic_score if policy.guarded else None
    qualified = hits if floor is None else [hit for hit in hits if _has_retrieval_support(hit, floor)]
    rejected = len(hits) - len(qualified)
    if not qualified:
        return EvidenceSelection([], "below_similarity_floor", rejected)

    excerpts = []
    seen = set()
    remaining = character_budget
    for hit in qualified:
        if remaining <= 0 or len(excerpts) >= limit:
            break
        if hit.chunk_id in seen:
            continue
        text = hit.text[:remaining].rstrip()
        if not text:
            continue
        excerpts.append((hit, text))
        seen.add(hit.chunk_id)
        remaining -= len(text)

    if not excerpts:
        return EvidenceSelection([], "empty_excerpt", rejected)
    if policy.guarded and not _contains_identifiers(question, excerpts):
        return EvidenceSelection([], "missing_identifier", rejected)
    return EvidenceSelection(excerpts, "selected", rejected)
