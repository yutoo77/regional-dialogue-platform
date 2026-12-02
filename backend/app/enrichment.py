"""Bounded, durable synthesis. Reads never schedule or invoke a model."""
from __future__ import annotations

from copy import deepcopy
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import os
import re
import unicodedata
import json
from uuid import uuid4
from urllib.parse import urlencode

from pydantic import ValidationError

from .jobs import claim_active, lease_active, owns_running_job
from .models import StrictModel, SummaryClaim, SummaryOutput
from .results import VOICE_SECTIONS, voice_section
from .themes import ThemeService, VERSION as THEME_VERSION, digest, stamp

VERSION = "grounded-insight-v3"
DISPLAY_DERIVED_KEYS = frozenset({"information_type", "information_type_basis", "aggregation_exclusion_reason"})
SUMMARY_SOURCE_CHANGED = "summary_source_changed"


class InsightRequest(StrictModel):
    survey_id: str
    origin: str | None = None
    schema_id: str | None = None


class SummarySourceChanged(RuntimeError):
    """The evidence for a job's input is no longer current."""


class InsightService:
    def __init__(self, store, provider, *, external_worker=False):
        self.store, self.provider = store, provider
        self.external_worker = external_worker

    def metadata(self):
        return self.provider.task_metadata("summary") if hasattr(self.provider, "task_metadata") else {"provider": self.provider.origin, "task": "summary"}

    def read_metadata(self):
        from .providers import ProviderError
        try:
            return self.metadata()
        except (ProviderError, ValueError, TypeError):
            # Reading saved evidence must remain possible while an operator is
            # fixing a model configuration. No invalid setting text is echoed.
            return {"provider": self.provider.origin, "task": "summary", "configuration_valid": False}

    def snapshot(self, survey_id, origin=None, schema_id=None, *, conn=None):
        from .knowledge import KnowledgeService
        with (self.store.snapshot() if conn is None else nullcontext(conn)) as read:
            source = ThemeService(self.store).snapshot(survey_id, origin, schema_id, conn=read)
            facility = source["survey"].get("facility_id") or survey_id
            documents = KnowledgeService(self.store).list_sources(facility, conn=read)
        # Generated links are outputs, not inputs to their own fingerprint.
        # Current facility background is displayed separately and is not used in
        # synthesis, so a document edit alone must not cause a paid regeneration.
        human_overrides = [item for item in source["overrides"] if not (item.get("inherited_override_ids")
                           and all(entry.get("actor") == "system_mapping" for entry in item.get("history", [])))]
        data_fingerprint = digest({"scope": source["scope"],
            "observations": [{key: value for key, value in item.items()
                              if key not in DISPLAY_DERIVED_KEYS or key in source.get("stored_observation_fields", {}).get(item["id"], [])}
                             for item in source["observations"]],
            "overrides": human_overrides})
        fingerprint = digest({"version": VERSION, "themes_version": THEME_VERSION,
            "data_fingerprint": data_fingerprint, "metadata": self.read_metadata()})
        return {**source, "fingerprint": fingerprint, "source_data_fingerprint": data_fingerprint,
                "theme_input_fingerprint": source["fingerprint"],
                "id": "insight_" + digest(source["scope"])[:24], "documents": documents}

    def _matches_saved_source(self, saved, source, *, conn=None):
        if saved.get("source_data_fingerprint"):
            return saved["source_data_fingerprint"] == source["source_data_fingerprint"]
        # Compatibility with v1: reconstruct its exact inputs using its recorded
        # generation settings. Do not invalidate unchanged evidence merely due
        # to a new prompt/default model, and do not trust revision counts alone.
        with (self.store.connection() if conn is None else nullcontext(conn)) as conn:
            raw = {item["id"]: item for item in self.store.select(conn, "candidate", survey_id=source["scope"]["survey_id"], schema_id=source["scope"].get("schema_id"))}
            overrides = self.store.select(conn, "theme_override", survey_id=source["scope"]["survey_id"])
        overrides = [item for item in overrides if not (item.get("inherited_override_ids")
                     and all(entry.get("actor") == "system_mapping" for entry in item.get("history", [])))]
        observations = [{key: value for key, value in item.items()
                         if key not in DISPLAY_DERIVED_KEYS or key in raw.get(item["id"], {})} for item in source["observations"]]
        old = digest({"version": "grounded-insight-v1", "themes_version": "related-subjects-v1",
            "scope": source["scope"], "observations": observations, "overrides": overrides,
            "knowledge": source["documents"], "metadata": saved.get("provider_info", {})})
        return old == saved.get("source_fingerprint")

    def enqueue(self, survey_id, origin=None, schema_id=None):
        self.metadata()  # Invalid generation settings stop before job/API creation.
        source = self.snapshot(survey_id, origin, schema_id)
        job_id = "summary_" + source["fingerprint"][:32]
        with self.store.transaction() as conn:
            previous = self.store.get(conn, "job", job_id)
            if previous:
                return previous
            job = {"id": job_id, "task": "summary", **source["scope"], "scope": source["scope"],
                "input_fingerprint": source["fingerprint"], "source_data_fingerprint": source["source_data_fingerprint"],
                "state": "queued", "attempts": 0,
                "retryable": False, "error": None, "created_at": stamp(), "updated_at": stamp(),
                "provider_info": self.metadata()}
            from .telemetry import link
            if parent := link():
                job["ops_parent"] = parent
            self.store.put(conn, "job", job)
        return job

    def _overview_claim_id(self, saved, source, result_sources):
        metadata = saved.get("provider_info") or {}
        if (saved.get("state") != "current" or saved.get("origin") != "llm"
                or metadata.get("provider") not in {"openai", "openai_compatible", "llm"}
                or not isinstance(metadata.get("model"), str) or not metadata["model"].strip()):
            return None
        overviews = [claim for claim in saved.get("claims", []) if claim.get("kind") == "overview"]
        if len(overviews) != 1 or not overviews[0].get("id"):
            return None
        revisions = {item["id"]: item["revision"] for item in source["observations"]}
        if result_sources is not None and revisions != {item["candidate_id"]: item["revision"] for item in result_sources}:
            return None
        # A fingerprint protects the stored observations. Recheck the excerpts
        # against the current original messages and today's overview contract.
        try:
            fields = {key: value for key, value in overviews[0].items() if key in SummaryClaim.model_fields}
            claim = SummaryClaim.model_validate(fields).model_dump()
        except ValidationError:
            return None
        observations = [{**item, "evidence": source["evidence_by_id"][item["id"]]} for item in source["observations"]]
        sections = {voice_section(item) for item in source["observations"]}
        accepted, _ = self.validate({"claims": [claim]}, {"scope": source["scope"], "observations": observations,
            "overview_scope": {"sections": sections, "input_sections": sections}})
        return overviews[0]["id"] if accepted else None

    def view(self, survey_id, origin=None, schema_id=None, *, result_sources=None):
        source = self.snapshot(survey_id, origin, schema_id)
        with self.store.connection() as conn:
            saved = self.store.get(conn, "insight", source["id"])
            all_jobs = [j for j in self.store.select(conn, "job", survey_id=survey_id) if j.get("task") == "summary"]
            jobs = [j for j in all_jobs if j.get("input_fingerprint") == source["fingerprint"]]
        if saved and self._matches_saved_source(saved, source):
            result = {key: deepcopy(value) for key, value in saved.items() if key not in ("initial_output", "quarantined_claims", "overview_claim_id")}
            if overview_id := self._overview_claim_id(saved, source, result_sources):
                result["overview_claim_id"] = overview_id
            current_metadata = self.read_metadata()
            result["configuration_current"] = saved.get("provider_info") == current_metadata and saved.get("generator_version", "grounded-insight-v1") == VERSION
            if not result["configuration_current"]:
                result.setdefault("notices", []).append("根拠は現在も有効です。以前の生成設定で保存した文章を表示しています。")
            if current_metadata.get("configuration_valid") is False:
                result.setdefault("notices", []).append("現在の生成設定を確認してください。保存済みの要点と根拠は引き続き閲覧できます。")
            generation = next((j for j in all_jobs if j.get("input_fingerprint") == saved["source_fingerprint"]), None)
            if generation and generation.get("postprocessing_status"):
                status = generation["postprocessing_status"]
                notice = generation.get("processing_notice")
                if status == "running" and not lease_active(generation.get("postprocessing_lease_expires_at")):
                    status = "failed"
                    notice = "関連話題への反映が中断されました。保存済みの出力で再試行できます。"
                result["postprocessing_status"] = status
                result["postprocessing_job_id"] = generation["id"]
                result["processing_notice"] = notice
                if status in ("pending", "running", "failed", "stale"):
                    result.setdefault("notices", []).append(notice or "文章は保存済みです。関連する話題の反映を進めています。")
            return result
        job = jobs[0] if jobs else None
        state = job["state"] if job and job["state"] in ("queued", "running", "failed") else "stale" if saved else "not_requested"
        return {"state": state, "origin": None, "claims": [], "source_fingerprint": source["fingerprint"],
            "notices": ["根拠が変わった文章は表示していません。件数と原文由来のまとめは引き続き利用できます。"] if saved else []}

    def payload(self, source):
        # A bounded subset is explicit; no automatic paid pagination.
        observations = []
        settings = self.metadata()
        maximum = settings.get("max_input_bytes", 60000)
        with self.store.connection() as conn:
            previous = self.store.get(conn, "insight", source["id"])
        previous_revisions = (previous or {}).get("observed_revisions", (previous or {}).get("source_revisions", {}))
        current_ids = {c["id"] for c in source["observations"]}
        changed = [c["id"] for c in source["observations"] if previous_revisions.get(c["id"]) != c["revision"]]
        removed = [cid for cid in previous_revisions if cid not in current_ids]
        changed_set = set(changed)
        topics = []
        for topic in ThemeService(self.store).catalog(source)[:20]:
            bounded = {**topic, "member_ids": topic["member_ids"][:12], "excluded_ids": topic["excluded_ids"][:20], "added_ids": topic["added_ids"][:20]}
            if len(json.dumps(topics + [bounded], ensure_ascii=False).encode()) > max(1000, maximum // 4):
                break
            topics.append(bounded)
        # Keep canonical ID and human choices in the same bounded synthesis
        # call. Only changed voices are prioritised; no automatic paid pagination.
        context = {"existing_topics": topics, "changes": {"changed_observation_ids": changed[:60], "removed_observation_ids": removed[:60]}}
        for item in sorted(source["observations"], key=lambda c: (c["id"] not in changed_set, c["id"]))[:60]:
            candidate = {key: item.get(key) for key in ("id", "revision", "conversation_id", "schema_id", "summary", "category", "sentiment", "location", "uncertainty", "kind", "information_type")}
            candidate["evidence"] = [{"message_id": e["message_id"], "quote": e["quote"][:1000]} for e in item["evidence"][:2]]
            from .information import information_type
            candidate["information_type"] = information_type(item)
            proposal = {"observations": observations + [candidate], **context}
            if len(json.dumps(proposal, ensure_ascii=False).encode()) > max(2000, maximum - 12000):
                break
            observations.append(candidate)
        # Facility background is displayed separately until the synthesis output
        # contract can cite document versions independently of visitor evidence.
        scope_sections = {voice_section(item) for item in source["observations"]}
        input_sections = {voice_section(item) for item in observations}
        return {"scope": source["scope"], "observations": observations, **context,
            "coverage": {"selected": len(observations), "eligible": len(source["observations"])},
            "overview_scope": {"sections": [section for section in VOICE_SECTIONS if section in scope_sections],
                               "input_sections": [section for section in VOICE_SECTIONS if section in input_sections]},
            "instructions": "数値を文章で生成せず、共通点・違い・不足を短く整理。施設資料は来訪者の体験の根拠ではない。別の会話を同一の出来事・原因としない。"}

    def validate(self, output, payload):
        observations = {o["id"]: o for o in payload["observations"]}
        topics = {topic["id"]: topic for topic in payload.get("existing_topics", [])}
        overview_scope = payload.get("overview_scope")
        overview_count = sum(claim["kind"] == "overview" for claim in output["claims"])
        accepted, rejected = [], []
        for claim in output["claims"]:
            reasons = []
            ids = set(claim["supporting_observation_ids"])
            if not ids or not ids <= observations.keys():
                reasons.append("参照先が対象の声に含まれていません")
            supported = set()
            for evidence in claim["supporting_evidence"]:
                item = observations.get(evidence["observation_id"])
                if item and evidence["observation_id"] in ids and any(e["message_id"] == evidence["message_id"] and evidence["quote"].strip() and evidence["quote"] in e["quote"] for e in item["evidence"]):
                    supported.add(item["id"])
                else:
                    reasons.append("引用と意見・発言の対応が一致しません")
            if supported != ids:
                reasons.append("主張の参照先すべてに引用が必要です")
            members = [observations[cid] for cid in ids if cid in observations]
            if claim["kind"] == "overview" and overview_scope is not None:
                required = set(overview_scope["sections"])
                cited = {voice_section(observations[cid]) for cid in supported}
                if not required or required != set(overview_scope["input_sections"]) or not required <= cited:
                    reasons.append("全体像に含まれる情報の種類ごとの引用が不足しています")
                if overview_count != 1 or len(claim["text"]) > 180:
                    reasons.append("全体像は180文字以内の一つの主張にしてください")
                if claim.get("topic_id") or claim["interpretation_type"] != "direct":
                    reasons.append("全体像に特定の話題や仮説を設定できません")
            if len(claim["text"]) > 320:
                reasons.append("要点として長すぎるため原出力を保持し、自動掲載から分離しました")
            if claim["interpretation_type"] == "commonality" and len({o["conversation_id"] for o in members}) < 2:
                reasons.append("複数会話の共通点としての根拠が不足しています")
            if claim["interpretation_type"] == "commonality" and len({o["schema_id"] for o in members}) > 1:
                reasons.append("設定版を横断する共通点には分類の対応付けが必要です")
            if claim["kind"] == "difference" and len(ids) < 2:
                reasons.append("違いを整理するには比較する声が必要です")
            topic_id = claim.get("topic_id")
            if topic_id:
                topic = topics.get(topic_id)
                if not topic or any(o["schema_id"] != topic["schema_id"] for o in members):
                    reasons.append("対応する話題IDがこの設定版の入力にありません")
                elif ids & set(topic.get("excluded_ids", [])):
                    reasons.append("職員がこの話題から外した声を根拠に含めています")
            if re.search(r"[0-9０-９%％]|[〇零一二三四五六七八九十百千万億兆]+(?:人|件|割|倍|会話|意見|日|月|年|回|パーセント)|半数|過半数|大半|全員|ほとんど|多くの来訪者|確認済み|対応済み|原因は|原因によって|必ず改善|施設は約束", claim["text"]):
                reasons.append("数値・事実認定・原因・約束を含むため自動掲載しません")
            if claim["kind"] == "positive" and any(o.get("sentiment") != "positive" for o in members):
                reasons.append("肯定的な体験という分類が根拠と一致しません")
            if claim["kind"] == "concern" and any(o.get("information_type") == "inquiry" for o in members):
                reasons.append("案内の問い合わせを困りごとの根拠へ変換しません")
            if overview_scope is not None and claim["kind"] == "concern" and not any(voice_section(o) == "concern" for o in members):
                reasons.append("困りごとや要望の根拠がありません")
            if claim["kind"] == "suggestion" and claim["interpretation_type"] != "hypothesis":
                reasons.append("改善案は未確認の検討材料として扱います")
            if reasons:
                rejected.append({"claim": claim, "reasons": list(dict.fromkeys(reasons))})
            else:
                accepted.append({**claim, "id": "claim_" + digest(claim)[:24], "review_urls": ["/admin/review?" + urlencode({"candidate_id": cid, "survey_id": payload["scope"]["survey_id"]}) for cid in sorted(ids)]})
        # Exact normalised repetitions can be combined without claiming that a
        # novel paraphrase has the same meaning. Semantic de-duplication belongs
        # in the single model batch and its recorded canonical topic mapping.
        compact, by_text = [], {}
        for claim in accepted:
            text_key = re.sub(r"[\s、。]+", "", unicodedata.normalize("NFKC", claim["text"]))
            key = (text_key, claim["interpretation_type"], claim.get("topic_id"), claim["kind"])
            existing = by_text.get(key)
            if existing is None:
                by_text[key] = claim
                compact.append(claim)
                continue
            for field in ("supporting_observation_ids", "supporting_evidence", "review_urls"):
                for entry in claim[field]:
                    if entry not in existing[field]:
                        existing[field].append(entry)
            existing.setdefault("combined_claim_ids", []).append(claim["id"])
        return compact, rejected

    def run(self, job_id):
        from .service import ServiceError
        with self.store.transaction() as conn:
            job = self.store.get(conn, "job", job_id)
            if not job or job.get("task") != "summary":
                raise ServiceError(404, "要約の処理が見つかりません")
            if job["state"] != "queued":
                return job
            try:
                run_metadata = self.metadata()
            except Exception:
                job.update(state="failed", attempts=job["attempts"] + 1, retryable=job["attempts"] + 1 < 3,
                    updated_at=stamp(), error="生成設定が無効です。この要求は送信していません。保存した声は引き続き確認できます。")
                self.store.put(conn, "job", job)
                return job
            timeout = run_metadata.get("timeout_seconds", 45)
            job.update(state="running", attempts=job["attempts"] + 1, owner_pid=os.getpid(), run_token=uuid4().hex,
                updated_at=stamp(), lease_expires_at=(datetime.now(timezone.utc) + timedelta(seconds=timeout + 30)).isoformat())
            self.store.put(conn, "job", job)
        try:
            output = None
            initial_output = None
            source = self.snapshot(**job["scope"])
            if source["fingerprint"] != job["input_fingerprint"]:
                if (input_data := job.get("source_data_fingerprint")) and input_data != source["source_data_fingerprint"]:
                    raise SummarySourceChanged
                raise ValueError("summary_input_changed")
            payload = self.payload(source)
            from .telemetry import span
            with span("summary.generate", candidates=len(payload["observations"])):
                initial_output = self.provider.summarize(payload) if payload["observations"] else {"claims": [], "topic_relations": []}
            with span("summary.verify") as trace:
                output = SummaryOutput.model_validate(initial_output).model_dump()
                claims, rejected = self.validate(output, payload)
                trace.mark("fallback" if rejected else "ok", confirmed=len(claims), count=len(rejected))
            if payload["observations"] and not claims:
                raise ValueError("no_supported_claims")
            result = {"id": source["id"], "survey_id": job["survey_id"], "scope": source["scope"],
                "state": "current", "origin": self.provider.origin, "claims": claims,
                "source_fingerprint": source["fingerprint"], "generated_at": stamp(), "provider_info": run_metadata,
                "source_data_fingerprint": source["source_data_fingerprint"], "generator_version": VERSION,
                "theme_input_fingerprint": source["theme_input_fingerprint"],
                "source_revisions": {o["id"]: o["revision"] for o in payload["observations"]},
                "observed_revisions": {o["id"]: o["revision"] for o in source["observations"]},
                "coverage": payload["coverage"], "quarantined_claims": rejected, "initial_output": deepcopy(initial_output),
                "notices": ["引用・参照の機械検査は、文章の意味が正しいことや現地の事実確認を保証しません。"]}
            if rejected:
                result["notices"].append("検査を通らなかった一部の文章を掲載対象から隔離しました。")
            if payload["coverage"]["selected"] < payload["coverage"]["eligible"]:
                result["notices"].append("入力上限のため、一部の声だけを対象にした文章です。全件の件数・分類は下の集計で確認できます。")
            with self.store.transaction() as conn:
                owned = self.store.get(conn, "job", job_id)
                if not owns_running_job(owned, job["run_token"]):
                    return owned
                current = self.snapshot(**job["scope"], conn=conn)
                if current["fingerprint"] != source["fingerprint"]:
                    if current["source_data_fingerprint"] != source["source_data_fingerprint"]:
                        raise SummarySourceChanged
                    raise ValueError("summary_input_changed")
                self.store.put(conn, "insight", result)
                self.store.put(conn, "insight_revision", {**deepcopy(result), "id": job_id})
                owned.update(state="succeeded", updated_at=stamp(), retryable=False, error=None,
                             postprocessing_status="pending", processing_notice="文章は保存済みです。関連する話題への反映は別に進めています。")
                self.store.put(conn, "job", owned)
            return self.replay_relations(job_id)
        except Exception as error:
            with self.store.transaction() as conn:
                owned = self.store.get(conn, "job", job_id)
                if owns_running_job(owned, job["run_token"]):
                    if isinstance(error, SummarySourceChanged):
                        # Keep the durable job contract. Operations screens
                        # distinguish this terminal state from a failure.
                        owned.update(state="failed", retryable=False, updated_at=stamp(), error=None,
                                     skip_reason=SUMMARY_SOURCE_CHANGED)
                    else:
                        owned.update(state="failed", retryable=owned["attempts"] < 3, updated_at=stamp(),
                            error="文章の整理を完了できませんでした。原文と件数は保存済みです。自動の再送は行っていません。")
                    self.store.put(conn, "job", owned)
                    if initial_output is not None:
                        self.store.put(conn, "insight_attempt", {"id": job_id + "_" + str(owned["attempts"]),
                            "survey_id": job["survey_id"], "scope": job["scope"], "origin": self.provider.origin,
                            "created_at": stamp(), "initial_output": deepcopy(initial_output), "provider_info": run_metadata,
                            "input_fingerprint": job["input_fingerprint"], "state": "quarantined"})
            return owned

    def replay_relations(self, job_id):
        """Apply the already saved relation output; never call a model or bill."""
        from .service import ServiceError
        token = uuid4().hex
        with self.store.transaction() as conn:
            job = self.store.get(conn, "job", job_id)
            if not job or job.get("task") != "summary":
                raise ServiceError(404, "要約の処理が見つかりません")
            if job["state"] != "succeeded":
                raise ServiceError(409, "保存済みの要約がありません。原文と件数は引き続き利用できます")
            if job.get("postprocessing_status") == "succeeded":
                return job
            lease = job.get("postprocessing_lease_expires_at")
            if (job.get("postprocessing_status") == "running" and lease and claim_active(
                job.get("postprocessing_owner_pid"), lease, external=self.external_worker,
            )):
                return job
            saved = self.store.get(conn, "insight_revision", job_id)
            if saved is None or "initial_output" not in saved:
                raise ServiceError(409, "再利用できる生成結果が保存されていません。追加のAI生成は行っていません")
            job.update(postprocessing_status="running", postprocessing_run_token=token,
                postprocessing_owner_pid=os.getpid(), postprocessing_lease_expires_at=(datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat(),
                processing_notice="保存済みの出力から関連する話題を反映しています。追加のAI生成は行いません。")
            self.store.put(conn, "job", job)
        revisions = saved.get("source_revisions", {})
        stale = False
        try:
            output = SummaryOutput.model_validate(saved["initial_output"]).model_dump()
            with self.store.transaction() as conn:
                owned = self.store.get(conn, "job", job_id)
                if not self._owns_replay(owned, token):
                    return owned
                # Evidence, aliases, overrides, writes and the replay outcome
                # are protected by the same transaction against staff edits.
                source = self.snapshot(**job["scope"], conn=conn)
                current = {item["id"]: item["revision"] for item in source["observations"]}
                theme_input = saved.get("theme_input_fingerprint")
                if (not self._matches_saved_source(saved, source, conn=conn)
                        or any(current.get(cid) != revision for cid, revision in revisions.items())
                        or (output["topic_relations"] and theme_input and theme_input != source["theme_input_fingerprint"])):
                    stale = True
                    raise ServiceError(409, "根拠や話題が更新されています。古い関連付けは再適用していません")
                themes = ThemeService(self.store)
                outcomes = themes.apply_relations(source, output["topic_relations"], saved["provider_info"], set(revisions), conn=conn)
                themes.refresh(**job["scope"], conn=conn)
                owned.update(postprocessing_status="succeeded", processing_notice=None, updated_at=stamp())
                self.store.put(conn, "job", owned)
                self.store.put(conn, "theme_assessment", {"id": job_id, "survey_id": job["survey_id"], "scope": job["scope"],
                    "state": "succeeded", "outcomes": outcomes, "source_revisions": revisions,
                    "input_fingerprint": saved["source_fingerprint"], "provider_info": saved["provider_info"],
                    "updated_at": stamp(), "model_calls": 0})
        except Exception as error:
            with self.store.transaction() as conn:
                owned = self.store.get(conn, "job", job_id)
                if self._owns_replay(owned, token):
                    notice = "文章は保存済みですが、関連する話題への反映が未完了です。保存済み出力で再試行でき、追加のAI生成は不要です。"
                    if stale:
                        notice = "文章の生成後に根拠が変わったため、古い関連付けの再反映を停止しました。追加のAI生成は行っていません。"
                    owned.update(postprocessing_status="stale" if stale else "failed", processing_notice=notice, updated_at=stamp())
                    self.store.put(conn, "job", owned)
                    self.store.put(conn, "theme_assessment", {"id": job_id, "survey_id": job["survey_id"], "scope": job["scope"],
                        "state": "stale" if stale else "failed", "outcomes": [], "notice": notice,
                        "input_fingerprint": saved["source_fingerprint"], "provider_info": saved["provider_info"],
                        "source_revisions": revisions, "updated_at": stamp(), "model_calls": 0})
            if stale and isinstance(error, ServiceError):
                raise error
        return owned

    @staticmethod
    def _owns_replay(job, token):
        return bool(job and job["state"] == "succeeded" and job.get("postprocessing_status") == "running"
                    and job.get("postprocessing_run_token") == token and lease_active(job.get("postprocessing_lease_expires_at")))
