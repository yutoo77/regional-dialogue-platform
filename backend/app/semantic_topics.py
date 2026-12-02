"""Incremental, grounded related-topic suggestions from local text vectors."""
from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass
from struct import Struct

from pydantic import ValidationError

from .observations import describes_time, eligible, observation_view, supported_evidence
from .providers import ProviderError
from .retrieval import EmbeddingUnavailable, OllamaEmbeddings, normalized, tokens
from .semantic_topic_decision import SEMANTIC_TOPIC_VERSION, SemanticTopicDecision
from .themes import EMBEDDING_METHOD, ThemeService, digest, information_group, normal_label, stamp


INDEX_VERSION = "observations-embeddinggemma-sts-v4"
BATCH_SIZE = 2
INTERVAL = 10
NEIGHBORS = 128
MIN_COSINE = .72
MIN_MARGIN = .035
DECISION_MIN_COSINE = .62
DECISION_OPTIONS = 3
DECISION_EXAMPLES = 3
ASPECTS = {
    "案内": r"案内|表示|標識|矢印|道順|行き方|道を示|道に迷",
    "休憩・座席": r"休憩|ベンチ|腰掛|椅子|座[れるり]|座席",
    "操作": r"操作|触[れっ]|自分で動|手で動|手で回",
    "説明": r"解説|説明|文字|読み[やにづ]|見出し",
    "設備の状態": r"故障|壊れ|破損|割れ|動かない|開閉|扉が重",
    "利用時間": r"時刻|営業時間|開館|閉館|休館|何時",
    "混雑": r"混雑|混み|行列|待ち時間",
    "清掃": r"清掃|掃除|汚れ|ごみ(?!箱)|ゴミ(?!箱)",
}
PLACE_PARTS = (r"入口|入り口|出口|入場口|退場口", r"本館|別館|新館|旧館|屋内|屋外|室内|室外",
               r"(?:地下)?[0-9一二三四五六七八九十]+階|[東西南北](?:口|棟)")
PLACE_ALIASES = {"入り口": "入口", "入場口": "入口", "退場口": "出口", "室外": "屋外", "室内": "屋内"}


def _topic_label(value):
    value = normal_label(value)
    for source, canonical in PLACE_ALIASES.items():
        value = value.replace(source, canonical)
    value = re.sub(r"案内板|案内表示|矢印(?:表示)?", "案内表示", value)
    return re.sub(r"(?:腰を(?:下ろ|おろ)せる)?(?:ベンチ|椅子|座席)|座れる場所|座る場所|腰掛け", "座席", value)


def _source_text(observation):
    return normalized("\n".join(item["quote"][:500] for item in observation["evidence"][:4]))


def _aspect(text):
    return {name for name, pattern in ASPECTS.items() if re.search(pattern, text)}


def _targets(observation):
    return {_topic_label(item["value"]) for item in observation.get("attributes", [])
            if item["name"] in ("target", "object", "subject", "facility_item") and isinstance(item.get("value"), str)}


def _place(observation):
    place = _topic_label(observation.get("location") or "")
    # "展示を見終えたところ" describes a moment. Use the place named in
    # the source quote for compatibility instead of opposing an explicit exit.
    if describes_time(place):
        return ""
    return re.sub(r"(?:の?(?:近く|付近|周辺|そば))$", "", place)


def _compatible_labels(left, right, generic):
    if left == right:
        return True
    shorter, longer = sorted((left, right), key=len)
    return shorter in generic and longer.endswith("の" + shorter)


def _compatible(left, right):
    if (left["category"], information_group(left)) != (right["category"], information_group(right)):
        return None
    if left["conversation_id"] == right["conversation_id"]:
        return None
    left_place, right_place = _place(left), _place(right)
    if left_place and right_place and not _compatible_labels(left_place, right_place, {"入口", "出口", "座席", "休憩所"}):
        return None
    left_targets, right_targets = _targets(left), _targets(right)
    if left_targets and right_targets and not any(_compatible_labels(a, b, {"案内表示", "座席"})
                                                  for a in left_targets for b in right_targets):
        return None
    a, b = _source_text(left), _source_text(right)
    for rule in PLACE_PARTS:
        first, second = ({PLACE_ALIASES.get(term, term) for term in re.findall(rule, text)} for text in (a, b))
        if first and second and first.isdisjoint(second):
            return None
    aspects = _aspect(a)
    if aspects != _aspect(b):
        return None
    a_terms, b_terms = set(tokens(a)), set(tokens(b))
    overlap = a_terms & b_terms
    if not aspects and (len(overlap) < 3 or len(overlap) / max(1, len(a_terms | b_terms)) < .15):
        return None
    # Generic text with no recognizable facet needs closer lexical and vector agreement.
    return (MIN_COSINE if aspects else .83), aspects


