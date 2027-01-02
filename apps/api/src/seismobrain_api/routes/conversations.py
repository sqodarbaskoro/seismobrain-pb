"""
File: conversations.py
Description: Conversations CRUD and message SSE routes (FR-CHAT-01/02)
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2026-09-16
Modified: 2026-09-18
Version: 0.6.0
Copyright: © 2026 Sri Yanto Qodarbaskoro
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections import Counter
from collections.abc import Iterator, Sequence
from typing import Any, Literal, cast

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from seismobrain_api.auth.deps import resolve_principal, resolve_scoped_principal
from seismobrain_api.chat_doc_qa import run_conversation_doc_qa
from seismobrain_api.container import AppContainer
from seismobrain_api.conversations import ConversationRecord, MessageRecord
from seismobrain_core.evidence_snapshot_generation_record import (
    build_generation_record,
    generation_record_as_dict,
    prompt_context_hash,
    store_evidence_snapshots,
)
from seismobrain_core.grounded_prompt import (
    SYSTEM_PROMPT_VERSION,
    EvidencePromptBlock,
    build_grounded_prompt,
)
from seismobrain_core.grounding_balanced import GroundingMode
from seismobrain_core.query_rewrite import guarded_rewrite

router = APIRouter(prefix="/api/v1", tags=["conversations"])


def _container(request: Request) -> AppContainer:
    return cast(AppContainer, request.app.state.container)


def _user_id(request: Request) -> str:
    return resolve_principal(request).user_id


class CreateConversationBody(BaseModel):
    workspace_id: str = "default"
    title: str = "New chat"


class RenameBody(BaseModel):
    title: str = Field(min_length=1)


class MessageBody(BaseModel):
    content: str = Field(min_length=1)
    mode: str = "standard"
    grounding_mode: Literal["balanced", "strict"] = "balanced"
    scope: dict[str, Any] = Field(default_factory=dict)


def _sse(event_id: str, event: str, data: dict[str, Any]) -> str:
    return f"id: {event_id}\nevent: {event}\ndata: {json.dumps(data)}\n\n"


_EVIDENCE_TAG = re.compile(r"\s*\[E\d+\]", re.IGNORECASE)
STOPPED_MESSAGE = "Stopped before an answer was produced."


def _event(event: str, data: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    return event, data


def _history_summary(messages: Sequence[MessageRecord], limit: int = 6) -> str:
    """Condensed prior turns for the grounded prompt (PRD Appendix B)."""
    turns: list[MessageRecord] = []
    for m in messages:
        if m.role not in ("user", "assistant") or m.status == "interrupted" or not m.content:
            continue
        # A regenerated answer supersedes the one before it.
        if m.role == "assistant" and turns and turns[-1].role == "assistant":
            turns[-1] = m
        else:
            turns.append(m)
    return "\n".join(f"{m.role}: {m.content}" for m in turns[-limit:])


@router.post("/conversations", status_code=201)
def create_conversation(body: CreateConversationBody, request: Request) -> dict[str, Any]:
    user_id = _user_id(request)
    record = _container(request).conversations.create(
        user_id=user_id, workspace_id=body.workspace_id, title=body.title
    )
    return {"id": record.id, "title": record.title, "workspace_id": record.workspace_id}


@router.get("/conversations")
def list_conversations(request: Request, q: str = "") -> dict[str, Any]:
    user_id = resolve_scoped_principal(request, required_scope="read").user_id
    items = _container(request).conversations.search(user_id, q=q)
    return {
        "conversations": [
            {"id": c.id, "title": c.title, "workspace_id": c.workspace_id} for c in items
        ]
    }


@router.get("/conversations/{conversation_id}/messages")
def list_messages(conversation_id: str, request: Request) -> dict[str, Any]:
    user_id = resolve_scoped_principal(request, required_scope="read").user_id
    try:
        record = _container(request).conversations.require_owner(conversation_id, user_id)
    except PermissionError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "id": record.id,
        "title": record.title,
        "messages": [
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "status": m.status,
                "answer": m.answer,
                "citations": m.citations,
                "refusal_type": m.refusal_type,
                "generation_record": m.generation_record,
                "trace": m.trace,
            }
            for m in record.messages
        ],
    }


@router.patch("/conversations/{conversation_id}")
def rename_conversation(
    conversation_id: str, body: RenameBody, request: Request
) -> dict[str, Any]:
    user_id = _user_id(request)
    try:
        record = _container(request).conversations.rename(
            conversation_id, user_id, body.title
        )
    except PermissionError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"id": record.id, "title": record.title}


@router.delete("/conversations/{conversation_id}", status_code=204)
def delete_conversation(conversation_id: str, request: Request) -> None:
    user_id = _user_id(request)
    try:
        _container(request).conversations.delete(conversation_id, user_id)
    except PermissionError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/conversations/{conversation_id}/messages")
def post_message(
    conversation_id: str,
    body: MessageBody,
    request: Request,
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    user_id = _user_id(request)
    container = _container(request)
    try:
        conv = container.conversations.require_owner(conversation_id, user_id)
    except PermissionError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    stream_id = f"msgstream:{conversation_id}"
    # Replay path: if Last-Event-ID provided and stream exists, replay.
    if last_event_id is not None:
        replayed = container.event_log.replay(stream_id, last_event_id)

        def replay_gen() -> Iterator[str]:
            if replayed:
                for event in replayed:
                    etype = str(event.payload.get("event", "status"))
                    yield _sse(event.event_id, etype, event.payload.get("data", {}))
                return
            # Stream gone: return finalized assistant message if present.
            last_question = max(
                (i for i, m in enumerate(conv.messages) if m.role == "user"), default=-1
            )
            answers = [
                m for m in conv.messages[last_question + 1 :] if m.role == "assistant"
            ]
            msg = answers[-1] if answers else None
            if msg is not None and msg.status == "final":
                yield _sse(
                    "final-persisted",
                    "final",
                    {
                        "id": msg.id,
                        "answer": msg.answer,
                        "citations": msg.citations,
                        "status": "final",
                    },
                )
                return
            yield _sse(
                "interrupted",
                "interrupted",
                {"message_id": msg.id if msg else None, "retryable": True},
            )

        return StreamingResponse(replay_gen(), media_type="text/event-stream")

    def generate() -> Iterator[str]:
        scope = body.scope.get("collections")
        turn = _run_turn(
            container,
            conv,
            user_id,
            question=body.content,
            prior=list(conv.messages),
            scope_collections=[str(c) for c in scope] if isinstance(scope, list) else None,
            grounding_mode=body.grounding_mode,
        )
        for event, data in turn:
            eid = container.event_log.append(stream_id, {"event": event, "data": data})
            yield _sse(eid, event, data)

    return StreamingResponse(generate(), media_type="text/event-stream")


def _run_turn(
    container: AppContainer,
    conv: ConversationRecord,
    user_id: str,
    *,
    question: str,
    prior: list[MessageRecord],
    scope_collections: list[str] | None,
    grounding_mode: Literal["balanced", "strict"],
    regenerating: str | None = None,
) -> Iterator[tuple[str, dict[str, Any]]]:
    """Answer one question, yielding (event, data). `prior` is the conversation as it
    stood before the question; `regenerating` is that question's id if it is saved."""
    msg_id = container.conversations.new_message_id()
    cancelled = container.generations.start(msg_id, conv.id, user_id)
    try:
        yield from _turn_events(
            container,
            conv,
            user_id,
            msg_id,
            cancelled,
            question=question,
            prior=prior,
            scope_collections=scope_collections,
            grounding_mode=grounding_mode,
            regenerating=regenerating,
        )
    finally:
        container.generations.finish(msg_id)


