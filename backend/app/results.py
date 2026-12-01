"""Stored, evidence-linked staff digests; no model or paid work on page reads."""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, timedelta, timezone, date
import hashlib
import json
import re
from urllib.parse import urlencode

from .observations import observation_view, eligible, supported_evidence
from .information import is_information_request, is_social, information_type, inquiry_subject
from .themes import display_subject, LEGACY_PARK_PROFILE, theme_profile

JST = timezone(timedelta(hours=9))
VERSION = "saved-voices-v11"
VOICE_SECTIONS = ("positive", "concern", "inquiry", "other")


def voice_section(candidate):
    kind = information_type(candidate)
    if kind == "inquiry":
        return "inquiry"
    if kind in ("problem", "improvement_request") or candidate.get("sentiment") in ("negative", "mixed"):
        return "concern"
    if kind == "appreciation" or candidate.get("sentiment") == "positive":
        return "positive"
    return "other"


def overview_for(topics, counts):
    """Describe only the types present in the scoped, eligible observations."""
    groups = {section: [topic for topic in topics if topic["section"] == section] for section in VOICE_SECTIONS}
    totals = {section: sum(topic["opinions"] for topic in values) for section, values in groups.items()}
    parts = []
    for section, label in (("positive", "良かった体験"), ("concern", "困りごと・要望")):
        if not groups[section]:
            continue
        categories = list(dict.fromkeys(topic["category"] for topic in groups[section]))
        category = categories[0]
        if 0 < len(category) <= 20:
            parts.append(f"「{category}」{'など' if len(categories) > 1 else ''}の{label}")
        else:
            parts.append(label)
    if totals["inquiry"]:
        parts.append("施設案内への問い合わせ")
    if totals["other"]:
        parts.append("体験や状況についての声")
    if parts:
        text = "、".join(parts) + "が届いています。"
    elif counts["processing_pending"] or counts["processing_failed"] or counts["held"]:
        text = "まだ整理できていない声があります。"
    elif counts["open_conversations"]:
        text = "会話を保存しています。終了後に声のまとめへ反映します。"
    else:
        text = "この条件の声はまだ届いていません。"
    highlights = []
    for section in VOICE_SECTIONS:
        # Keep the full saved wording, including qualifiers. A candidate
        # without a usable quote cannot represent the evidence here.
        item = next((item for topic in groups[section] for item in topic["observations"]
                     if item["evidence"] and item["summary"].strip()), None)
        if item:
            highlights.append({"candidate_id": item["id"], "kind": section, "text": item["summary"]})
    return {"text": text, "counts": totals, "source": "saved_data", "highlights": highlights}


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _day(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(JST).date().isoformat()
    except (ValueError, TypeError, AttributeError):
        return None


def _date(value):
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("日付はYYYY-MM-DD形式で指定してください")
    return date.fromisoformat(value).isoformat()




class ResultsService:
    def __init__(self, store):
        self.store = store

    def refresh(self, survey_id):
        # The normal survey digest is refreshed by ingestion/review. Other scope
        # caches are fingerprint-validated on reads, never returned as fresh blindly.
        return self.summary(survey_id)

    def _fingerprint(self, conn, survey_id, schema_id, scope):
        first, last, origin = scope["date_from"], scope["date_to"], scope["origin"]
        profile = theme_profile(self.store.get(conn, "survey", survey_id) or {})
        def in_period(item):
            day = _day(item.get("created_at"))
            return not(first or last) or day is not None and (not first or day >= first) and (not last or day <= last)
        conversations = {c["id"]: c for c in self.store.select(conn, "conversation", survey_id=survey_id, schema_id=schema_id)
                         if c.get("origin", "unknown") == origin}
        candidates = [c for c in self.store.select(conn, "candidate", survey_id=survey_id, schema_id=schema_id)
                      if c.get("origin", "unknown") == origin and in_period(c)]
        jobs = [j for j in self.store.select(conn, "job", survey_id=survey_id, schema_id=schema_id)
                if j.get("conversation_id") in conversations and in_period(conversations[j["conversation_id"]])]
        return _hash({"version": VERSION, "theme_profile": profile, "scope": scope, "candidates": candidates,
                      "conversations": list(conversations.values()), "jobs": jobs})

    def summary(self, survey_id, date_from=None, date_to=None, origin=None, schema_id=None, _attempt=0):
        first, last = _date(date_from), _date(date_to)
        if first and last and first > last:
            raise ValueError("開始日は終了日以前にしてください")
        with self.store.snapshot() as conn:
            survey = self.store.get(conn, "survey", survey_id)
            if survey is None:
                raise ValueError("対象の調査が見つかりません")
            profile = theme_profile(survey)
            all_conversations = self.store.select(conn, "conversation", survey_id=survey_id, schema_id=schema_id)
            all_candidates = self.store.select(conn, "candidate", survey_id=survey_id, schema_id=schema_id)
            available = sorted({c.get("origin", "unknown") for c in all_conversations + all_candidates})
            selected_origin = origin or survey.get("data_origin") or (all_conversations[0].get("origin") if all_conversations else None) or (available[0] if available else "demo_fixture")
            if origin and available and origin not in available:
                # A valid empty dataset filter stays empty instead of borrowing
                # another source's result. UI can still offer available origins.
                selected_origin = origin
            scope = {"date_from": first, "date_to": last, "origin": selected_origin, "schema_id": schema_id,
                     "timezone": "Asia/Tokyo", "date_basis": "candidate.created_at / conversation.created_at",
                     "excluded_other_origins": sum(c.get("origin", "unknown") != selected_origin for c in all_candidates)}
            def in_period(item):
                day = _day(item.get("created_at"))
                return not(first or last) or day is not None and (not first or day >= first) and (not last or day <= last)
            conversations = {c["id"]: c for c in all_conversations if c.get("origin", "unknown") == selected_origin}
            raw_candidates = [c for c in all_candidates if c.get("origin", "unknown") == selected_origin and in_period(c)]
            schemas = {sid: self.store.get(conn, "schema", sid) for sid in {c["schema_id"] for c in raw_candidates}}
            candidates = [observation_view(c, schemas.get(c["schema_id"]), conversations.get(c["conversation_id"], {}).get("messages", [])) for c in raw_candidates]
            jobs = [j for j in self.store.select(conn, "job", survey_id=survey_id, schema_id=schema_id)
                    if j.get("conversation_id") in conversations and in_period(conversations[j["conversation_id"]])]
            fingerprint = _hash({"version": VERSION, "theme_profile": profile, "scope": scope, "candidates": raw_candidates,
                                 "conversations": list(conversations.values()), "jobs": jobs})
            cache_id = "summary_" + _hash({"survey": survey_id, "scope": scope})[:24]
            cached = self.store.get(conn, "summary", cache_id)
            if cached is not None and cached.get("fingerprint") == fingerprint:
                return cached

        selected = [c for c in candidates if eligible(c)]
        submitted = [c for c in conversations.values() if in_period(c) and any(m.get("role") == "user" and m.get("text", "").strip() for m in c.get("messages", []))]
        counts = {
            "conversations": len(submitted), "represented_conversations": len({c["conversation_id"] for c in selected}),
            "opinions": len(candidates), "included": len(selected),
            "inquiries": sum(is_information_request(c) for c in selected),
            "voices": sum(not is_information_request(c) and not is_social(c) for c in selected),
            "social": sum(is_social(c) for c in candidates),
            "information_types": dict(Counter(information_type(c) for c in selected)),
            "held": sum(c.get("aggregation_status") == "held" or c.get("status") == "on_hold" for c in candidates),
            "excluded": sum(c.get("aggregation_status") == "excluded" or c.get("status") == "rejected" for c in candidates),
            "unreviewed": sum(c.get("human_review") in ("unreviewed", "legacy_recorded") for c in selected),
            "processing_pending": len({j["conversation_id"] for j in jobs if j.get("state") in ("queued", "running")}),
            "processing_failed": len({j["conversation_id"] for j in jobs if j.get("state") == "failed"}),
            "open_conversations": sum(c.get("status") == "active" for c in submitted),
        }
        def references(candidate):
            messages = conversations.get(candidate["conversation_id"], {}).get("messages", [])
            return [{"candidate_id": candidate["id"], "conversation_id": candidate["conversation_id"],
                     "message_id": e["message_id"], "quote": e["quote"], "revision": candidate.get("revision", 1)}
                    for e in supported_evidence(candidate.get("evidence", []), messages)]
        references_by_id = {c["id"]: references(c) for c in candidates}
        buckets = defaultdict(list)
        for c in selected:
            # A topic is a labelled collection, not a claim that events or causes
            # are identical. Distinct subjects in the same category stay separate.
            target = next((a.get("raw_text") for a in c.get("attributes", []) if a.get("name") in ("target", "object", "subject")), None)
            section = voice_section(c)
            inquiry = None
            if section == "inquiry":
                supported = {**c, "evidence": references_by_id[c["id"]]}
                if profile == LEGACY_PARK_PROFILE:
                    inquiry = inquiry_subject(supported)
                else:
                    # Keep the exact source question distinct in a generic survey.
                    inquiry = " ".join(item["quote"] for item in supported["evidence"]) or c["summary"]
            key = (c["schema_id"], c["item_id"], "施設案内への問い合わせ" if inquiry else c["category"],
                   (c.get("location_label") or c.get("location") or "").strip() or None,
                   c.get("sentiment", "neutral"), None if inquiry else target, inquiry, section)
            buckets[key].append(c)
        topics = []
        for key, items in buckets.items():
            schema, item_id, category, location, sentiment, target, inquiry, section = key
            label = inquiry or " × ".join(str(x) for x in (category, location, target) if x)
            refs = [r for c in items for r in references_by_id[c["id"]]]
            topic_id = "topic_" + _hash({"survey": survey_id, "origin": selected_origin, "key": key})[:20]
            topics.append({"id": topic_id, "label": label, "category": category, "location": location, "sentiment": sentiment, "section": section,
                           "schema_id": schema, "item_id": item_id, "opinions": len(items),
                           "conversations": len({c["conversation_id"] for c in items}),
                           "candidate_ids": [c["id"] for c in items], "representative_quotes": refs[:3],
                           "source_categories": list(dict.fromkeys(c["category"] for c in items)),
                           "summary": f"{label}に関する声が{len(items)}件、{len({c['conversation_id'] for c in items})}会話から届いています。",
                           "observations": [{"id": c["id"], "summary": c["summary"], "kind": c.get("kind", "context"), "category": c["category"],
                                             "schema_id": schema, "display_subject": display_subject(
                                                 {**c, "evidence": references_by_id[c["id"]]}, profile),
                                             "conversation_id": c["conversation_id"], "location": c.get("location_label") or c.get("location"),
                                             "attributes": c.get("attributes", []), "uncertainty": c.get("uncertainty", []),
                                             "aggregation_status": c.get("aggregation_status"), "human_review": c.get("human_review"),
                                             "information_type": information_type(c), "sentiment": c.get("sentiment", "neutral"),
                                             "revision": c.get("revision", 1), "evidence": references_by_id[c["id"]],
                                             "review_url": "/admin/review?" + urlencode({"survey_id": survey_id, "candidate_id": c["id"]})} for c in items]})
        topics.sort(key=lambda t: (-t["conversations"], -t["opinions"], t["label"], t["id"]))
        inquiries = [topic for topic in topics if topic["section"] == "inquiry"]
        positive = [topic for topic in topics if topic["section"] == "positive"]
        concerns = [topic for topic in topics if topic["section"] == "concern"]
        exceptions = [{"candidate_id": c["id"], "summary": c["summary"], "reasons": c.get("review_reasons", []),
                       "aggregation_status": c.get("aggregation_status"), "evidence": references_by_id[c["id"]],
                       "review_url": "/admin/review?" + urlencode({"survey_id": survey_id, "candidate_id": c["id"]})}
                      for c in candidates if c.get("review_reasons") and c.get("status") != "rejected"]
        exceptions.sort(key=lambda e: (not any(r["code"] == "critical_report" for r in e["reasons"]), e["candidate_id"]))
        overview = overview_for(topics, counts)
        stamp = datetime.now(timezone.utc).isoformat()
        result = {"id": cache_id, "survey_id": survey_id, "scope": scope, "available_origins": available,
                  "version": (cached or {}).get("version", 0) + 1, "fingerprint": fingerprint, "generated_at": stamp,
                  "origin": "deterministic_saved_data", "generator_version": VERSION,
                  "state": "partial" if counts["processing_pending"] or counts["processing_failed"] else "current",
                  "headline": overview["text"], "overview": overview, "counts": counts, "topics": topics, "positive_topics": positive, "concern_topics": concerns,
                  "inquiry_topics": inquiries, "inquiry_counts": {"opinions": counts["inquiries"], "conversations": len({c["conversation_id"] for c in selected if is_information_request(c)}), "topics": len(inquiries)},
                  "exceptions": exceptions, "sources": [{"candidate_id": c["id"], "revision": c.get("revision", 1), "schema_id": c["schema_id"]} for c in selected],
                  "claims": [{"text": t["summary"], "candidate_ids": t["candidate_ids"], "evidence": t["representative_quotes"]} for t in topics],
                  "notes": ["保存された申告の整理であり、現地の事実確認・職員承認を意味しません。", "件数は会話・意見であり、人数や地域全体の支持率ではありません。", "話題は同じ出来事・原因だと断定せず、調査・版・対象・場所・評価で分けています。"]}
        changed = False
        with self.store.transaction() as conn:
            # Use the one cache entity as a versioned current projection. Raw AI,
            # source and review documents remain canonical and untouched.
            if self._fingerprint(conn, survey_id, schema_id, scope) != fingerprint:
                changed = True
            else:
                current = self.store.get(conn, "summary", cache_id)
                if current and current.get("fingerprint") == fingerprint:
                    return current
                if current:
                    result["version"] = current.get("version", 0) + 1
                    previous_id = f"{cache_id}_v{current.get('version', 1)}"
                    if not self.store.get(conn, "summary_revision", previous_id):
                        self.store.put(conn, "summary_revision", {**current, "id": previous_id, "summary_id": cache_id})
                revision_id = f"{cache_id}_v{result['version']}"
                self.store.put(conn, "summary_revision", {**result, "id": revision_id, "summary_id": cache_id})
                self.store.put(conn, "summary", result)
        if changed:
            if _attempt < 2:
                return self.summary(survey_id, date_from, date_to, origin, schema_id, _attempt + 1)
            # Continuous edits must not let a stale claim appear current. Let the
            # next poll retry; this path neither stores nor returns old evidence.
            updating = "声の変更を反映しています。少し待って再表示してください。"
            result.update(state="updating", headline=updating,
                          overview={"text": updating, "counts": {}, "source": "saved_data"},
                          topics=[], positive_topics=[], concern_topics=[], inquiry_topics=[],
                          inquiry_counts={"opinions": 0, "conversations": 0, "topics": 0}, exceptions=[], sources=[], claims=[])
        return deepcopy(result)
