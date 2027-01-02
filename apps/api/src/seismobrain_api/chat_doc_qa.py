"""
File: chat_doc_qa.py
Description: Wire conversations SSE to core run_doc_qa + configured LLM provider
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2026-09-17
Modified: 2026-11-29
Version: 0.4.0
Copyright: © 2026 Sri Yanto Qodarbaskoro
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from functools import partial

from seismobrain_adapters.llm.strategies import (
    AnthropicProvider,
    GeminiProvider,
    OpenAICompatibleProvider,
)
from seismobrain_adapters.models.in_process import InProcessModelGateway
from seismobrain_api.container import AppContainer
from seismobrain_api.provider_test import allowed_by_air_gap, build_strategy
from seismobrain_api.search_index import IndexedHit
from seismobrain_core.answerability import SemanticGateInput
from seismobrain_core.citation_renderer import CitationMetadata
from seismobrain_core.context_builder import EvidenceItem, build_context
from seismobrain_core.doc_qa import DEFAULT_MAX_CONTEXT_TOKENS, DocQaResult, run_doc_qa
from seismobrain_core.envelope import EnvelopeCipher
from seismobrain_core.grounding_balanced import GroundingMode
from seismobrain_core.ports.llm_provider import LLMCompletion, LLMMessage
from seismobrain_core.router import RouteClass
from seismobrain_core.typed_refusals import RefusalType, make_refusal
from seismobrain_models.backends import order_by_scores

_LLM_KINDS = frozenset({"openai_compatible", "anthropic", "gemini", "ollama_vllm"})

# Fused candidates the cross-encoder reranks, and how many survive into context.
RERANK_POOL = 50
FINAL_TOP_K = 20


def _chunk_key(hit: IndexedHit) -> str:
    return str(hit.metadata.get("chunk_id") or hit.document_id)


_ProviderStrategy = OpenAICompatibleProvider | AnthropicProvider | GeminiProvider


def _provider_candidates(
    container: AppContainer,
) -> list[tuple[_ProviderStrategy, str, str, bool]]:
    """Newest providers first so a later working config beats an earlier dead one.
    The third element is the provider's circuit-breaker key, the fourth whether it is
    declared local."""
    records = [
        p
        for p in container.admin_catalog.list_providers()
        if p.kind in _LLM_KINDS
        and p.models
        and p.base_url
        and allowed_by_air_gap(p, air_gapped=container.settings.air_gapped)
    ]
    candidates: list[tuple[_ProviderStrategy, str, str, bool]] = []
    for record in reversed(records):
        api_key = (
            EnvelopeCipher(
                master_key=container.settings.master_key, key_id=record.secret.key_id
            )
            .decrypt(record.secret)
            .decode()
        )
        strategy = build_strategy(
            kind=record.kind,
            base_url=record.base_url,
            api_key=api_key,
            transport=container.llm_transport,
        )
        candidates.append(
            (
                strategy,
                record.models[0],
                f"{record.id}:{record.models[0]}",
                record.locality == "local",
            )
        )
    return candidates


def run_conversation_doc_qa(
    container: AppContainer,
    *,
    question: str,
    collection_ids: list[str] | None = None,
    history_summary: str = "",
    mode: GroundingMode = GroundingMode.BALANCED,
    cancelled: Callable[[], bool] = lambda: False,
) -> DocQaResult:
    """`collection_ids` is trusted as-is: the caller (the chat route) must already
    have resolved it to the collections this user is allowed to read, e.g. via
    `collection_access.list_collections()` intersected with any requested scope.
    Passing an unvalidated, client-supplied list here reopens the retrieval-time
    ACL bypass this function's `guard` step does not independently catch."""
    candidates = _provider_candidates(container)
    if not candidates:
        return DocQaResult(
            route=RouteClass.DOC_QA,
            grounding=None,
            citations=(),
            support=None,
            refusal=make_refusal(RefusalType.PROVIDER_ERROR),
            answer_text=None,
        )
    gateway = InProcessModelGateway(backend=container.model_backend)

    # Retrieval + rerank are computed once up front (not inside the retrieve/rerank
    # closures) so citation_meta's E-labels can be derived from the exact same
    # relevance-sorted order that context_builder.build_context uses internally —
    # otherwise the two would drift out of sync whenever rerank actually changes an
    # item's relevance, and a citation could point at the wrong chunk's metadata.
    # Rerank a deeper fused pool than the LLM will see: a cross-encoder can only
    # promote a chunk that made it into the pool, so cutting to the final size
    # before reranking would leave it nothing to recover.
    pool = container.search_index.query(text=question, collection_ids=collection_ids)[
        :RERANK_POOL
    ]
    raw_items = [
        EvidenceItem(chunk_id=_chunk_key(hit), text=hit.text, relevance=float(hit.score))
        for hit in pool
    ]
    top_rerank_score: float | None = None
    if raw_items:
        scores = gateway.rerank_scores(question, [item.text for item in raw_items])
        top_rerank_score = max(scores)
        order = order_by_scores(scores)[:FINAL_TOP_K]
        ranked_items = [
            replace(raw_items[doc_index], relevance=1.0 - (rank / len(order)))
            for rank, doc_index in enumerate(order)
        ]
    else:
        ranked_items = []
    kept_ids = {item.chunk_id for item in ranked_items}
    raw_items = [item for item in raw_items if item.chunk_id in kept_ids]
    hits = [hit for hit in pool if _chunk_key(hit) in kept_ids]
    hit_by_chunk_id = {_chunk_key(hit): hit for hit in hits}
    ranked_by_chunk_id = {item.chunk_id: item for item in ranked_items}

    def retrieve(_q: str) -> list[EvidenceItem]:
        return list(raw_items)

    def guard(items: list[EvidenceItem]) -> list[EvidenceItem]:
        # AuthorizationGuard is applied at retrieval filter time; fail closed if empty.
        return items

    def rerank(_q: str, items: list[EvidenceItem]) -> list[EvidenceItem]:
        # ponytail: assumes guard never filters (true today — guard is a no-op
        # above); if guard starts filtering, rescope ranked_items to `items` here.
        allowed = {item.chunk_id for item in items}
        return [ranked_by_chunk_id[cid] for cid in ranked_by_chunk_id if cid in allowed]

    def generate(
        messages: Sequence[LLMMessage],
        max_tokens: int,
        temperature: float,
        seed: int,
    ) -> LLMCompletion:
        last_error: Exception | None = None
        tried_local = False
        for strategy, model_id, breaker_key, is_local in candidates:
            # A failing local provider must not send the evidence to an external one.
            if tried_local and not is_local:
                continue
            if cancelled():
                raise RuntimeError("generation stopped by the user")
            tried_local = tried_local or is_local
            # One backoff retry on rate limits / transient upstream errors; a provider
            # that keeps failing is skipped (circuit open) instead of timing out again.
            breaker = container.llm_breakers.get(breaker_key)
            try:
                return breaker.call(
                    partial(
                        strategy.complete,
                        messages,
                        model_id=model_id,
                        temperature=temperature,
                        seed=seed,
                        max_tokens=max_tokens,
                    )
                )
            except Exception as exc:  # noqa: BLE001 — try next configured provider
                last_error = exc
                continue
        assert last_error is not None
        raise last_error

    # Build the same context run_doc_qa will build internally (same items, same
    # budget) so citation_meta's E-labels are read off the labels build_context
    # actually assigned rather than re-derived from the pre-drop sort order. Those
    # two can disagree whenever an item doesn't fit the token budget: build_context
    # skips it without consuming a label, so every later item's number shifts down
    # by one relative to a naive sorted-index labelling.
    ctx = build_context(ranked_items, max_tokens=DEFAULT_MAX_CONTEXT_TOKENS)
    citation_meta: dict[str, CitationMetadata] = {}
    for label, item in ctx.blocks:
        hit = hit_by_chunk_id.get(item.chunk_id)
        citation_meta[label] = CitationMetadata(
            evidence_id=label,
            title=str(hit.metadata.get("title") or hit.document_id) if hit else item.chunk_id,
            section_path=str(hit.metadata.get("section_path") or "") if hit else "",
            page=(int(hit.metadata.get("page") or 0) or None) if hit else None,
            page_end=(int(hit.metadata.get("page_end") or 0) or None) if hit else None,
            table_ref=(str(hit.metadata.get("table_ref") or "") or None) if hit else None,
            extraction_method=(
                str(hit.metadata.get("extraction_method") or "digital") if hit else "digital"
            ),
            relevance=item.relevance,
        )

    return run_doc_qa(
        question,
        retrieve=retrieve,
        guard=guard,
        rerank=rerank,
        generate=generate,
        gateway=gateway,
        citation_meta=citation_meta,
        history_summary=history_summary,
        mode=mode,
        # Must match the build_context() call above — that's what keeps
        # citation_meta's E-labels aligned with the ones run_doc_qa assigns.
        max_context_tokens=DEFAULT_MAX_CONTEXT_TOKENS,
        semantic_gate=_semantic_gate(container, question, collection_ids, top_rerank_score),
    )


def _semantic_gate(
    container: AppContainer,
    question: str,
    collection_ids: list[str] | None,
    top_rerank_score: float | None,
) -> SemanticGateInput | None:
    """Model signals for the gate when the active models have calibrated thresholds;
    None leaves the word-overlap gate in charge (e.g. keyword-only fallback)."""
    backend = container.model_backend
    min_similarity = getattr(backend, "answerability_min_similarity", None)
    if min_similarity is None:
        return None
    top = container.search_index.top_dense_similarity(question, collection_ids=collection_ids)
    if top is None:
        return None
    min_rerank = getattr(backend, "answerability_min_rerank_score", None)
    return SemanticGateInput(
        top_similarity=top,
        min_similarity=float(min_similarity),
        top_rerank_score=top_rerank_score,
        min_rerank_score=float(min_rerank) if min_rerank is not None else None,
    )
