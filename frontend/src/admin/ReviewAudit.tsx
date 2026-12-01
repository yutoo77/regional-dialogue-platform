import { X } from "lucide-react";
import { StaffToolButton } from "./StaffToolButton";
import { dateLabel, statusLabel, type Candidate } from "../api";

const fields = [
  ["summary", "意見のまとめ"],
  ["category", "分類"],
  ["value", "値"],
  ["location", "発言にある場所"],
  ["location_label", "共通の場所"],
  ["status", "確認状態"],
] as const;

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" ? value as Record<string, unknown> : {};
}

function display(value: unknown, field: typeof fields[number][0]) {
  if (typeof value === "number") return String(value);
  if (typeof value === "boolean") return value ? "はい" : "いいえ";
  if (typeof value !== "string" || !value.trim()) return "記録なし";
  return field === "status" ? statusLabel[value] ?? value : value;
}

export function ExcludedDetails({ candidate }: { candidate: Candidate }) {
  const attributes = candidate.quarantined_attributes ?? [];
  const points = candidate.quarantined_confirmation_points ?? [];
  const fields = Object.entries(candidate.field_evidence_issues ?? {});
  const count = attributes.length + points.length + fields.length;

  if (!count) return null;
  return (
    <details className="review-extra review-excluded">
      <summary>集計に使っていない情報 <span>{count} 件</span></summary>
      <dl>
        {fields.map(([key, reason]) => <div key={key}>
          <dt>{key === "location" ? "場所" : "値"}</dt>
          <dd>{reason}</dd>
        </div>)}
        {attributes.map((attribute, index) => (
          <div key={`${attribute.name}-${index}`}>
            <dt>{attribute.label || attribute.name}</dt>
            <dd>
              <p>抽出値 {String(attribute.value)}{attribute.unit}</p>
              {attribute.raw_text && <p>抽出に使った表現「{attribute.raw_text}」</p>}
              {!!attribute.validation_issues?.length && (
                <ul>{attribute.validation_issues.map((issue) => <li key={issue}>{issue}</li>)}</ul>
              )}
            </dd>
          </div>
        ))}
        {points.map((point, index) => (
          <div key={`${point.kind}-${index}`}>
            <dt>確認事項</dt>
            <dd><p>{point.question}</p><p>引用を来訪者の発言で確認できませんでした。</p></dd>
          </div>
        ))}
      </dl>
    </details>
  );
}

export default function ReviewAudit({ candidate, context, id, onClose }: { candidate: Candidate; context: string; id: string; onClose: () => void }) {
  const proposal = candidate.ai_proposal ?? {};
  const hasProposal = Object.keys(proposal).length > 0;
  const history = candidate.history ?? [];
  const hasRecordedChanges = history.length > 0 || (["summary", "location", "category", "value"] as const)
    .some(key => display(proposal[key], key) !== display(candidate[key], key));

  return (
    <section className="audit-details review-extra" aria-label="変更履歴">
      <div className="review-aside-heading">
        <h3 tabIndex={-1} id={id}>変更履歴</h3>
        <StaffToolButton label="変更履歴を閉じる" icon={X} onClick={onClose}/>
      </div>
      {hasProposal && <div className="review-audit-comparison">
        <section>
          <h4>{candidate.origin === "llm" ? "AI原案" : "抽出時の原案"}</h4>
          <p>{display(proposal.summary, "summary")}</p>
          <p className="review-save-meta">{display(proposal.category, "category")} · {display(proposal.location, "location")}</p>
        </section>
        {hasRecordedChanges && <section>
          <h4>現在の保存内容</h4>
          <p>{candidate.summary}</p>
          <p className="review-save-meta">{display(candidate.category, "category")} · {display(candidate.location, "location")}</p>
        </section>}
      </div>}

      {history.length ? [...history].reverse().map((item, index) => {
        const before = asRecord(item.before);
        const after = asRecord(item.after);
        const changes = fields.filter(([field]) => display(before[field], field) !== display(after[field], field));
        return (
          <section className="review-history-entry" key={String(item.id ?? index)}>
            <header>
              {typeof item.actor_display_name === "string" && <strong>{item.actor_display_name}</strong>}
              {typeof item.created_at === "string" && <time dateTime={item.created_at}>{dateLabel(item.created_at)}</time>}
            </header>
            {!!changes.length && <dl>{changes.map(([field, label]) => <div key={field}>
              <dt>{label}</dt>
              <dd><span>{display(before[field], field)}</span><span aria-hidden="true">→</span><strong>{display(after[field], field)}</strong></dd>
            </div>)}</dl>}
            {typeof item.note === "string" && <p>{item.note}</p>}
            <details><summary>変更の詳細データ</summary><pre>{JSON.stringify(item, null, 2)}</pre></details>
          </section>
        );
      }) : <p>変更履歴はありません。</p>}
      {hasProposal && <details><summary>原案の詳細データ</summary><pre>{JSON.stringify(proposal, null, 2)}</pre></details>}
      <details><summary>記録の情報</summary>
        <p className="review-save-meta">{context} · 意見ID {candidate.id} · 改訂 {candidate.revision}</p>
        <p className="review-save-meta">最終更新 {dateLabel(candidate.updated_at)}</p>
      </details>
    </section>
  );
}
