import type { VoiceTuning } from "./voice/localSpeech";

export interface Field {
  id: string;
  label: string;
  type: "string" | "number" | "boolean" | "enum";
  options: string[];
  required: boolean;
  confirmation_rule: string;
}
export interface Schema {
  id: string;
  survey_id: string;
  version: number;
  status: "draft" | "confirmed" | "active";
  activated_by?: 'system' | 'operator';
  opening_prompt?: string;
  follow_up_policy?: string;
  origin?: string | null;
  fields: Field[];
  categories: string[];
  created_at: string;
}
export interface VisitorPresentation {
  voice_mode: 'device' | 'browser' | 'voicevox';
  speaker_id?: number | null;
  voice_tuning?: VoiceTuning;
  background: 'coastal' | 'neutral';
  vrm_mode: 'device' | 'guide' | 'asset';
  asset_url?: string;
}
export interface VisitorCharacter {
  display_name: string;
  opening_text: string;
  presentation?: VisitorPresentation;
}
export interface Survey {
  id: string;
  facility_id?: string;
  title: string;
  purpose: string;
  collection_targets: string;
  reference_material: string;
  created_at: string;
  active_schema_id: string | null;
  character?: VisitorCharacter;
  schemas: Schema[];
  setup?: {origin:string;activated_by:string;state:string;notice?:string|null};
}
export interface Message {
  id: string;
  role: "user" | "assistant";
  client_message_id?: string;
  in_reply_to?: string;
  text: string;
  created_at: string;
  interaction?: 'acknowledge'|'clarify'|'thanks'|'closing';
  presentation?: import('./avatar/presentation').Presentation;
  reply_state?: 'running'|'succeeded'|'failed';
  reply_attempts?: number;
  reply_error?: string|null;
  knowledge_references?: import('./admin/KnowledgeReferences').KnowledgeReference[];
  knowledge_notices?: string[];
}
export interface ConfirmationPoint {
  kind:
    | "location"
    | "contradiction"
    | "detail"
    | "classification"
    | "uncertainty";
  question: string;
  audience?: "visitor" | "reviewer";
  resolution?: "open" | "answered" | "unknown" | "declined";
  evidence: { message_id: string; quote: string }[];
}
export interface ObservationAttribute {
  name: string;
  label: string;
  value: string | number | boolean;
  raw_text: string;
  unit: string | null;
  approximate: boolean;
  evidence: {message_id: string; quote: string}[];
}
export interface Candidate {
  id: string;
  conversation_id: string;
  schema_id: string;
  item_id: string;
  category: string;
  value: string | number | boolean | null;
  summary: string;
  location: string | null;
  location_label?: string | null;
  sentiment: string;
  evidence: { message_id: string; quote: string }[];
  needs_confirmation: boolean;
  validation_issues: string[];
  suggested_category: string | null;
  confirmation_points?: ConfirmationPoint[];
  origin: string;
  status: string;
  revision: number;
  created_at: string;
  updated_at: string;
  ai_proposal: Record<string, unknown>;
  history: Record<string, unknown>[];
  aggregation_status?: 'included'|'partial'|'held'|'excluded';
  human_review?: 'unreviewed'|'edited'|'verified'|'excluded'|'legacy_recorded';
  review_reasons?: {code:string;message:string}[];
  kind?: string;
  information_type?: 'experience'|'appreciation'|'problem'|'improvement_request'|'inquiry'|'social'|'correction'|'context';
  information_type_basis?: string;
  attributes?: ObservationAttribute[];
  quarantined_attributes?: (ObservationAttribute & {validation_issues?: string[]})[];
  quarantined_confirmation_points?: ConfirmationPoint[];
  field_evidence_issues?: Partial<Record<'location' | 'value', string>>;
  checked_field_sources?: Partial<Record<'location' | 'value', 'quoted' | 'staff_edit'>>;
}
export const informationTypeLabel: Record<string, string> = { experience:'体験', appreciation:'良かった体験', problem:'困りごとの報告', improvement_request:'改善の要望', inquiry:'施設案内への問い合わせ', social:'挨拶・雑談', correction:'訂正・言い直し', context:'状況・補足' };
export const observationKindLabel: Record<string, string> = { appreciation:'良かった体験', problem:'困りごとの報告', request:'改善の要望', inquiry:'施設案内への問い合わせ', social:'挨拶・雑談', correction:'訂正・言い直し', context:'状況・補足' };
export interface Conversation {
  id: string;
  survey_id: string;
  schema_id: string;
  status: string;
  created_at: string;
  messages: Message[];
  character?: VisitorCharacter;
  candidates: Candidate[];
  warnings?: string[];
  extraction_issues?: string[];
  extraction_warnings?: string[];
  processing_status?: 'not_started'|'queued'|'running'|'organized'|'failed';
  processing_job_id?: string;
  response_error?: string|null;
}
export interface Stats {
  conversations: number;
  opinions: number;
  confirmed: number;
  pending: number;
  on_hold: number;
  rejected: number;
  by_category: { label: string; count: number }[];
  by_location: { label: string; count: number }[];
  confirmed_by_category?: { label: string; count: number }[];
  confirmed_by_location?: { label: string; count: number }[];
}
export interface Fixture {
  id: string;
  title: string;
  messages: string[];
}
export class ApiResponseError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

