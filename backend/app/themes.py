"""A saved layer of related subjects; never an inference of shared events or causes."""
from __future__ import annotations

from collections import defaultdict
from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Literal
import unicodedata
from urllib.parse import urlencode

from pydantic import Field, model_validator
from .models import StrictModel
from .observations import observation_view, eligible, supported_evidence

VERSION = "related-subjects-v4"
PROJECTION_VERSION = "facility-scoped-v3"
LEGACY_PARK_PROFILE = "legacy_park"
LEGACY_METHOD = "controlled_semantic_rules"
EMBEDDING_METHOD = "embedding_related_subjects"
MANUAL_MERGE = "human_merge"
LEGACY_PARK_RULES = (
    ("wayfinding", "道順・案内の分かりやすさ", "道案内",
     r"案内板|案内表示|標識|道順|行き方|道に迷|道[がはも](?:分|わ)か|分かれ道.{0,24}(?:進む|方向|向き|迷|手[掛が]かり)"),
    ("reception", "案内所の対応・説明", "案内所の対応・説明",
     r"案内所(?:での|で受けた|で|の)(?:方の|職員の|スタッフの)?(?:説明|対応|案内|接客)"),
    ("rest", "休憩場所・座れる場所", "休憩場所",
     r"休憩でき|休め[るたな]|座[れり]|座る場所|"
     r"(?:ベンチ|休憩所|休憩場所|休憩スペース|休憩設備)[がはをも](?:少な|多|壊|足り|ある|ない|増や|設置|使|あ[っり]|なかっ|見つ|探|利用|ほし|欲し)"),
    ("cleaning", "清掃・落ちているごみ", "清掃",
     r"(?:ゴミ|ごみ)(?!箱)|清掃|掃除|汚れ|汚い|ペットボトル[^。!?！？]{0,24}(?:落ち|捨て)|落ちていたペットボトル"),
    ("scenery", "景色・眺めの体験", "景観", r"景色|景観|眺め|夕日"),
    ("noise", "周囲の音・騒音", "騒音", r"車の音|騒音|うるさ|交通の音"),
)
LOCATIVE_MENTION = re.compile(
    r"(?:ベンチ|案内板|案内表示|標識|ゴミ箱|ごみ箱|休憩所|休憩場所|休憩スペース)(?:の)?"
    r"(?:近く|付近|周辺|そば|脇|前|横|裏|隣|辺り)(?:に|で|の|は|が)"
)


def theme_profile(survey):
    """Topic rules are explicitly selected per survey, never inferred from words or categories."""
    return LEGACY_PARK_PROFILE if survey.get("theme_profile") == LEGACY_PARK_PROFILE else None


def display_subject(candidate, profile):
    """Suggest one subject from current evidence only for the park profile."""
    if profile != LEGACY_PARK_PROFILE:
        return None
    if information_group(candidate) == "experience" and any(
        entry.get("before", {}).get("category") != entry.get("after", {}).get("category")
        for entry in candidate.get("history", [])
        if isinstance(entry, dict) and "category" in entry.get("before", {}) and "category" in entry.get("after", {})
    ):
        return None
    text = unicodedata.normalize("NFKC", "\n".join(item["quote"] for item in candidate.get("evidence", [])))
    text = LOCATIVE_MENTION.sub(" ", text)
    matched = [(rule, display) for rule, _, display, pattern in LEGACY_PARK_RULES if re.search(pattern, text)]
    if len(matched) != 1:
        return None
    rule, display = matched[0]
    return {"key": rule, "label": display}


def stamp():
    return datetime.now(timezone.utc).isoformat()


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def normal_label(value):
    return re.sub(r"[\s・、。:：/／]+", "", unicodedata.normalize("NFKC", str(value))).casefold()


def information_group(candidate):
    from .information import information_type
    kind = information_type(candidate)
    return "social" if kind == "social" else "inquiry" if kind == "inquiry" else "experience"


def canonical_id(item_id, aliases):
    seen = set()
    while item_id in aliases:
        if item_id in seen:
            return None
        seen.add(item_id)
        item_id = aliases[item_id]
    return item_id


class ThemeScope(StrictModel):
    survey_id: str = Field(min_length=1, max_length=128)
    origin: str = Field(min_length=1, max_length=64)
    schema_id: str | None = Field(default=None, min_length=1, max_length=128)


class ThemeUpdate(StrictModel):
    expected_revision: int = Field(ge=1)
    label: str | None = Field(default=None, min_length=1, max_length=120)
    excluded_ids: list[str] | None = Field(default=None, max_length=200)
    added_ids: list[str] | None = Field(default=None, max_length=200)
    hidden: bool | None = None
    scope: ThemeScope | None = None
    note: str = Field(default="", max_length=2000)


class ThemeAdjustment(ThemeScope):
    operation: Literal["move", "merge"]
    expected_version: int = Field(ge=1)
    source_topic_id: str | None = Field(default=None, min_length=1, max_length=128)
    target_topic_id: str = Field(min_length=1, max_length=128)
    candidate_id: str | None = Field(default=None, min_length=1, max_length=128)
    expected_candidate_revision: int | None = Field(default=None, ge=1)
    note: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def check_operation(self):
        if self.source_topic_id == self.target_topic_id:
            raise ValueError("別の話題を選んでください")
        if self.operation == "move" and (self.candidate_id is None or self.expected_candidate_revision is None):
            raise ValueError("移動する声と版を指定してください")
        if self.operation == "merge" and (self.source_topic_id is None or self.candidate_id is not None
                                          or self.expected_candidate_revision is not None):
            raise ValueError("統合する二つの話題を指定してください")
        return self


