import type { Candidate } from "../api";

export type InsightCandidate = Candidate & { survey_id: string; schema_version?: number; aggregation_status?: string; human_review?: string; source_evidence?: SourceQuote[] };
export interface InsightFilters {
  date_from: string; date_to: string; category: string; location: string;
  sentiment: string; status: string; schema_id: string; granularity: "day" | "week";
  repeated?: "1" | "";
}
export interface Counts { opinions: number; conversations: number; confirmed: number; pending: number; on_hold: number; rejected: number }
export interface Breakdown { label: string; count: number; conversations: number }
export interface SourceQuote { candidate_id: string; conversation_id: string; message_id: string; quote: string; created_at: string }
export interface InsightGroup {
  id: string; key: Record<string, string | null>; survey_id: string; survey_title: string;
  schema_id: string; schema_version: number; item_id: string; item_label: string;
  category: string; location: string | null; opinion_count: number; conversation_count: number;
  candidate_ids: string[]; representative_quotes: SourceQuote[]; latest_at: string;
  sentiments: Record<string, number>; improvement_issue_ids: string[];
  grouping_kind: "location_label" | "missing_location"; grouping_note: string;
  original_locations: string[]; reviewed_location_labels: string[];
}
export interface ImprovementIssue {
  id: string; title: string; status: string; note: string; group_key: Record<string, string | null>;
  assignee_id?: string | null; assignee_name?: string | null;
  candidate_ids: string[]; created_at: string; updated_at: string; revision: number;
  history: {
    created_at: string; note?: string; actor_display_name?: string;
    before?: { status?: string; title?: string; note?: string; assignee_id?: string | null };
    after?: { status?: string; title?: string; note?: string; assignee_id?: string | null };
  }[];
  source_candidates?: InsightCandidate[]; source_evidence?: SourceQuote[];
  source_snapshots?: { id: string; category: string; location: string | null; location_label?: string | null; summary: string; evidence: { message_id: string; quote: string }[]; revision: number; created_at: string; origin: string }[];
  source_changes?: { candidate_id: string; reasons: string[] }[]; warnings?: string[];
}
export interface Insights {
  filters: Record<string, unknown>; summary: Counts; review_totals: Counts;
  collection: { conversations: number; date_basis: string };
  by_category: Breakdown[]; by_location: Breakdown[]; by_sentiment: Breakdown[];
  timeline: { period: string; opinions: number; conversations: number }[]; granularity: "day" | "week";
  groups: InsightGroup[]; repeated_groups: InsightGroup[]; candidates: InsightCandidate[];
  location_quality: { with_location_label: number; missing_location: number; note: string };
  category_proposals: { suggested_category: string; survey_id: string; schema_id: string; schema_version: number; opinion_count: number; conversation_count: number; candidate_ids: string[] }[];
  tendency: { current_start: string; current_end: string; previous_start: string; previous_end: string; window_days: number; topics: { category: string; current_count: number; previous_count: number; change: number }[]; note: string };
  schema_scope: { schema_ids: string[]; crosses_versions: boolean; notes: string[] | string };
  issues: ImprovementIssue[];
}
export const issueStatusLabel: Record<string, string> = {
  needs_review: "確認待ち", investigating: "調査中", planning: "対応検討中", resolved: "対応済み",
};

export const canUseForIssue = (candidate: InsightCandidate) => candidate.aggregation_status ? ["included", "partial"].includes(candidate.aggregation_status) : candidate.status === "confirmed";