def _save_unless_stopped(
    container: AppContainer,
    user_id: str,
    cancelled: threading.Event,
    message: MessageRecord,
    *,
    regenerating: str | None,
) -> Literal["saved", "stopped", "superseded"]:
    """Save the answer, or an "interrupted" marker if stop arrived first.

    `regenerating` is the id of the question being asked again. Its existing answer
    is only replaced by a new answer, and only while it is still the latest question."""
    with container.generations.lock:
        stopped = cancelled.is_set()
        if stopped:
            message = MessageRecord(
                id=message.id,
                conversation_id=message.conversation_id,
                role="assistant",
                content=STOPPED_MESSAGE,
                status="interrupted",
                refusal_type="interrupted",
                trace=message.trace,
                scope_collections=message.scope_collections,
                grounding_mode=message.grounding_mode,
            )
        keep_old = False
        superseded = False
        if regenerating is not None:
            current = container.conversations.require_owner(message.conversation_id, user_id)
            questions = [m.id for m in current.messages if m.role == "user"]
            superseded = questions[-1:] != [regenerating]
            keep_old = stopped or message.refusal_type is not None
        if not (keep_old or superseded):
            container.conversations.add_message(message.conversation_id, user_id, message)
        container.generations.finish(message.id)
    if stopped:
        return "stopped"
    return "superseded" if superseded else "saved"