def _label(left, right, aspects):
    a, b = (_source_text(item) for item in (left, right))
    tokens = set(re.findall(r"出口|入口|ベンチ|エレベーター|模型|トイレ|受付|売店|広場|[東西南北](?:口|棟)", a))
    shared = sorted((word for word in tokens if word in b), key=lambda word: (-len(word), word))
    facet = next(iter(aspects)) if len(aspects) == 1 else left["category"]
    if shared and shared[0] not in facet:
        return f"{shared[0]}の{facet}"[:120]
    return facet[:120]


def _decision_observation(row):
    return {"id": row["id"], "summary": row["summary"][:360], "kind": row.get("kind", "other"), "category": row["category"],
            "location": row.get("location"), "quotes": [e["quote"][:300] for e in row["evidence"][:2]]}


@dataclass
class TopicMatch:
    score: float
    threshold: float
    aspects: set[str]
    topic: dict | None
    member_ids: list[str]
    example_ids: list[str]


class SemanticTopics:
    def __init__(self, store, encoder, judge=None):
        self.store = store
        self.encoder = encoder
        self.judge = judge if getattr(judge, "origin", None) == "llm" else None
        self.ops = None

    @classmethod
    def from_environment(cls, store, provider=None):
        setting = os.getenv("RDP_SEMANTIC_TOPICS", "false").strip().lower()
        if setting not in ("true", "false"):
            raise ValueError("RDP_SEMANTIC_TOPICSはtrueまたはfalseにしてください。")
        judge_setting = os.getenv("RDP_SEMANTIC_TOPIC_JUDGE", "embedding").strip().lower()
        if judge_setting not in ("embedding", "llm"):
            raise ValueError("RDP_SEMANTIC_TOPIC_JUDGEはembeddingまたはllmにしてください。")
        if setting == "true" and hasattr(store, "topic_embedding_due"):
            can_call = getattr(provider, "allowance", None) is not None and callable(getattr(provider, "assess_semantic_topic", None))
            return cls(store, OllamaEmbeddings.from_environment(), provider if judge_setting == "llm" and can_call else None)
        return None

    @staticmethod
    def _input(observation):
        if not eligible(observation) or not observation["evidence"] or information_group(observation) == "social":
            return None
        return "task: sentence similarity | query: " + normalized(observation["summary"][:480])

    def step(self):
        """Do one bounded round without holding a write transaction during model inference."""
        try:
            return self._step()
        except EmbeddingUnavailable:
            return 0

    def _step(self):
        identity = (INDEX_VERSION, *self.encoder.identity(), self.encoder.dimensions)
        vector_format = Struct(f"<{identity[-1]}f")
        inputs, drafts = [], []
        with self.store.connection() as conn:
            current_identity = self.store.topic_embedding_identity(conn)
            due = self.store.topic_embedding_due(conn, identity, 1 if self.judge else BATCH_SIZE)
            for row in due:
                candidate = self.store.get(conn, "candidate", row["id"])
                if self.ops:
                    row = {**row, "ops_conversation": candidate["conversation_id"]}
                schema = self.store.get(conn, "schema", row["schema_id"])
                messages = self.store.get(conn, "conversation", candidate["conversation_id"])["messages"]
                view = observation_view(candidate, schema, messages)
                view["evidence"] = supported_evidence(view["evidence"], messages)
                text = self._input(view)
                fingerprint = digest(text)
                blob = row["cached_embedding"] if row["cached_input_digest"] == fingerprint else None
                needs_encoding = text is not None and (blob is None or len(blob) != vector_format.size)
                drafts.append((row, fingerprint, blob, needs_encoding))
                if needs_encoding:
                    inputs.append(text)
        if not due and identity == current_identity:
            return 0
        vectors = []
        if inputs:
            with self.store.embedding_slot() as acquired:
                if not acquired:
                    return 0
                vectors = self.encoder.embed(inputs)
            if len(vectors) != len(inputs) or identity[1:3] != self.encoder.identity():
                return 0
            if any(len(vector) != identity[-1] or not math.isclose(math.hypot(*vector), 1, abs_tol=1e-4)
                   for vector in vectors):
                return 0
        encoded = iter(vectors)
        saved, rows_to_judge = [], []
        with self.store.transaction() as conn:
            actual_identity = self.store.topic_embedding_identity(conn)
            if actual_identity not in (current_identity, identity):
                return 0
            if identity != actual_identity:
                self.store.set_topic_embedding_identity(conn, identity)
            for row, fingerprint, blob, needs_encoding in drafts:
                if needs_encoding:
                    blob = vector_format.pack(*next(encoded))
                if self.store.save_topic_embedding(conn, row, identity, fingerprint, blob) and blob is not None:
                    saved.append(row)
            for row in saved:
                # The shared queue can still hold demo and archived observations.
                if self.judge and row["origin"] == self.judge.origin:
                    rows_to_judge.append(row)
                else:
                    self._link(conn, row, identity, vector_format)
        for row in rows_to_judge:
            from .telemetry import span
            with span("semantic.judge", sink=self.ops, facility=row.get("facility_id"),
                      subject=row.get("ops_conversation"), survey=row["survey_id"]):
                self._judge_link(row, identity, vector_format)
        return len(saved)

    def _ranked(self, conn, row, identity, vector_format, *, lexical_gates):
        if self.store.topic_embedding_identity(conn) != identity:
            return None
        neighbors = self.store.topic_embedding_neighbors(conn, row, identity, NEIGHBORS)
        if len(neighbors) < 2:
            return
        scope = {key: row[key] for key in ("survey_id", "schema_id", "origin")}
        themes = ThemeService(self.store)
        source = themes.snapshot(**scope, conn=conn)
        by_id = {item["id"]: {**item, "evidence": source["evidence_by_id"].get(item["id"], [])}
                 for item in source["observations"]}
        incoming = by_id.get(row["id"])
        if not incoming or incoming["revision"] != row["revision"] or not incoming["evidence"]:
            return
        catalog = themes.catalog(source)
        manual_members = {cid for override in source["overrides"] for field in ("added_ids", "excluded_ids") for cid in override.get(field, [])}
        modified_topics = {override["id"] for override in source["overrides"]}
        if modified_topics:
            manual_members.update(cid for item in themes.definitions(source) if item["id"] in modified_topics
                                  for cid in item["member_ids"])
        assigned = {cid: item for item in catalog for cid in item["member_ids"]}
        if row["id"] in assigned or row["id"] in manual_members:
            return
        vectors = {item["id"]: vector_format.unpack(item["embedding"]) for item in neighbors if item["id"] in by_id}
        current = vectors.get(row["id"])
        if current is None:
            return
        matches = {}

        def comparable(cid):
            other = by_id[cid]
            return (cid not in manual_members and other["evidence"] and
                    other["conversation_id"] != incoming["conversation_id"] and information_group(other) == information_group(incoming))

        for cid in vectors:
            if not comparable(cid):
                continue
            topic = assigned.get(cid)
            if topic and (topic["hidden"] or topic["manual_adjustment"] or EMBEDDING_METHOD not in topic["methods"]):
                continue
            key = topic["id"] if topic else cid
            if key in matches:
                continue
            member_ids = topic["member_ids"] if topic else [cid]
            if any(member not in vectors or not comparable(member) for member in member_ids):
                continue
            if lexical_gates:
                compatible = [_compatible(incoming, by_id[member]) for member in member_ids]
                if any(gate is None for gate in compatible):
                    continue
                threshold, aspects = _compatible(incoming, by_id[cid])
            else:
                threshold, aspects = DECISION_MIN_COSINE, set()
            scored = sorted((math.sumprod(current, vectors[member]), member) for member in member_ids)
            # The least similar members are the strongest check against chaining.
            matches[key] = TopicMatch(scored[0][0], threshold, aspects, topic, member_ids,
                                      [member for _, member in scored[:DECISION_EXAMPLES]])
        if not matches:
            return None
        return source, by_id, incoming, sorted(matches.items(), key=lambda item: (-item[1].score, item[0]))

    def _link(self, conn, row, identity, vector_format):
        prepared = self._ranked(conn, row, identity, vector_format, lexical_gates=True)
        if not prepared:
            return
        source, by_id, incoming, ranked = prepared
        key, match = ranked[0]
        if match.score < match.threshold or len(ranked) > 1 and match.score - ranked[1][1].score < MIN_MARGIN:
            return
        self._persist(conn, identity, source, by_id, incoming, key, match)

    @staticmethod
    def _decision_input(incoming, by_id, ranked):
        shortlist = [(key, match) for key, match in ranked[:DECISION_OPTIONS] if match.score >= match.threshold]
        payload = {"incoming": _decision_observation(incoming),
                   "options": [{"id": key, "observations": [_decision_observation(by_id[cid]) for cid in match.example_ids]}
                               for key, match in shortlist]}
        revisions = {incoming["id"]: incoming["revision"]}
        revisions.update({cid: by_id[cid]["revision"] for _, match in shortlist for cid in match.member_ids})
        return payload, revisions, dict(shortlist)

    def _judge_link(self, row, identity, vector_format):
        with self.store.transaction() as conn:
            prepared = self._ranked(conn, row, identity, vector_format, lexical_gates=False)
            if not prepared:
                return
            source, by_id, incoming, ranked = prepared
            key, best = ranked[0]
            # Identical explicit and corroborated observations are cheap to link.
            literal = _source_text(incoming)
            if (len(literal) >= 12 and best.score >= MIN_COSINE
                    and (len(ranked) == 1 or best.score - ranked[1][1].score >= MIN_MARGIN)
                    and all(literal == _source_text(by_id[cid]) and _compatible(incoming, by_id[cid])
                            for cid in best.member_ids)):
                best.aspects = _aspect(literal)
                self._persist(conn, identity, source, by_id, incoming, key, best)
                return
            payload, revisions, shortlist = self._decision_input(incoming, by_id, ranked)
            if not shortlist:
                return
            scope = source["scope"]
            assessment_id = "semantic_" + digest({**scope, "id": incoming["id"], "revision": incoming["revision"]})[:24]
            if self.store.get(conn, "theme_assessment", assessment_id):
                return
            fingerprint = digest({"identity": identity, "payload": payload, "revisions": revisions})
            attempt = {"id": assessment_id, **scope, "scope": scope, "state": "started",
                       "source_revisions": revisions, "input_fingerprint": fingerprint,
                       "prompt_version": SEMANTIC_TOPIC_VERSION, "updated_at": stamp()}
            # This persistent attempt prevents duplicate spend even when a process
            # exits after submitting an external request. A later observation has
            # its own opportunity to group without retrying the same revision.
            self.store.put(conn, "theme_assessment", attempt)

        try:
            decision = SemanticTopicDecision.model_validate(self.judge.assess_semantic_topic(payload))
            metadata = self.judge.task_metadata("semantic_group")
        except (ProviderError, ValidationError):
            decision, metadata = None, {}

        with self.store.transaction() as conn:
            state = "failed" if decision is None else decision.relation
            if decision and decision.relation == "same_issue":
                if decision.target_id not in shortlist:
                    state = "invalid_target"
                else:
                    current = self._ranked(conn, row, identity, vector_format, lexical_gates=False)
                    state = "stale"
                    if current:
                        source, by_id, incoming, ranked = current
                        payload, revisions, shortlist = self._decision_input(incoming, by_id, ranked)
                        if digest({"identity": identity, "payload": payload, "revisions": revisions}) == fingerprint:
                            state = "linked" if self._persist(conn, identity, source, by_id, incoming, decision.target_id,
                                                              shortlist[decision.target_id], decision=decision,
                                                              metadata=metadata) else "stale"
            self.store.put(conn, "theme_assessment", {**attempt, "state": state, "provider_info": metadata,
                                                     "updated_at": stamp()})
        from .telemetry import event
        event("semantic.commit", outcome="error" if state in ("invalid_target", "failed") else "ok" if state == "linked" else "held",
              route=state, candidates=len(shortlist))

    def _persist(self, conn, identity, source, by_id, incoming, key, match, *, decision=None, metadata=None):
        scope = source["scope"]
        anchor = min(incoming["id"], key) if not match.topic else None
        topic_id = match.topic["id"] if match.topic else "theme_" + digest({**scope, "embedding_anchor": anchor})[:24]
        previous = self.store.get(conn, "theme_relation", topic_id)
        # A stale relation behind this ID may still carry manual decisions.
        if self.store.get(conn, "theme_override", topic_id):
            return False
        if previous and previous.get("method") != EMBEDDING_METHOD:
            return False
        ids = [*match.member_ids, incoming["id"]]
        label = (previous or {}).get("label") or _label(incoming, by_id[match.member_ids[0]], match.aspects)
        if decision and not previous and not re.search(r"[\x00-\x1f]|https?://|同一(?:事故|事件|原因)|原因を特定|確認済み", decision.label):
            label = decision.label
        reason = "原文と照合した声の内容が近いため比較できます。場所・出来事・原因の一致を示すものではありません。"
        updated = {"id": topic_id, **scope, "scope": scope, "canonical_topic_id": topic_id,
                   "topic_type": information_group(incoming), "label": label,
                   "member_ids": ids, "source_revisions": {cid: by_id[cid]["revision"] for cid in ids},
                   "method": EMBEDDING_METHOD, "method_version": INDEX_VERSION, "model": identity[1], "embedding_identity": list(identity),
                   "minimum_cosine": round(match.score, 4), "reason": reason, "relation_status": "related",
                   "created_at": (previous or {}).get("created_at") or stamp(), "updated_at": stamp(),
                   "revision": (previous or {}).get("revision", 0) + 1, "input_fingerprint": source["fingerprint"]}
        if decision:
            updated["adjudication"] = {"model": metadata.get("model"), "reasoning_effort": metadata.get("reasoning_effort"),
                                       "prompt_version": SEMANTIC_TOPIC_VERSION}
        elif previous and "adjudication" in previous:
            updated["adjudication"] = previous["adjudication"]
        if previous:
            self.store.put(conn, "theme_relation_revision", {**previous, "id": topic_id + "_" + str(previous["revision"]), "relation_id": topic_id})
        self.store.put(conn, "theme_relation", updated)
        return True
