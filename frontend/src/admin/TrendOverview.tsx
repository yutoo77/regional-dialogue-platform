import { ArrowRight, ChevronRight } from "lucide-react";
import { navigateTo } from "../navigation";
import { observationSection } from "./SemanticThemes";
import { inquiryText } from "./opinionTopics";
import type { Breakdown, InsightCandidate, InsightFilters, InsightGroup, Insights } from "./insightsTypes";

export const evaluationLabels: Record<string, string> = {
  positive: "良かった点",
  negative: "困りごと・要望",
  mixed: "良かった点と困りごと",
  neutral: "評価なし",
};

function periodEnd(period: string, weekly: boolean) {
  if (!weekly) return period;
  const date = new Date(period + "T12:00:00Z");
  date.setUTCDate(date.getUTCDate() + 6);
  return date.toISOString().slice(0, 10);
}

function CountList({ entries, onSelect }: {
  entries: Breakdown[];
  onSelect: (value: string) => void;
}) {
  return <ul className="trend-count-list">
    {entries.map(entry => <li key={entry.label}>
      <button type="button" onClick={() => onSelect(entry.label)}>
        <span>{entry.label}</span>
        <span className="trend-count">{entry.count}件<ChevronRight size={16} aria-hidden="true" /></span>
      </button>
    </li>)}
  </ul>;
}

const voiceHeadings = {
  positive: "良かった点",
  concern: "困りごと・要望",
  inquiry: "質問",
  other: "そのほかの声",
} as const;

export default function TrendOverview({ data, sourceUrl, showOpinions }: {
  data: Insights;
  sourceUrl: (id: string, surveyId: string) => string;
  showOpinions: (ids: string[]) => void;
}) {
  const sections = new Map<keyof typeof voiceHeadings, InsightCandidate[]>();
  for (const candidate of data.candidates) {
    const section = observationSection(candidate);
    const rows = sections.get(section) ?? [];
    rows.push(candidate);
    sections.set(section, rows);
  }

  return <div className="trend-voices">
    {(Object.keys(voiceHeadings) as (keyof typeof voiceHeadings)[]).map(section => {
      const rows = sections.get(section);
      if (!rows?.length) return null;
      // Lead with distinct recorded observations. Identical text can still belong
      // to separate people or places; every record stays accessible in the list.
      const seen = new Set<string>();
      const examples = rows.flatMap(candidate => {
        const text = section === "inquiry" ? inquiryText(candidate) : candidate.summary.trim() || candidate.evidence[0]?.quote.trim();
        if (!text || seen.has(text)) return [];
        seen.add(text);
        return [{ candidate, text }];
      }).slice(0, 3);
      return <section key={section} className="trend-section">
        <h2>{voiceHeadings[section]}</h2>
        <ul className="trend-voice-list">{examples.map(({ candidate, text }) => {
          const href = sourceUrl(candidate.id, candidate.survey_id);
          return <li key={candidate.id}><a href={href} onClick={event => {
            if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
            event.preventDefault();
            navigateTo(href);
          }}>
            <span>{text}</span>
            <ChevronRight size={16} aria-hidden="true" />
          </a></li>;
        })}</ul>
        {rows.length > examples.length && <button type="button" className="text-button" aria-label={voiceHeadings[section] + "をすべて見る"} onClick={() => showOpinions(rows.map(row => row.id))}>すべて見る<ArrowRight size={15} aria-hidden="true" /></button>}
      </section>;
    })}
  </div>;
}

export function TrendDetails({ data, granularity, apply, openGroup, openRepeated, openProposals, canManage, onSurveySettings }: {
  data: Insights;
  granularity: InsightFilters["granularity"];
  apply: (filters: Partial<InsightFilters>) => void;
  openGroup: (group: InsightGroup) => void;
  openRepeated: () => void;
  openProposals: (ids: string[]) => void;
  canManage: boolean;
  onSurveySettings: (id: string) => string;
}) {
  const comparison = data.tendency;
  const comparable = comparison.topics.some(row => row.previous_count > 0) && comparison.topics.some(row => row.current_count > 0);
  return <>
    {!!data.repeated_groups.length && <section className="trend-section trend-repeated">
      <header>
        <h2>繰り返し届いている声</h2>
        <button type="button" className="text-button" onClick={openRepeated}>すべて見る<ArrowRight size={16} aria-hidden="true" /></button>
      </header>
      <ul className="trend-count-list">
        {data.repeated_groups.slice(0, 3).map(group => <li key={group.id}>
          <button type="button" onClick={() => openGroup(group)}>
            <span>{group.category}{group.location && <small>{group.location}</small>}</span>
            <span className="trend-count">{group.conversation_count}会話<ChevronRight size={16} aria-hidden="true" /></span>
          </button>
        </li>)}
      </ul>
    </section>}

      <div className="trend-overview">
        <section className="trend-section">
          <h2>分類ごとの声</h2>
          <CountList entries={data.by_category} onSelect={category => apply({ category })} />
        </section>
        <section className="trend-section">
          <h2>場所ごとの声</h2>
          <CountList entries={data.by_location} onSelect={location => apply({ location })} />
        </section>
        <section className="trend-section">
          <header>
            <h2>日別・週別の件数</h2>
            <select aria-label="推移の集計単位" value={granularity} onChange={event => apply({ granularity: event.target.value as InsightFilters["granularity"] })}>
              <option value="day">日別</option><option value="week">週別</option>
            </select>
          </header>
          <ul className="trend-count-list insight-timeline">
            {data.timeline.map(row => <li key={row.period}>
              <button type="button" onClick={() => apply({ date_from: row.period, date_to: periodEnd(row.period, data.granularity === "week") })}>
                <time dateTime={row.period}>{row.period}{data.granularity === "week" ? "〜" : ""}</time>
                <span className="trend-count">{row.opinions}件<ChevronRight size={16} aria-hidden="true" /></span>
              </button>
            </li>)}
          </ul>
        </section>
        {comparable && <section className="trend-section">
          <h2>直近2期間の件数</h2>
          <p className="trend-secondary">{comparison.previous_start}〜{comparison.previous_end} ／ {comparison.current_start}〜{comparison.current_end}</p>
          <ul className="trend-count-list">
            {comparison.topics.map(topic => <li key={topic.category}>
              <button type="button" onClick={() => apply({ category: topic.category })}>
                <span>{topic.category}</span><span className="trend-count">{topic.previous_count}件 → {topic.current_count}件<ChevronRight size={16} aria-hidden="true" /></span>
              </button>
            </li>)}
          </ul>
          <p className="trend-secondary">{comparison.note}</p>
        </section>}
        {!!data.category_proposals.length && <section className="trend-section">
          <h2>分類の提案</h2>
          <div className="insight-proposals">{data.category_proposals.map(proposal => <div key={proposal.schema_id + ":" + proposal.suggested_category}>
            <strong>{proposal.suggested_category}</strong>
            <span>{proposal.opinion_count}件 · {proposal.conversation_count}会話</span>
            <button type="button" className="text-button" onClick={() => openProposals(proposal.candidate_ids)}>該当する意見を見る<ArrowRight size={15} aria-hidden="true" /></button>
            {canManage && <a className="text-button" href={onSurveySettings(proposal.survey_id)}>調査の設計へ<ArrowRight size={15} aria-hidden="true" /></a>}
          </div>)}</div>
        </section>}
      </div>
  </>;
}