def _stopped_events(msg_id: str, title: str) -> Iterator[tuple[str, dict[str, Any]]]:
    payload = {
        "id": msg_id,
        "refusal": {"type": "interrupted", "message": STOPPED_MESSAGE},
        "status": "interrupted",
        "conversation_title": title,
    }
    yield "refusal", payload
    yield "final", payload


def _turn_events(
    container: AppContainer,
    conv: ConversationRecord,
    user_id: str,
    msg_id: str,
    cancelled: threading.Event,
    *,
    question: str,
    prior: list[MessageRecord],
    scope_collections: list[str] | None,
    grounding_mode: Literal["balanced", "strict"],
    regenerating: str | None,
) -> Iterator[tuple[str, dict[str, Any]]]:
    conversation_id = conv.id
    yield _event("status", {"stage": "routing"})
    yield _event("status", {"stage": "retrieving"})
    # Never trust body.scope.collections directly: it is client-supplied and,
    # left unfiltered, would let a caller read any collection in the index by
    # naming it (or read every collection by omitting scope entirely — see
    # search_index._scoped's collection_ids=None case). Resolve what this user
    # is actually allowed to read first, then intersect.
    allowed_collection_ids = container.collection_access.list_collections(user_id)
    if scope_collections is not None:
        requested_collection_ids = set(scope_collections)
        collection_ids = [
            c for c in allowed_collection_ids if c in requested_collection_ids
        ]
    else:
        collection_ids = allowed_collection_ids
    yield _event("status", {"stage": "generating"})
    history = [m.content for m in prior if m.role == "user"]
    history_summary = _history_summary(prior)
    resolved_question = guarded_rewrite(question, history=history).query
    if regenerating is None:
        user_msg = MessageRecord(
            id=container.conversations.new_message_id(),
            conversation_id=conversation_id,
            role="user",
            content=question,
            status="final",
        )
        with container.generations.lock:
            container.conversations.add_message(conversation_id, user_id, user_msg)
    conversation_title = container.conversations.require_owner(conversation_id, user_id).title
    yield _event(
        "conversation",
        {"id": conversation_id, "title": conversation_title, "message_id": msg_id},
    )
    started_at = time.monotonic()
    result = run_conversation_doc_qa(
        container,
        question=resolved_question,
        collection_ids=collection_ids,
        history_summary=history_summary,
        mode=GroundingMode(grounding_mode),
        cancelled=cancelled.is_set,
    )
    latency_ms = (time.monotonic() - started_at) * 1000
    container.analytics.record_usage(route=result.route.value, workspace_id=conv.workspace_id)
    container.analytics.record_latency(latency_ms)
    trace = {
        "resolved_query": resolved_question,
        "route": result.route.value,
        "collection_ids": collection_ids,
        "evidence_count": len(result.citations),
        "latency_ms": round(latency_ms),
    }
    asked_with: dict[str, Any] = {
        "trace": trace,
        "scope_collections": scope_collections,
        "grounding_mode": grounding_mode,
    }
    if cancelled.is_set():
        _save_unless_stopped(
            container,
            user_id,
            cancelled,
            MessageRecord(
                id=msg_id,
                conversation_id=conversation_id,
                role="assistant",
                content="",
                **asked_with,
            ),
            regenerating=regenerating,
        )
        yield from _stopped_events(msg_id, conversation_title)
        return
    yield _event("trace", trace)
    yield _event("status", {"stage": "verifying"})

    if result.refusal is not None:
        container.analytics.record_refusal(result.refusal.type.value)
        container.analytics.record_unanswered(question)
        refusal_payload = {
            "id": msg_id,
            "route": result.route.value,
            "refusal": {
                "type": result.refusal.type.value,
                "message": result.refusal.message,
            },
            "status": "final",
            "conversation_title": conversation_title,
        }
        assistant = MessageRecord(
            id=msg_id,
            conversation_id=conversation_id,
            role="assistant",
            content=result.refusal.message,
            status="final",
            route=result.route.value,
            refusal_type=result.refusal.type.value,
            answer=[],
            citations={},
            **asked_with,
        )
        saved = _save_unless_stopped(
            container, user_id, cancelled, assistant, regenerating=regenerating
        )
        if saved == "stopped":
            yield from _stopped_events(msg_id, conversation_title)
            return
        if saved == "superseded":
            yield _event("final", {"id": msg_id, "status": "superseded"})
            return
        yield _event("refusal", refusal_payload)
        yield _event("final", refusal_payload)
        return

    # Exactly what was sent to the model, cited or not. Never substitute anything.
    evidence_text = dict(result.evidence_texts)

    snapshot_uris = store_evidence_snapshots(container.evidence_snapshots, evidence_text)
    prompt = build_grounded_prompt(
        question=resolved_question,
        evidence=[
            EvidencePromptBlock(evidence_id=eid, text=text)
            for eid, text in evidence_text.items()
        ],
        history_summary=history_summary,
    )
    provider_name = "configured"
    model_name = "configured"
    active = container.admin_catalog.list_providers()
    if active:
        provider_name = active[0].kind
        model_name = active[0].models[0] if active[0].models else "configured"
    gen_record = build_generation_record(
        messages=prompt.messages,
        evidence_ids=list(evidence_text),
        evidence_uris=snapshot_uris,
        question=resolved_question,
        history_summary=history_summary,
        provider=provider_name,
        model=model_name,
        temperature=0.0,
        seed=42,
        max_output_tokens=1024,
        system_prompt_version=SYSTEM_PROMPT_VERSION,
        prompt_blob_uri=container.evidence_snapshots.put(
            "\n".join(m.content for m in prompt.messages)
        ),
    )
    recomputed = prompt_context_hash(
        messages=prompt.messages,
        evidence_ids=list(evidence_text),
        template_version=gen_record.prompt_template_version,
    )
    assert recomputed == gen_record.prompt_context_hash

    sentence_events: list[dict[str, Any]] = []
    answer_parts: list[dict[str, Any]] = []
    citations_out: dict[str, Any] = {}
    if result.grounding is not None:
        for index, sent in enumerate(result.grounding.sentences):
            cite_ids = []
            for eid in sent.evidence_ids:
                cid = f"C{len(citations_out) + 1}"
                meta = next(
                    (c for c in result.citations if c.evidence_id == eid), None
                )
                citations_out[cid] = {
                    "evidence_id": eid,
                    "title": meta.title if meta else eid,
                    "section": meta.section_path if meta else "",
                    "page": meta.page if meta else None,
                    "extraction_method": meta.extraction_method if meta else "digital",
                    "text": evidence_text.get(eid, meta.title if meta else eid),
                    "relevance": meta.relevance if meta else 1.0,
                }
                cite_ids.append(cid)
            support = "supported"
            if result.support is not None and index < len(result.support.delivered):
                support = result.support.delivered[index]
            sentence = {
                "index": index,
                "text": sent.text,
                "evidence": list(sent.evidence_ids),
                "support": support,
            }
            sentence_events.append(sentence)
            answer_parts.append(
                {
                    "text": sent.text,
                    "citations": cite_ids,
                    "support": support,
                }
            )
    elif result.answer_text:
        sentence_events.append(
            {
                "index": 0,
                "text": result.answer_text,
                "evidence": [c.evidence_id for c in result.citations],
                "support": "supported",
            }
        )
        answer_parts.append(
            {
                "text": result.answer_text,
                "citations": [f"C{i+1}" for i, _ in enumerate(result.citations)],
                "support": "supported",
            }
        )
        for i, cite in enumerate(result.citations):
            citations_out[f"C{i+1}"] = {
                "evidence_id": cite.evidence_id,
                "title": cite.title,
                "section": cite.section_path,
                "page": cite.page,
                "extraction_method": cite.extraction_method,
                "text": evidence_text.get(cite.evidence_id, cite.title),
                "relevance": cite.relevance,
            }

    removed = result.grounding.removed if result.grounding is not None else 0
    supported = sum(1 for part in answer_parts if part["support"] == "supported")
    pre_labels = result.support.pre_verification if result.support is not None else ()
    assistant = MessageRecord(
        id=msg_id,
        conversation_id=conversation_id,
        role="assistant",
        content=result.answer_text or "",
        status="final",
        route=result.route.value,
        answer=answer_parts,
        citations=citations_out,
        grounding_summary_pre=dict(Counter(pre_labels)),
        grounding_summary_final={"supported": supported, "removed": removed},
        generation_record=generation_record_as_dict(gen_record),
        evidence_snapshot_uris=dict(snapshot_uris),
        **asked_with,
    )
    saved = _save_unless_stopped(
        container, user_id, cancelled, assistant, regenerating=regenerating
    )
    if saved == "stopped":
        yield from _stopped_events(msg_id, conversation_title)
        return
    if saved == "superseded":
        yield _event("final", {"id": msg_id, "status": "superseded"})
        return
    for sentence in sentence_events:
        yield _event("sentence", sentence)
    if result.citations:
        yield _event("evidence",
            {
                "items": [
                    {
                        "label": c.evidence_id,
                        "title": c.title,
                        "section_path": c.section_path,
                        "page": c.page,
                        "extraction_method": c.extraction_method,
                        "text": evidence_text.get(c.evidence_id, c.title),
                        "score": c.relevance,
                    }
                    for c in result.citations
                ]
            },
        )

    final_payload = {
        "id": msg_id,
        "conversation_title": conversation_title,
        "route": result.route.value,
        "answer": assistant.answer,
        "citations": assistant.citations,
        "grounding": {
            "mode": grounding_mode,
            "supported": supported,
            "removed": removed,
            "banner": result.grounding.banner if result.grounding is not None else None,
        },
        "generation_record": assistant.generation_record,
        "status": "final",
    }
    yield _event("final", final_payload)


