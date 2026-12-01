import type { FormEvent } from "react";
import { X } from "lucide-react";
import { statusLabel } from "../api";
import type { InsightFilters } from "./insightsTypes";
import { evaluationLabels } from "./TrendOverview";

export const defaultInsightFilters = (): InsightFilters => ({ date_from: "", date_to: "", category: "", location: "", sentiment: "", status: "eligible", schema_id: "", granularity: "day", repeated: "" });

export function recentDates(days: number) {
  const end = new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Tokyo" }).format(new Date());
  const start = new Date(end + "T12:00:00Z");
  start.setUTCDate(start.getUTCDate() - days + 1);
  return { date_from: start.toISOString().slice(0, 10), date_to: end };
}

const periods = [[1, "今日"], [7, "直近7日"], [30, "直近30日"]] as const;

export default function AnalysisFilters({ expanded, onClose, draft, applied, categories, schemas, locations, loading, groupView, onDraft, onApply, onChange }: {
  expanded: boolean;
  onClose: () => void;
  draft: InsightFilters;
  applied: InsightFilters;
  categories: string[];
  schemas: { id: string; version: number; status: string; survey_title: string }[];
  locations: string[];
  loading: boolean;
  groupView: boolean;
  onDraft: (value: InsightFilters) => void;
  onApply: (event: FormEvent) => void;
  onChange: (value: Partial<InsightFilters>) => void;
}) {
  const dirty = JSON.stringify(draft) !== JSON.stringify(applied);
  const chips = [
    { label: "期間", value: applied.date_from || applied.date_to ? [applied.date_from, applied.date_to].filter(Boolean).join("〜") : "", clear: { date_from: "", date_to: "" } },
    { label: "分類", value: applied.category, clear: { category: "" } },
    { label: "場所", value: applied.location, clear: { location: "" } },
    { label: "評価", value: evaluationLabels[applied.sentiment] || applied.sentiment, clear: { sentiment: "" } },
    { label: "確認状態", value: applied.status === "eligible" ? "" : applied.status === "all" ? "すべての候補" : statusLabel[applied.status], clear: { status: "eligible" } },
    { label: "調査の版", value: applied.schema_id ? `v${schemas.find(schema => schema.id === applied.schema_id)?.version ?? "?"}` : "", clear: { schema_id: "" } },
  ].filter(chip => chip.value);
  return <div className="trend-controls">
    <form id="trend-filters" className="trend-filter-form" hidden={!expanded} onSubmit={onApply} aria-label="分析の条件" onKeyDown={event => {
      if (event.key === "Escape") { event.preventDefault(); onClose(); }
    }}>
      <div className="insight-date-shortcuts" role="group" aria-label="分析の期間">
        <button type="button" aria-pressed={!applied.date_from && !applied.date_to} onClick={() => onChange({ date_from: "", date_to: "" })}>全期間</button>
        {periods.map(([days, label]) => {
          const range = recentDates(days);
          return <button type="button" key={days} aria-pressed={range.date_from === applied.date_from && range.date_to === applied.date_to} onClick={() => onChange(range)}>{label}</button>;
        })}
      </div>
      <div className="trend-filter-fields">
        <div className="insight-filters">
          <label>場所<input aria-label="分析の場所" list="analysis-known-locations" placeholder="場所を入力" value={draft.location} onChange={event => onDraft({ ...draft, location: event.target.value })} /></label>
          <datalist id="analysis-known-locations">{locations.map(location => <option key={location}>{location}</option>)}</datalist>
          <label>分類<select aria-label="分析の分類" value={draft.category} onChange={event => onDraft({ ...draft, category: event.target.value })}><option value="">すべての分類</option>{categories.map(category => <option key={category}>{category}</option>)}</select></label>
          <label>評価<select aria-label="分析の評価" value={draft.sentiment} onChange={event => onDraft({ ...draft, sentiment: event.target.value })}><option value="">すべての評価</option>{Object.entries(evaluationLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
        </div>
        {groupView && <label className="trend-repeat-filter"><input type="checkbox" checked={draft.repeated === "1"}
          onChange={event => onDraft({ ...draft, repeated: event.target.checked ? "1" : "" })} />複数の会話のみ</label>}
        <details className="insight-advanced-filters">
          <summary>詳細条件</summary>
          <div className="insight-filters">
            <label>開始日<input type="date" aria-label="分析の開始日" value={draft.date_from} onChange={event => onDraft({ ...draft, date_from: event.target.value })} /></label>
            <label>終了日<input type="date" aria-label="分析の終了日" value={draft.date_to} onChange={event => onDraft({ ...draft, date_to: event.target.value })} /></label>
            <label>確認状態<select aria-label="分析の確認状態" value={draft.status} onChange={event => onDraft({ ...draft, status: event.target.value })}><option value="eligible">集計対象の意見</option><option value="confirmed">確認済み</option><option value="all">すべての候補</option><option value="pending">未確認</option><option value="on_hold">保留</option><option value="rejected">却下</option></select></label>
            <label>調査の版<select aria-label="分析のスキーマ版" value={draft.schema_id} onChange={event => onDraft({ ...draft, schema_id: event.target.value })}><option value="">すべての版</option>{schemas.map(schema => <option key={schema.id} value={schema.id}>{schema.survey_title} · v{schema.version}{schema.status === "draft" ? "（下書き）" : ""}</option>)}</select></label>
          </div>
        </details>
        <div className="trend-filter-actions">
          <button className="button" disabled={loading}>条件を適用</button>
          {dirty && <p className="insight-unsaved" role="status">入力した条件は未適用です</p>}
        </div>
      </div>
    </form>
    {(chips.length > 0 || (groupView && applied.repeated)) && <div className="insight-active-filters" aria-label="適用中の分析条件">
      {chips.map(chip => <button type="button" key={chip.label} onClick={() => onChange(chip.clear)}>{chip.label}：{chip.value}<X size={14} aria-hidden="true" /></button>)}
      {groupView && applied.repeated && <button type="button" onClick={() => onChange({ repeated: "" })}>複数の会話のみ<X size={14} aria-hidden="true" /></button>}
      <button className="text-button insight-clear" type="button" onClick={() => onChange(defaultInsightFilters())}>条件をクリア</button>
    </div>}
  </div>;
}
