import { useId, useRef, useState } from "react";
import { History } from "lucide-react";
import { StaffToolButton } from "./StaffToolButton";
import { issueStatusLabel, type ImprovementIssue } from "./insightsTypes";

export default function IssueHistory({ issue, formatDate }: { issue: ImprovementIssue; formatDate: (value: string) => string }) {
  const [open, setOpen] = useState(false);
  const panelId = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  return <div className="insight-issue-history" onKeyDown={event => {
    if (event.key === "Escape" && open) {
      event.preventDefault();
      setOpen(false);
      trigger.current?.focus();
    }
  }}>
    <StaffToolButton ref={trigger} icon={History} label="変更履歴" tooltipSide="right" aria-expanded={open} aria-controls={panelId} onClick={() => setOpen(!open)} />
    <section id={panelId} hidden={!open} aria-label="対応の変更履歴">
      <h3>変更履歴</h3>
      {[...issue.history].reverse().map((entry, index) => {
        const previous = entry.before;
        const next = entry.after;
        const note = next?.note ?? entry.note;
        const status = next?.status && issueStatusLabel[next.status];
        const previousStatus = previous?.status && issueStatusLabel[previous.status];
        return <article key={index}>
          <strong>{previous ? "対応を更新" : "対応を登録"}</strong>
          <div className="case-history-byline">
            <time dateTime={entry.created_at}>{formatDate(entry.created_at)}</time>
            {entry.actor_display_name && <span>{entry.actor_display_name}</span>}
          </div>
          {status && status !== previousStatus && <p>{previousStatus && `${previousStatus} → `}{status}</p>}
          {previous?.title && previous.title !== next?.title && <p>件名：{previous.title} → {next?.title}</p>}
          {previous && previous.assignee_id !== next?.assignee_id && <p>{next?.assignee_id ? "担当職員を変更" : "担当を解除"}</p>}
          {note !== previous?.note && <p className="pre-wrap">{note || (previous?.note ? "メモを削除" : null)}</p>}
        </article>;
      })}
      {!!issue.source_snapshots?.length && <details className="insight-source-snapshots">
        <summary>登録時の意見</summary>
        {issue.source_snapshots.map(snapshot => <article key={snapshot.id}>
          <strong>{[snapshot.category, snapshot.location_label || snapshot.location].filter(Boolean).join(" · ")}</strong>
          <p>{snapshot.summary}</p>
          {snapshot.evidence.map((evidence, index) => <blockquote key={index}>{evidence.quote}</blockquote>)}
        </article>)}
      </details>}
    </section>
  </div>;
}