@router.post("/conversations/{conversation_id}/messages/{message_id}/stop")
def stop_message(
    conversation_id: str, message_id: str, request: Request
) -> dict[str, Any]:
    """Cancel an answer that is still being generated. A provider call already in
    flight runs to completion, but its answer is discarded."""
    user_id = _user_id(request)
    container = _container(request)
    if container.generations.cancel(message_id, conversation_id, user_id):
        return {"id": message_id, "status": "interrupted"}
    try:
        msg = container.conversations.get_message(conversation_id, message_id, user_id)
    except PermissionError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if msg is None:
        raise HTTPException(status_code=404, detail="message not found")
    return {"id": msg.id, "status": msg.status}


@router.post("/conversations/{conversation_id}/messages/{message_id}/regenerate")
def regenerate_message(
    conversation_id: str, message_id: str, request: Request
) -> dict[str, Any]:
    """Ask the latest question again, against current documents and permissions."""
    user_id = _user_id(request)
    container = _container(request)
    try:
        conv = container.conversations.require_owner(conversation_id, user_id)
    except PermissionError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    messages = list(conv.messages)
    index = next((i for i, m in enumerate(messages) if m.id == message_id), None)
    if index is None or messages[index].role != "assistant":
        raise HTTPException(status_code=404, detail="message not found")
    asked = max((i for i in range(index) if messages[i].role == "user"), default=None)
    if asked is None:
        raise HTTPException(status_code=404, detail="message not found")
    # History attaches an answer to the last question, so only that one can be redone.
    if any(m.role == "user" for m in messages[index + 1 :]):
        raise HTTPException(status_code=409, detail="only the latest answer can be regenerated")
    old = messages[index]
    if old.grounding_mode is None:
        raise HTTPException(
            status_code=409,
            detail="this answer's settings were not saved; ask the question again",
        )
    final: dict[str, Any] = {}
    for event, data in _run_turn(
        container,
        conv,
        user_id,
        question=messages[asked].content,
        prior=messages[:asked],
        scope_collections=old.scope_collections,
        grounding_mode="strict" if old.grounding_mode == "strict" else "balanced",
        regenerating=messages[asked].id,
    ):
        if event == "final":
            final = data
    if final["status"] == "superseded":
        raise HTTPException(status_code=409, detail="a newer question was asked meanwhile")
    return {
        # A stop or refusal saves nothing: the earlier answer stays.
        "id": message_id if final.get("refusal") else final["id"],
        "status": final["status"],
        "answer": final.get("answer", []),
        "refusal": final.get("refusal"),
    }


