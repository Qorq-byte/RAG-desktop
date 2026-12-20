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
# Require a whole, visibly explicit product code. Unadorned numbers, dates,
# mixed-case names and ordinary lowercase software versions are not identifiers.
_PRODUCT_CODE = re.compile(r"(?<![A-Za-z0-9_-])[A-Z]{2,}[0-9]{2,}[A-Z]?(?![A-Za-z0-9_-])")
_BOUNDARY = re.compile(r"(?i)<\s*/?\s*evidence\b[^>]*>")


def format_evidence(excerpts: Sequence[tuple[SearchHit, str]]) -> str:
    """Keep private URIs in local snapshots and escape structural prompt delimiters."""
    def clean(value: str) -> str:
        return _BOUNDARY.sub(lambda m: "&lt;" + m[0][1:-1] + "&gt;", value)

    return "\n\n".join(
        f"[{number}] {clean(' '.join(hit.source_title.split()))}\n{clean(text)}"
        for number, (hit, text) in enumerate(excerpts, 1)
    )


_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_INLINE_CODE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)", re.DOTALL)
_REFERENCE = re.compile(r"(?<!\\)\[([0-9]+)\](?!\()")


def reference_numbers(content: str) -> set[str]:
    lines = []
    fence = None
    for line in content.splitlines():
        marker = _FENCE.match(line)
        if fence is not None:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = None
        elif marker:
            fence = marker[1]
        else:
            lines.append(line)
    return set(_REFERENCE.findall(_INLINE_CODE.sub("", "\n".join(lines))))


def verified_references(content: str, count: int) -> set[str]:
    references = reference_numbers(content)
    if references - {str(index) for index in range(1, count + 1)}:
        raise RuntimeError("回答使用了本轮证据中不存在的引用编号，请重试。")
    return references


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
    original = normalize("NFKC", question)
    normalized = original.casefold()
    identifiers = {*_CODE.findall(normalized), *_HTTP_STATUS.findall(normalized)}
    identifiers.update(item.casefold() for item in _PRODUCT_CODE.findall(original))
    if not identifiers:
        return True
    evidence = normalize("NFKC", "\n".join(f"{hit.source_title}\n{text}" for hit, text in excerpts)).casefold()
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
