"""One scoped retrieval retry, with evidence checked before advice is generated."""
from pydantic import ValidationError

from .models import KnowledgeAssessment
from .providers import ProviderError
from .retrieval import normalized, tokens
from .telemetry import span


def _verified_quotes(evidence, passages):
    verified = {}
    for item in evidence:
        hit = passages.get(item.chunk_id)
        offset = hit["excerpt"].find(item.quote) if hit is not None else -1
        if offset < 0 or not any(character.isalnum() for character in item.quote):
            return []
        start = hit["excerpt_start"] + offset
        verified[(hit["document_id"], start, item.quote)] = {
            **hit, "excerpt": item.quote, "content": item.quote,
            "excerpt_start": start, "excerpt_end": start + len(item.quote),
        }
    return list(verified.values())


def _search_signature(query, method):
    return method, tuple(tokens(query)) or normalized(query).strip()


def search_with_evidence(knowledge, provider, facility_id, query, messages, *, question=None):
    """The server owns facility, applicable versions and the two-search limit."""
    assess = getattr(provider, "assess_knowledge", None)
    initial_query = query
    question = messages[-1]["text"] if question is None else question
    method = "hybrid"
    passages = {}
    source_snapshot = None
    statement_conflicts = []
    fallback_reason = "no_evidence"
    history = [{"role": message["role"], "text": message["text"][:800]} for message in messages[-5:-1]]
    for remaining in (1, 0):
        context = knowledge.search(facility_id, query, method=method, required_query=initial_query,
                                   include_source_snapshot=True, answer_question=question)
        context.update(retrieval_policy="agentic", retrieval_attempts=2 - remaining)
        if source_snapshot is not None and context["source_snapshot"] != source_snapshot:
            return {**context, "results": [], "conflicts": [], "availability": "unavailable", "evidence_status": "stale"}
        source_snapshot = context["source_snapshot"]
        statement_conflicts.extend(context.get("statement_conflicts", []))
        context["statement_conflicts"] = statement_conflicts
        if context["availability"] == "conflict":
            return {**context, "evidence_status": "conflict"}
        # A rewrite can recover from zero matches, but cannot make missing,
        # retired or out-of-period documents eligible for the current facility.
        if context.get("searchable_documents") == 0:
            reason = {"expired_only": "source_expired", "future_only": "source_future"}.get(
                context["availability"], "no_searchable_documents")
            return {**context, "evidence_status": "insufficient", "fallback_reason": reason}
        latest = {hit["chunk_id"]: hit for hit in context["results"]}
        passages = {**latest, **{key: hit for key, hit in passages.items() if key not in latest}}
        if not callable(assess):
            fallback_reason = "assessment_unavailable"
            break
        if not knowledge.references_current(facility_id, passages.values(), source_snapshot=source_snapshot):
            return {**context, "results": [], "availability": "unavailable", "evidence_status": "stale"}
        payload = {
            "question": question,
            "history": history,
            "query": query,
            "method": context["search_method"],
            "embedding_status": context["embedding_status"],
            "remaining_searches": remaining,
            "passages": [{key: hit[key] for key in ("chunk_id", "title", "excerpt", "freshness")}
                         for hit in passages.values()],
        }
        try:
            with span("rag.assess", candidates=len(passages)) as trace:
                judgment = KnowledgeAssessment.model_validate(assess(payload))
                trace.mark("held" if judgment.action in ("insufficient", "clarify") else "ok", route=judgment.action)
        except (ProviderError, ValidationError):
            fallback_reason = "assessment_failed"
            break
        if judgment.action == "sufficient":
            verified = _verified_quotes(judgment.evidence, passages)
            if verified:
                return {**context, "results": verified, "evidence_status": "sufficient",
                        "availability": "current" if any(hit["freshness"] == "applicable" for hit in verified) else "unknown_only"}
            fallback_reason = "invalid_assessment_quote"
            break
        if judgment.action == "clarify":
            return {**context, "results": [], "availability": "unavailable", "evidence_status": "clarify"}
        if judgment.action != "retry":
            break
        if not remaining:
            fallback_reason = "retry_exhausted"
            break
        effective_method = "keyword" if context["search_method"] == "bm25" and judgment.retry_method == "keyword" else method
        if _search_signature(judgment.retry_query, judgment.retry_method) == _search_signature(query, effective_method):
            fallback_reason = "repeat_search"
            break
        query, method = judgment.retry_query, judgment.retry_method
    return {**context, "results": [], "evidence_status": "insufficient", "fallback_reason": fallback_reason,
            "availability": context["availability"] if context["availability"] in ("expired_only", "future_only") else "unavailable"}