let csrfToken: string | null = null;
let staffAccessGateway = false;
export function setCsrfToken(token: string | null) { csrfToken = token; }

export async function api<T>(
  path: string,
  method = "GET",
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  let response: Response;
  const visitor = path.startsWith('/visitor/');
  const mutating = !['GET', 'HEAD'].includes(method);
  const staffRequest = !visitor && (csrfToken !== null || path.startsWith('/auth/'));
  const headers = new Headers();
  if (body !== undefined || visitor && mutating) headers.set('Content-Type', 'application/json');
  if (visitor && mutating) headers.set('X-RDP-Visitor', '1');
  if (!visitor && mutating && csrfToken) headers.set('X-RDP-CSRF', csrfToken);
  try {
    response = await fetch("/api" + path, {
      method,
      signal,
      headers,
      redirect: staffRequest ? 'manual' : 'follow',
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new Error(
      "バックエンドに接続できません。起動状態と接続先を確認してください。",
    );
  }
  const mime = response.headers.get('content-type') ?? '';
  if (staffRequest && (response.type === 'opaqueredirect' || response.headers.get('x-rdp-check') === 'access'
      || (response.status === 401 && (!mime.includes('json') || (staffAccessGateway && !response.headers.has('x-rdp-check'))))
      || (response.redirected && mime.includes('text/html')))) {
    const detail = response.status === 403 ? 'この職員用の入口を利用する権限がありません。'
      : response.status === 503 ? '接続の認証を確認できません。少し待ってからもう一度お試しください。'
      : '別のタブで職員用の入口に入り直してから、この画面で操作をもう一度お試しください。';
    throw new ApiResponseError(detail, response.status || 401);
  }
  if (!response.ok) {
    if (response.status === 401 && csrfToken && !visitor && !path.startsWith('/auth/')) {
      window.dispatchEvent(new Event('rdp:staff-session-expired'));
    }
    let detail = "処理に失敗しました。もう一度お試しください。";
    try {
      const data = await response.json();
      detail =
        typeof data.detail === "string"
          ? data.detail
          : JSON.stringify(data.detail ?? data);
    } catch {
      if (visitor && response.status === 401) {
        detail = "接続の認証を確認できませんでした。（HTTP 401）";
      } else if (visitor) {
        detail += `（HTTP ${response.status}）`;
      }
    }
    throw new ApiResponseError(detail, response.status);
  }
  const result = await response.json();
  if (path === '/health') staffAccessGateway = result?.runtime_mode === 'named-staff';
  return result;
}
export const statusLabel: Record<string, string> = {
  pending: "未確認",
  confirmed: "確認済み",
  on_hold: "保留",
  rejected: "却下",
};
export const sentimentLabel: Record<string, string> = {
  positive: "肯定的",
  negative: "課題・要望",
  neutral: "評価なし",
  mixed: "両面あり",
};
export const confirmationKindLabel: Record<string, string> = {
  location: "場所の確認",
  contradiction: "矛盾の確認",
  detail: "詳細の確認",
  classification: "分類の確認",
  uncertainty: "不確実な内容の確認",
};
export const originLabel = (origin: string) =>
  origin === "llm" ? "会話データ" : origin === "codex_cli_chatgpt" ? "検証データ" : origin.startsWith("demo") ? "架空データ" : origin;
export const confirmationResolutionLabel: Record<string, string> = {
  open: "未確認",
  answered: "回答済み・再質問不要",
  unknown: "不明のまま保存",
  declined: "回答辞退・再質問しない",
};
export const dateLabel = (value: string) =>
  new Date(value).toLocaleString("ja-JP", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    timeZone: "Asia/Tokyo",
  });