@router.get("/conversations/{conversation_id}/messages/{message_id}/copy")
def copy_with_citations(
    conversation_id: str, message_id: str, request: Request
) -> dict[str, Any]:
    user_id = _user_id(request)
    try:
        msg = _container(request).conversations.get_message(
            conversation_id, message_id, user_id
        )
    except PermissionError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if msg is None:
        raise HTTPException(status_code=404, detail="message not found")
    lines: list[str] = []
    for part in msg.answer:
        text = str(part.get("text", ""))
        cites = part.get("citations") or []
        cite_bits = []
        for cid in cites:
            meta = msg.citations.get(str(cid), {})
            title = meta.get("title", cid)
            section = meta.get("section", "")
            page = meta.get("page")
            bits = [str(title), str(section or ""), f"p.{page}" if page else ""]
            cite_bits.append(" ".join(b for b in bits if b))
        suffix = f" ({'; '.join(cite_bits)})" if cite_bits else ""
        text = _EVIDENCE_TAG.sub("", text).strip()
        # A tag written after the full stop arrives as a sentence of its own.
        if re.search(r"\w", text):
            lines.append(text + suffix)
        elif lines and not lines[-1].endswith(suffix):
            lines[-1] += suffix
        elif not lines and suffix:
            lines.append(suffix.strip())
    return {"markdown": "\n\n".join(lines), "format": "markdown"}