class ThemeService:
    def __init__(self, store):
        self.store = store

    @staticmethod
    def _cache_id(scope):
        return "themes_" + digest(scope)[:24]

    def _saved_legacy_memberships(self, conn, scope):
        """Retain existing rule IDs and exact observation versions without reapplying the rules."""
        collections = [scope]
        if scope["schema_id"]:
            collections.append({**scope, "schema_id": None})
        members = defaultdict(dict)
        for collection in collections:
            cache_id = self._cache_id(collection)
            archive = self.store.get(conn, "theme_cache_migration", cache_id + "_" + PROJECTION_VERSION)
            previous = archive.get("previous_projection") if archive else self.store.get(conn, "themes", cache_id)
            if not previous or previous.get("projection_version") == PROJECTION_VERSION:
                continue
            for item in previous.get("themes", []):
                if item.get("method") != LEGACY_METHOD:
                    continue
                for member in item.get("membership", []):
                    if LEGACY_METHOD in member.get("methods", []):
                        members[item["id"]].setdefault(member["observation_id"], member["revision"])
                if "membership" not in item:
                    for observation in item.get("observations", []):
                        if observation["id"] not in item.get("added_ids", []):
                            members[item["id"]].setdefault(observation["id"], observation["revision"])
        return dict(members)

    def snapshot(self, survey_id, origin=None, schema_id=None, *, conn=None):
        from .service import ServiceError
        with (self.store.snapshot() if conn is None else nullcontext(conn)) as conn:
            survey = self.store.get(conn, "survey", survey_id)
            if survey is None:
                raise ServiceError(404, "対象の調査が見つかりません")
            if schema_id:
                schema = self.store.get(conn, "schema", schema_id)
                if not schema or schema["survey_id"] != survey_id:
                    raise ServiceError(422, "この調査の設定版を選んでください")
            raw = self.store.select(conn, "candidate", survey_id=survey_id, schema_id=schema_id)
            available = sorted({c.get("origin", "unknown") for c in raw})
            selected = origin or (available[0] if available else "demo_fixture")
            scope = {"survey_id": survey_id, "origin": selected, "schema_id": schema_id}
            profile = theme_profile(survey)
            legacy_memberships = {} if profile else self._saved_legacy_memberships(conn, scope)
            raw = [c for c in raw if c.get("origin", "unknown") == selected]
            conversations = {c["id"]: c for c in self.store.select(conn, "conversation", survey_id=survey_id, schema_id=schema_id)}
            schemas = {sid: self.store.get(conn, "schema", sid) for sid in {c["schema_id"] for c in raw}}
            observations = [observation_view(c, schemas.get(c["schema_id"]), conversations.get(c["conversation_id"], {}).get("messages", [])) for c in raw]
            observations = [{key: value for key, value in c.items() if key not in ("checked_field_sources", "field_evidence_issues")}
                            for c in observations if eligible(c) and information_group(c) != "social"]
            overrides = self.store.select(conn, "theme_override", survey_id=survey_id)
            relations = self.store.select(conn, "theme_relation", survey_id=survey_id)
            aliases = self.store.select(conn, "theme_alias", survey_id=survey_id)
            embedding_identity = (self.store.topic_embedding_identity(conn) if hasattr(self.store, "topic_embedding_identity")
                                  and any(item.get("method") == EMBEDDING_METHOD for item in relations) else None)
        relations = [r for r in relations if r.get("scope", {}).get("origin") == selected
                     and (not schema_id or r.get("schema_id") == schema_id)]
        aliases = [r for r in aliases if r.get("scope", {}).get("origin") == selected
                   and (not schema_id or r.get("schema_id") == schema_id)]
        had_embedding_topics = any(item.get("method") == EMBEDDING_METHOD for item in relations)
        manually_adjusted_topics = {item["id"] for item in overrides} | {
            value for item in aliases if item.get("method") == MANUAL_MERGE for value in (item["id"], item["canonical_topic_id"])
        }
        relations = [item for item in relations if item.get("method") != EMBEDDING_METHOD or item["id"] in manually_adjusted_topics
                     or tuple(item.get("embedding_identity", ())) == embedding_identity]
        scoped_ids = {r["id"] for r in relations} | {r["id"] for r in aliases} | {r["canonical_topic_id"] for r in aliases}
        for candidate in observations:
            scoped_ids.update(self._rule_id(scope, candidate["schema_id"], rule, information_group(candidate))
                              for rule, _, _, _ in LEGACY_PARK_RULES)
        overrides = [item for item in overrides if item["id"] in scoped_ids]
        evidence_by_id = {item["id"]: supported_evidence(item.get("evidence", []), conversations.get(item["conversation_id"], {}).get("messages", []))
                          for item in observations}
        fingerprint = digest({"version": VERSION, "projection_version": PROJECTION_VERSION, "theme_profile": profile,
                              "legacy_memberships": legacy_memberships, "scope": scope, "observations": observations,
                              "overrides": overrides, "relations": relations, "aliases": aliases, "evidence_by_id": evidence_by_id})
        return {"scope": scope, "survey": survey, "observations": observations, "overrides": overrides, "evidence_by_id": evidence_by_id,
                "theme_profile": profile, "legacy_memberships": legacy_memberships,
                "relations": relations, "aliases": aliases, "fingerprint": fingerprint,
                "has_embedding_topics": had_embedding_topics,
                "stored_observation_fields": {item["id"]: sorted(item) for item in raw},
                "id": self._cache_id(scope)}

    @staticmethod
    def _rule_id(scope, schema, rule, topic_type="experience"):
        identity = {**scope, "schema_id": schema, "rule": rule}
        if topic_type != "experience":
            identity["topic_type"] = topic_type
        return "theme_" + digest(identity)[:24]

    def definitions(self, source):
        """Canonical subjects plus persisted model links; no inference on reads."""
        observations = {c["id"]: c for c in source["observations"]}
        buckets = defaultdict(list)
        evidence_by_id = source["evidence_by_id"]
        profile = source["theme_profile"]
        subjects = {cid: display_subject({**item, "evidence": evidence_by_id.get(cid, [])}, profile)
                    for cid, item in observations.items()}
        labels = {rule: label for rule, label, _, _ in LEGACY_PARK_RULES}
        scopes = {(c["schema_id"], information_group(c)) for c in observations.values() if "schema_id" in c}
        rule_definitions = {self._rule_id(source["scope"], schema, rule, group): (schema, rule, label, group)
                            for schema, group in sorted(scopes) for rule, label in labels.items()}
        for candidate in observations.values():
            subject = subjects[candidate["id"]]
            if subject:
                item_id = self._rule_id(source["scope"], candidate["schema_id"], subject["key"], information_group(candidate))
                buckets[item_id].append(candidate["id"])
        for item_id, members in source["legacy_memberships"].items():
            if item_id not in rule_definitions:
                continue
            schema, _, _, group = rule_definitions[item_id]
            buckets[item_id] = [cid for cid, revision in members.items()
                                if cid in observations and evidence_by_id.get(cid)
                                and observations[cid]["revision"] == revision
                                and observations[cid]["schema_id"] == schema and information_group(observations[cid]) == group]
        for item in source["overrides"]:
            if item["id"] in rule_definitions:
                buckets.setdefault(item["id"], [])
        definitions = {}
        rule_reason = ("原文に表れた主題で比較します。" if profile else "保存済みの話題との対応を引き継いでいます。")
        for item_id, ids in buckets.items():
            schema, _, label, topic_type = rule_definitions[item_id]
            definitions[item_id] = {"id": item_id, "label": label, "schema_id": schema, "topic_type": topic_type,
                "member_ids": ids, "rule_member_ids": ids, "method": LEGACY_METHOD, "methods": [LEGACY_METHOD],
                "model": None, "method_version": VERSION, "relatedness": "related", "model_assessed_ids": [], "links": {},
                "reason": rule_reason + "場所・出来事・原因の一致を判定したものではありません。"}
        aliases = {a["id"]: a["canonical_topic_id"] for a in source["aliases"] if a.get("method") != MANUAL_MERGE}
        manual_aliases = {a["id"]: a["canonical_topic_id"] for a in source["aliases"] if a.get("method") == MANUAL_MERGE}
        overridden = {item["id"] for item in source["overrides"]}
        for relation in source["relations"]:
            topic_type = relation.get("topic_type")
            ids = [cid for cid in relation["member_ids"] if cid in observations
                   and observations[cid]["revision"] == relation["source_revisions"].get(cid)
                   and (not topic_type or information_group(observations[cid]) == topic_type)]
            target = canonical_id(relation["id"], aliases)
            if target is None:
                continue
            if relation.get("method") == EMBEDDING_METHOD and len(ids) < 2 and target not in overridden:
                continue
            if target in rule_definitions:
                _, rule, _, _ = rule_definitions[target]
                ids = [cid for cid in ids if not subjects[cid] or subjects[cid]["key"] == rule]
                if not ids:
                    continue
            groups = {information_group(observations[cid]) for cid in ids}
            if not groups and target in overridden and relation.get("topic_type"):
                groups.add(relation["topic_type"])
            if len(groups) != 1:
                continue
            item = definitions.get(target)
            if item and (item["schema_id"] != relation["schema_id"] or item["topic_type"] not in groups):
                continue
            if item is None:
                item = definitions[target] = {key: deepcopy(relation[key]) for key in ("label", "schema_id", "method", "model", "method_version", "reason")}
                item.update(id=target, topic_type=next(iter(groups)), member_ids=[], methods=[], model_assessed_ids=[], links={},
                            relatedness=relation.get("relation_status", "related"))
            item["member_ids"] = list(dict.fromkeys(item["member_ids"] + ids))
            item["methods"] = list(dict.fromkeys(item["methods"] + [relation["method"]]))
            item["model_assessed_ids"] = list(dict.fromkeys(item["model_assessed_ids"] + ids))
            for cid in ids:
                item["links"][cid] = {"relation_status": relation.get("relation_status", "related"),
                    "model": relation.get("model"), "prompt_version": relation.get("method_version"), "reason": relation["reason"],
                    **({"method": EMBEDDING_METHOD} if relation.get("method") == EMBEDDING_METHOD else {})}
        # Fold explicit staff merges after building each original subject,
        # including rule-backed subjects. Their saved records remain untouched.
        for item_id in manual_aliases:
            item = definitions.get(item_id)
            target = definitions.get(canonical_id(item_id, manual_aliases))
            if not item or not target or item is target:
                continue
            if (item["schema_id"], item["topic_type"]) != (target["schema_id"], target["topic_type"]):
                continue
            for field in ("member_ids", "methods", "model_assessed_ids", "rule_member_ids"):
                target[field] = list(dict.fromkeys(target.get(field, []) + item.get(field, [])))
            for cid, link in item["links"].items():
                target["links"].setdefault(cid, link)
            del definitions[item_id]
        for item in definitions.values():
            if any(link["relation_status"] == "possible" for link in item["links"].values()):
                item["relatedness"] = "possible"
        return list(definitions.values())

    @staticmethod
    def effective_overrides(source):
        overrides = {item["id"]: deepcopy(item) for item in source["overrides"]}
        aliases = {item["id"]: item["canonical_topic_id"] for item in source.get("aliases", [])}
        for alias in source.get("aliases", []):
            old = overrides.get(alias["id"])
            if not old:
                continue
            target = canonical_id(alias["id"], aliases)
            if target is None:
                continue
            current = overrides.setdefault(target, {"id": target})
            if alias["id"] in current.get("inherited_override_ids", []):
                continue
            for key in ("excluded_ids", "added_ids"):
                current[key] = list(dict.fromkeys(current.get(key, []) + old.get(key, [])))
            if old.get("label") and not current.get("label"):
                current["label"] = old["label"]
        return overrides

    def catalog(self, source):
        """Small context for matching to existing IDs, including human decisions."""
        overrides = self.effective_overrides(source)
        observations = {item["id"]: item for item in source["observations"]}
        result = []
        for item in self.definitions(source):
            override = overrides.get(item["id"], {})
            ids = self._member_ids(item, override, observations)
            if override.get("hidden"):
                ids = []
            result.append({"id": item["id"], "schema_id": item["schema_id"], "label": override.get("label") or item["label"],
                "original_label": item["label"], "member_ids": ids, "topic_type": item["topic_type"],
                "excluded_ids": override.get("excluded_ids", []), "added_ids": override.get("added_ids", []),
                "manual_adjustment": bool(override), "methods": item["methods"], "hidden": bool(override.get("hidden"))})
        return result

    @staticmethod
    def _member_ids(item, override, observations):
        ids = dict.fromkeys(item["member_ids"] + override.get("added_ids", []))
        excluded = set(override.get("excluded_ids", []))
        return [cid for cid in ids if cid not in excluded and cid in observations
                and observations[cid]["schema_id"] == item["schema_id"]
                and information_group(observations[cid]) == item["topic_type"]]

    def refresh(self, survey_id, origin=None, schema_id=None, _attempt=0, *, conn=None):
        source = self.snapshot(survey_id, origin, schema_id, conn=conn)
        with (self.store.connection() if conn is None else nullcontext(conn)) as read:
            previous = self.store.get(read, "themes", source["id"])
        if previous and previous["fingerprint"] == source["fingerprint"]:
            return previous
        observations = {c["id"]: c for c in source["observations"]}
        definitions = self.definitions(source)
        overrides = self.effective_overrides(source)
        themes = []
        aliases = {alias["id"]: alias["canonical_topic_id"] for alias in source["aliases"]}
        revision = (previous or {}).get("version", 0) + 1
        for item in definitions:
            override = overrides.get(item["id"], {})
            ids = self._member_ids(item, override, observations)
            hidden = bool(override.get("hidden"))
            if not ids and not override.get("excluded_ids") and not hidden:
                continue
            if hidden:
                ids = []
            if override.get("label"):
                item["label"] = override["label"]
            members = [observations[cid] for cid in ids]
            old = next((t for t in (previous or {}).get("themes", []) if t["id"] == item["id"]), {})
            old_revisions = {m["observation_id"]: m["revision"] for m in old.get("membership", [])}
            membership = []
            for member in members:
                member_id = member["id"]
                link = item["links"].get(member_id)
                methods = [LEGACY_METHOD] if member_id in item.get("rule_member_ids", []) else []
                if link:
                    methods.append(link.get("method", "model_related_subjects"))
                if member_id in override.get("added_ids", []):
                    methods = ["human_adjustment"]
                relation = {key: value for key, value in link.items() if key != "method"} if link else {
                    "relation_status": "related", "model": None, "prompt_version": None, "reason": item["reason"],
                }
                membership.append({"observation_id": member_id, "revision": member["revision"], "methods": methods, **relation})
            locations = list(dict.fromkeys(c.get("location_label") or c.get("location") or "場所不明" for c in members))
            categories = list(dict.fromkeys(c["category"] for c in members))
            sentiments = list(dict.fromkeys(c.get("sentiment", "neutral") for c in members))
            public_item = {key: value for key, value in item.items() if key not in ("links", "rule_member_ids")}
            themes.append({**public_item, "member_ids": ids, "membership": membership, "revision": revision, "manual_adjustment": bool(override),
                "hidden": hidden, "aliases": [alias for alias in aliases if canonical_id(alias, aliases) == item["id"]],
                "comparison": {"commonality": "同じ話題に関係する声です。別々の体験として比較します。",
                    "differences": (["場所・対象の違いを保持しています。"] if len(locations) > 1 else []) + (["異なる評価が含まれています。"] if len(sentiments) > 1 else []),
                    "locations": locations, "categories": categories, "sentiments": sentiments,
                    "uncertainty": list(dict.fromkeys(u for c in members for u in c.get("uncertainty", [])))},
                "update": {"added_ids": [cid for cid in ids if cid not in old.get("member_ids", [])],
                    "removed_ids": [cid for cid in old.get("member_ids", []) if cid not in ids],
                    "changed_ids": [c["id"] for c in members if c["id"] in old_revisions and old_revisions[c["id"]] != c["revision"]]},
                "excluded_ids": override.get("excluded_ids", []), "added_ids": override.get("added_ids", []),
                "all_member_ids": item["member_ids"],
                "excluded_observations": [{"id": cid, "summary": observations[cid]["summary"], "evidence": observations[cid]["evidence"]}
                                          for cid in override.get("excluded_ids", []) if cid in observations],
                "conversations": len({c["conversation_id"] for c in members}), "opinions": len(members),
                "observations": [{"id": c["id"], "revision": c["revision"], "summary": c["summary"], "location": c.get("location"),
                    "category": c["category"], "evidence": c["evidence"], "review_url": "/admin/review?" + urlencode({"survey_id": survey_id, "candidate_id": c["id"]})} for c in members]})
        result = {"id": source["id"], "scope": source["scope"], "version": revision, "fingerprint": source["fingerprint"],
                  "generator_version": VERSION, "projection_version": PROJECTION_VERSION, "theme_profile": source["theme_profile"],
                  "state": "current", "generated_at": stamp(), "themes": themes}
        with (self.store.transaction() if conn is None else nullcontext(conn)) as write:
            # Serialize publication against source writes, then recheck the input.
            if conn is None and self.snapshot(survey_id, origin, schema_id, conn=write)["fingerprint"] != source["fingerprint"]:
                changed = True
            else:
                if previous and (previous.get("generator_version") != VERSION
                                 or previous.get("projection_version") != PROJECTION_VERSION):
                    projection_changed = previous.get("projection_version") != PROJECTION_VERSION
                    migration_id = source["id"] + "_" + (PROJECTION_VERSION if projection_changed else VERSION)
                    if not self.store.get(write, "theme_cache_migration", migration_id):
                        self.store.put(write, "theme_cache_migration", {"id": migration_id, "survey_id": survey_id,
                            "scope": source["scope"], "from_generator": previous.get("generator_version", "related-subjects-v1"),
                            "to_generator": VERSION, "previous_fingerprint": previous["fingerprint"],
                            "current_fingerprint": source["fingerprint"], "created_at": stamp(), "model_calls": 0,
                            "previous_projection": previous,
                            "note": ("従来の話題表示を保管し、施設別の適用条件へ切替。" if projection_changed
                                     else "従来の話題表示を保管し、情報種別が異なる話題の区別を反映。")})
                    result["cache_migration_id"] = migration_id
                elif previous and previous.get("cache_migration_id"):
                    result["cache_migration_id"] = previous["cache_migration_id"]
                self.store.put(write, "themes", result)
                changed = False
        if changed:
            if _attempt < 2:
                return self.refresh(survey_id, origin, schema_id, _attempt+1)
            return {**result, "state": "stale", "themes": []}
        return result

    def view(self, survey_id, origin=None, schema_id=None):
        source = self.snapshot(survey_id, origin, schema_id)
        with self.store.connection() as conn:
            cached = self.store.get(conn, "themes", source["id"])
        if cached and cached["fingerprint"] == source["fingerprint"]:
            return cached
        if source["has_embedding_topics"] or source["overrides"] or cached and (cached.get("generator_version") != VERSION
                                               or cached.get("projection_version") != PROJECTION_VERSION
                                               or cached.get("theme_profile") != source["theme_profile"]):
            # One deterministic cache upgrade; saved model decisions and raw
            # observations remain untouched, and no model is invoked on reads.
            return self.refresh(survey_id, origin, schema_id)
        return {"scope": source["scope"], "version": (cached or {}).get("version", 0),
                "fingerprint": source["fingerprint"], "state": "stale" if cached else "not_prepared", "themes": []}

    @staticmethod
    def _excluded_by_move(override, candidate_id, related_topic_id):
        for edit in reversed(override.get("history", [])):
            was_excluded = candidate_id in (edit.get("before", {}).get("excluded_ids") or [])
            is_excluded = candidate_id in (edit.get("after", {}).get("excluded_ids") or [])
            if "excluded_ids" in edit.get("after", {}) and was_excluded != is_excluded:
                return is_excluded and edit.get("operation") == "move" and edit.get("related_topic_id") == related_topic_id
        return False

    def _write_override(self, conn, theme_id, survey_id, changes, *, actor, operation, note, related_topic_id=None):
        previous = self.store.get(conn, "theme_override", theme_id) or {"id": theme_id, "survey_id": survey_id, "history": []}
        if all(previous.get(key) == value for key, value in changes.items()):
            return
        updated = {**deepcopy(previous), **changes, "updated_at": stamp()}
        updated["history"].append({
            "at": updated["updated_at"], "actor": actor.id if actor else "not_authenticated",
            "operation": operation, "note": note or "話題の表示・所属を変更しました。",
            **({"related_topic_id": related_topic_id} if related_topic_id else {}),
            "before": {key: previous.get(key) for key in changes},
            "after": {key: updated[key] for key in changes},
        })
        self.store.put(conn, "theme_override", updated)

    def update(self, theme_id, data, *, actor=None):
        from .service import ServiceError
        fields = ("label", "excluded_ids", "added_ids", "hidden")
        changes = {key: data[key] for key in fields if data.get(key) is not None}
        if "label" in changes:
            changes["label"] = changes["label"].strip()
            if not changes["label"]:
                raise ServiceError(422, "話題名を入力してください")
        with self.store.transaction() as conn:
            if scope := data.get("scope"):
                scope = {**scope, "schema_id": scope.get("schema_id")}
                collection = self.store.get(conn, "themes", self._cache_id(scope))
            else:
                collection = next((record for record in self.store.all(conn, "themes")
                                   if any(t["id"] == theme_id for t in record["themes"])), None)
            theme = next((t for t in (collection or {}).get("themes", []) if t["id"] == theme_id), None)
            if theme is None:
                raise ServiceError(404, "対象の話題が見つかりません")
            if theme["revision"] != data["expected_revision"]:
                raise ServiceError(409, "関連する声が更新されました。入力を保持して再確認してください")
            if self.snapshot(**collection["scope"])["fingerprint"] != collection["fingerprint"]:
                raise ServiceError(409, "元の声が更新されています。入力を保持して最新の結果を確認してください")
            for key in ("added_ids", "excluded_ids"):
                if key in changes:
                    changes[key] = list(dict.fromkeys(changes[key]))
                    for cid in changes[key]:
                        candidate = self.store.get(conn, "candidate", cid)
                        if not candidate or (candidate["survey_id"], candidate["schema_id"], candidate["origin"]) != (
                                collection["scope"]["survey_id"], theme["schema_id"], collection["scope"]["origin"]):
                            raise ServiceError(422, "別の調査・設定版・由来の声をこの話題へ加えることはできません")
                        if key == "added_ids" and information_group(candidate) != theme["topic_type"]:
                            raise ServiceError(422, "同じ情報種別の声を選んでください")
            self._write_override(conn, theme_id, collection["scope"]["survey_id"], changes,
                                 actor=actor, operation="edit", note=data.get("note"))
        return self.refresh(**collection["scope"])

    def adjust(self, data, *, actor=None):
        """Commit both sides of a membership change or merge together."""
        from .service import ServiceError
        scope = {key: data.get(key) for key in ("survey_id", "origin", "schema_id")}
        survey_id = scope["survey_id"]
        with self.store.transaction() as conn:
            collection = self.store.get(conn, "themes", self._cache_id(scope))
            if not collection or collection["version"] != data["expected_version"]:
                raise ServiceError(409, "話題が更新されました。最新の話題を確認してください")
            snapshot = self.snapshot(**scope)
            if snapshot["fingerprint"] != collection["fingerprint"]:
                raise ServiceError(409, "元の声が更新されています。最新の話題を確認してください")
            by_id = {item["id"]: item for item in collection["themes"]}
            target = by_id.get(data["target_topic_id"])
            source_id = data.get("source_topic_id")
            source = by_id.get(source_id)
            if not target or not source and (source_id or data["operation"] == "merge"):
                raise ServiceError(404, "同じ調査の話題を選んでください")
            if source is target:
                raise ServiceError(422, "別の話題を選んでください")
            if target.get("hidden") or source and source.get("hidden"):
                raise ServiceError(422, "除外した話題は、復元してから整理してください")
            if target.get("relatedness") == "possible" or (
                    data["operation"] == "merge" and source.get("relatedness") == "possible"):
                raise ServiceError(422, "関連の候補にある話題は移動先・統合先に選べません")
            if source and (source["schema_id"], source["topic_type"]) != (target["schema_id"], target["topic_type"]):
                raise ServiceError(422, "同じ設定版・情報種別の話題を選んでください")
            options = {"actor": actor, "operation": data["operation"], "note": data.get("note")}
            if data["operation"] == "move":
                cid = data["candidate_id"]
                candidate = next((item for item in snapshot["observations"] if item["id"] == cid), None)
                if not candidate or (candidate["schema_id"], information_group(candidate)) != (
                        target["schema_id"], target["topic_type"]):
                    raise ServiceError(422, "同じ設定版・由来・情報種別の声だけを移せます")
                if candidate["revision"] != data["expected_candidate_revision"]:
                    raise ServiceError(409, "声が訂正されています。最新の内容を確認してください")
                if not snapshot["evidence_by_id"].get(cid):
                    raise ServiceError(422, "原文に根拠がある声を選んでください")
                if not source and any(cid in item["member_ids"] and item.get("relatedness") != "possible"
                                      for item in by_id.values()):
                    raise ServiceError(409, "この声が所属する話題を指定してください")
                if source:
                    if cid not in source["member_ids"]:
                        raise ServiceError(409, "この声の所属が変更されています。最新の話題を確認してください")
                    self._write_override(conn, source["id"], survey_id,
                                         {"added_ids": [item for item in source["added_ids"] if item != cid],
                                          "excluded_ids": list(dict.fromkeys([*source["excluded_ids"], cid]))},
                                         related_topic_id=target["id"], **options)
                self._write_override(conn, target["id"], survey_id,
                                     {"added_ids": list(dict.fromkeys([*target["added_ids"], cid])),
                                      "excluded_ids": [item for item in target["excluded_ids"] if item != cid]},
                                     related_topic_id=source_id, **options)
            else:
                reconciled = set()
                for excluded_from, included_in in ((source, target), (target, source)):
                    conflicting = set(excluded_from["excluded_ids"]) & set(included_in["member_ids"])
                    if not conflicting:
                        continue
                    existing = self.store.get(conn, "theme_override", excluded_from["id"]) or {}
                    if not all(self._excluded_by_move(existing, cid, included_in["id"]) for cid in conflicting):
                        raise ServiceError(409, "既存の所属・除外が競合しています。どちらに残すか確認してから統合してください")
                    reconciled.update(conflicting)
                self.store.put(conn, "theme_alias", {"id": source["id"], "survey_id": survey_id,
                    "schema_id": source["schema_id"], "scope": scope, "canonical_topic_id": target["id"],
                    "method": MANUAL_MERGE, "created_at": stamp(),
                    "performed_by": actor.id if actor else "not_authenticated"})
                self._write_override(conn, source["id"], survey_id, {"merged_into": target["id"]}, **options)
                aliases = {item["id"]: item["canonical_topic_id"] for item in snapshot["aliases"]}
                inherited = [key for key in aliases if canonical_id(key, aliases) in {source["id"], target["id"]}]
                inherited.append(source["id"])
                self._write_override(conn, target["id"], survey_id, {
                    "label": target["label"], "inherited_override_ids": inherited,
                    "added_ids": list(dict.fromkeys(target["added_ids"] + source["added_ids"])),
                    "excluded_ids": [cid for cid in dict.fromkeys(target["excluded_ids"] + source["excluded_ids"])
                                     if cid not in reconciled],
                    "merged_from": inherited,
                }, **options)
        return self.refresh(**scope)

    def apply_relations(self, source, relations, metadata, selected_observation_ids=None, *, conn=None):
        observations = {c["id"]: c for c in source["observations"]}
        selected = set(observations) if selected_observation_ids is None else set(selected_observation_ids)
        catalog = {topic["id"]: topic for topic in self.catalog(source)}
        outcomes = []
        with (self.store.transaction() if conn is None else nullcontext(conn)) as conn:
            current_aliases = self.store.select(conn, "theme_alias", survey_id=source["scope"]["survey_id"])
            current_aliases = [item for item in current_aliases if item["scope"]["origin"] == source["scope"]["origin"]]
            aliases = {item["id"]: item["canonical_topic_id"] for item in current_aliases}
            manual_aliases = {item["id"]: item["canonical_topic_id"] for item in current_aliases if item.get("method") == MANUAL_MERGE}
            merge_ids = set(manual_aliases) | set(manual_aliases.values())
            for proposal in relations:
                ids = list(dict.fromkeys(proposal["observation_ids"]))
                if (len(ids) < 2 or any(cid not in observations or cid not in selected for cid in ids)
                        or len({observations[cid]["schema_id"] for cid in ids}) != 1
                        or len({information_group(observations[cid]) for cid in ids}) != 1):
                    outcomes.append({"label": proposal["label"], "state": "rejected", "reason": "調査・設定版・入力対象・情報の種類が一致しません"})
                    continue
                if re.search(r"同一(?:事故|事件|原因)|原因を特定|確認済み", proposal["label"] + proposal["reason"]):
                    outcomes.append({"label": proposal["label"], "state": "rejected", "reason": "出来事・原因の同一視や事実認定は行いません"})
                    continue
                sid = observations[ids[0]]["schema_id"]
                topic_type = information_group(observations[ids[0]])
                target = proposal.get("canonical_topic_id")
                if target and (target not in catalog or catalog[target]["schema_id"] != sid or catalog[target]["topic_type"] != topic_type):
                    outcomes.append({"label": proposal["label"], "state": "rejected", "reason": "対応する既存話題IDがこの入力対象にありません"})
                    continue
                # Exact labels are safe aliases. Unknown paraphrases require an
                # explicit model mapping to a supplied canonical ID, not overlap
                # guesses that could erase different problems at the same place.
                if not target:
                    matches = [item["id"] for item in catalog.values() if item["schema_id"] == sid and item["topic_type"] == topic_type
                               and normal_label(proposal["label"]) in {normal_label(item["label"]), normal_label(item["original_label"])}]
                    if len(matches) == 1:
                        target = matches[0]
                label_key = unicodedata.normalize("NFKC", proposal["label"]).strip().casefold()
                target = target or "theme_" + digest({
                    "scope": source["scope"], "schema": sid, "topic_type": topic_type, "label": label_key,
                })[:24]
                target = canonical_id(target, aliases)
                override = self.store.get(conn, "theme_override", target) if target else None
                if target is None or (override or {}).get("hidden"):
                    outcomes.append({"label": proposal["label"], "state": "rejected", "reason": "職員が表示から外した話題です"})
                    continue
                previous = self.store.get(conn, "theme_relation", target)
                if previous and previous.get("method") == EMBEDDING_METHOD:
                    outcomes.append({"label": proposal["label"], "canonical_topic_id": target, "state": "comparison_only",
                                     "reason": "保存済みの関連話題と職員の整理を保持します"})
                    continue
                if previous and (previous["schema_id"] != sid or previous.get("topic_type") not in (None, topic_type)
                                 or previous["survey_id"] != source["scope"]["survey_id"]
                                 or previous["scope"]["origin"] != source["scope"]["origin"]):
                    outcomes.append({"label": proposal["label"], "state": "rejected", "reason": "対象の調査・設定版・データ由来・情報の種類が一致しません"})
                    continue
                previous_ids = [cid for cid in (previous or {}).get("member_ids", []) if cid in observations
                                and information_group(observations[cid]) == topic_type
                                and observations[cid]["revision"] == previous["source_revisions"].get(cid)]
                member_ids = list(dict.fromkeys(previous_ids + ids))
                item = {"id": target,
                    "survey_id": source["scope"]["survey_id"], "schema_id": sid, "scope": source["scope"],
                    "canonical_topic_id": target, "topic_type": topic_type,
                    "label": catalog.get(target, {}).get("original_label") or proposal["label"], "member_ids": member_ids,
                    "source_revisions": {cid: observations[cid]["revision"] for cid in member_ids},
                    "method": "model_related_subjects", "method_version": metadata.get("prompt_version"), "model": metadata.get("model"),
                    "relation_status": proposal.get("relation_status", "related"), "proposed_label": proposal["label"],
                    "reason": proposal["reason"], "created_at": (previous or {}).get("created_at") or stamp(),
                    "updated_at": stamp(), "revision": (previous or {}).get("revision", 0) + 1,
                    "input_observation_ids": ids, "input_fingerprint": source.get("fingerprint")}
                if previous:
                    self.store.put(conn, "theme_relation_revision", {**previous, "id": target + "_" + str(previous.get("revision", 0)), "relation_id": target})
                self.store.put(conn, "theme_relation", item)
                catalog.setdefault(target, {"id": target, "schema_id": sid, "topic_type": topic_type, "label": item["label"], "original_label": item["label"], "member_ids": member_ids})
                # Collapse earlier duplicates only when this model explicitly
                # targets their canonical subject. Keep their documents/history.
                requested_aliases = set(proposal.get("alias_topic_ids", []))
                known_aliases = {old["id"] for old in source["relations"]}
                for missing in requested_aliases - known_aliases:
                    outcomes.append({"alias_topic_id": missing, "state": "rejected", "reason": "対応付ける既存モデル話題が入力にありません"})
                for old in source["relations"]:
                    if (old["id"] != target and old["schema_id"] == sid
                            and (old["id"] in requested_aliases or normal_label(old["label"]) == normal_label(proposal["label"]))):
                        if old.get("method") == EMBEDDING_METHOD:
                            outcomes.append({"alias_topic_id": old["id"], "canonical_topic_id": target,
                                             "state": "comparison_only", "reason": "ローカルで比較した話題IDを保持します"})
                            continue
                        if item["relation_status"] == "possible":
                            # A comparison candidate may add a tentative link,
                            # but cannot establish that two stored subjects are
                            # aliases or move their recorded human decisions.
                            outcomes.append({"alias_topic_id": old["id"], "canonical_topic_id": target,
                                "state": "comparison_only", "reason": "関連する可能性の比較候補です。既存話題の別名化・職員判断の継承は行っていません。"})
                            continue
                        old_topic = catalog.get(old["id"])
                        if (not old_topic or old_topic["topic_type"] != topic_type
                                or "controlled_semantic_rules" in old_topic.get("methods", [])
                                or (old["id"] in requested_aliases and not set(old_topic["member_ids"]) <= set(ids))):
                            outcomes.append({"alias_topic_id": old["id"], "state": "rejected", "reason": "規則の話題・別種の情報・今回入力で比較していない声は自動統合しません"})
                            continue
                        old_override = self.store.get(conn, "theme_override", old["id"])
                        target_override = self.store.get(conn, "theme_override", target)
                        if old["id"] in merge_ids or target in merge_ids or (old_override or {}).get("hidden"):
                            outcomes.append({"alias_topic_id": old["id"], "state": "rejected", "reason": "職員が行った統合・除外を引き継ぎます"})
                            continue
                        if old["id"] in aliases:
                            outcomes.append({"alias_topic_id": old["id"], "state": "rejected", "reason": "既存の対応付けを維持します"})
                            continue
                        if old_override and target_override and (
                            (old_override.get("label") and target_override.get("label") and old_override["label"] != target_override["label"])
                            or set(old_override.get("excluded_ids", [])) & set(target_override.get("added_ids", []))
                            or set(old_override.get("added_ids", [])) & set(target_override.get("excluded_ids", []))):
                            outcomes.append({"alias_topic_id": old["id"], "state": "rejected", "reason": "職員の話題名・所属判断が異なるため自動統合しません"})
                            continue
                        self.store.put(conn, "theme_alias", {"id": old["id"], "survey_id": source["scope"]["survey_id"],
                            "schema_id": sid, "scope": source["scope"], "canonical_topic_id": target,
                            "method": "model_canonical_mapping", "reason": proposal["reason"], "model": metadata.get("model"),
                            "prompt_version": metadata.get("prompt_version"), "created_at": stamp()})
                        aliases[old["id"]] = target
                        if old_override:
                            target_override = target_override or {"id": target, "survey_id": source["scope"]["survey_id"], "history": []}
                            if old["id"] not in target_override.get("inherited_override_ids", []):
                                for key in ("excluded_ids", "added_ids"):
                                    target_override[key] = list(dict.fromkeys(target_override.get(key, []) + old_override.get(key, [])))
                                if not target_override.get("label") and old_override.get("label"):
                                    target_override["label"] = old_override["label"]
                                target_override["inherited_override_ids"] = list(dict.fromkeys(target_override.get("inherited_override_ids", [])
                                    + [old["id"]] + old_override.get("inherited_override_ids", [])))
                                target_override.setdefault("history", []).append({"at": stamp(), "actor": "system_mapping",
                                    "source_override_id": old["id"], "note": "既存話題への対応付けに伴い、元の職員判断を継承。新しい人の確認を意味しません。"})
                                self.store.put(conn, "theme_override", target_override)
                        outcomes.append({"alias_topic_id": old["id"], "canonical_topic_id": target, "state": "aliased"})
                outcomes.append({"label": proposal["label"], "canonical_topic_id": target, "state": "saved", "observation_ids": ids})
        return outcomes
