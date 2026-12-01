import { useEffect, useRef, useState } from 'react';
import { ArrowLeft, ArrowRight, BookOpen, ChevronLeft, ChevronRight, CircleAlert, History, ListChecks, RefreshCw } from 'lucide-react';
import { api, type Survey } from '../api';
import { StaffToolButton } from './StaffToolButton';
import { openOps, opsHref, readOpsScope, type OpsPanel, type OpsScope } from './opsNavigation';
import './diagnostics.css';

type Trace = { trace_id: string; span_id: string; parent_id: string | null; subject: string | null;
  name: string; started_at: number; duration_ms: number; outcome: string; status?: string;
  attributes: Record<string, string | number> };
type Metric = { name: string; task: string | null; model: string | null; effort: string | null; prompt_version?: string | null;
  count: number; outcomes: Record<string, number>; reasons: Record<string, number>; p50_ms: number | null; p95_ms: number | null;
  queue_p95_ms: number | null; retried: number; token_usage_known: number; estimate_known: number; estimate_usd: number | null;
  input_tokens?: number | null; output_tokens?: number | null; cached_tokens?: number | null;
  reserved_usd?: number | null; reservation_known?: number };
type CurrentDocument = { source_id: string; revision_id: string; revision: number; version?: number; title: string; effective_to: string };
type CurrentJob = { job_id: string; task: string; state: string; survey_id: string | null; conversation_id: string | null;
  updated_at?: number | string; reason?: string | null };
type Page<T> = { items: T[]; total: number; page: number; page_size: number; applicable?: boolean };
type Current = { state: 'attention' | 'clear' | 'partial' | 'unknown'; expired_sources: Page<CurrentDocument>;
  jobs: Page<CurrentJob> & { oldest_waiting_seconds?: number | null }; oldest_waiting_seconds?: number | null };
type Incident = { code: string; count: number; trace_count?: number; latest_at: number; trace_id?: string; assessment: 'later_success' | 'unknown';
  later_success_at?: number | null; task?: string | null; model?: string | null };
type TracePage = Omit<Page<Trace>, 'items'> & { traces: Trace[] };
type Usage = { requests: number; denied: number; token_usage_known: number; estimate_known: number; reservation_known: number;
  input_tokens: number | null; output_tokens: number | null; estimate_usd: number | null; reserved_usd: number | null };
type Overview = { sample_size: number; truncated: boolean; retention_days: number; metrics: Metric[]; traces: Trace[];
  worker: { state: string; age_seconds: number | null; mode?: string };
  activity: { typed_replies: number; routed_to_guidance: number; guidance: number; searched_again: number };
  queue: { task: string; state: string; count: number; oldest_queued_seconds: number | null }[];
  current?: Current; history?: { incidents: Incident[] }; usage?: Usage;
  traces_truncated?: boolean;
  coverage?: { spans: number; unscoped_spans: number; dropped_spans: number; last_write_failure_at: number | null; retention_limited: boolean;
    data_modes?: { demo: number; llm: number; unknown: number } };
  scope?: { since: number; data_as_of: number; hours: number; facility_id: string; survey_id: string | null; subject: string | null } };
type Detail = { spans: Trace[]; truncated: boolean; missing_parents?: number; dropped_spans?: number; incidents?: Omit<Incident, 'count' | 'trace_id'>[] };

const states: Record<string, string> = { ok: '完了', held: '保留', fallback: '代替経路', error: '失敗', skipped: '対象外',
  queued: '待機中', running: '処理中', succeeded: '完了', failed: '失敗', recent: '応答あり', stale: '応答なし',
  unknown: '未確認', attention: '要確認', observed: '記録あり', unobserved: '記録なし' };
const names: Record<string, string> = { 'turn.reply': '来訪者への返答', 'turn.request': '来訪者との対話', 'provider.call': 'モデル実行',
  'provider.denied': '送信前に停止', 'rag.search': '資料検索', 'rag.assess': '根拠判定', 'guidance.verify': '案内と出典の確認',
  'worker.job': '会話後の整理',
  'turn.route': '対話経路の選択', 'turn.receive': '発言の保存', 'turn.save': '返答の保存',
  'conversation.close': '会話終了', 'embedding.query': '検索文のEmbedding', 'guidance': '施設案内', 'guidance.generate': '案内生成',
  'extract.generate': '意見抽出', 'extract.verify': '原文・引用の検査', 'summary.generate': '要約生成', 'summary.verify': '要約の検査',
  'schema.setup': '収集設定', 'schema.propose': '収集項目の提案' };
const tasks: Record<string, string> = { extract: '意見抽出', summary: '要約', schema: '収集設定', dialogue: '対話',
  guidance: '施設案内', topics: '話題の整理' };
const attributeNames: Record<string, string> = { model: 'モデル', effort: '推論強度', task: '用途', prompt_version: 'プロンプト版',
  reason: '理由', route: '対話経路', method: '処理方法', candidates: '検索候補', citations: '出典', attempts: '試行回数',
  queue_ms: '待機時間（ms）', input_tokens: '入力トークン', output_tokens: '出力トークン', estimate_usd: '推定額（USD）',
  reserved_usd: '予約額（USD）' };
const reasons: Record<string, string> = { no_evidence: '案内の根拠なし', no_candidates: '検索候補なし',
  no_searchable_documents: '使える案内資料なし', source_expired: '資料の期限切れ', source_changed: '資料が更新された',
  question_unclear: '追加確認が必要', source_conflict: '資料の記載が不一致', budget_denied: '利用上限',
  timeout: '時間切れ', rate_limit: '接続の混雑', connection_failed: '接続に失敗', connection_timed_out: '接続が時間切れ',
  provider_error: 'モデルのエラー', worker_failure: '会話後の整理に失敗', search_failed: '検索に失敗',
  output_validation: '出力の形式を確認できなかった' };
const incidents: Record<string, string> = { budget_exhausted: '利用上限', ledger_unavailable: '利用台帳を確認できない',
  model_timeout: 'モデル応答の時間切れ', model_unavailable: 'モデルの接続障害', model_invalid_response: 'モデル出力の形式不一致',
  search_unavailable: '資料検索の障害', processing_failed: '処理の失敗', model_unknown: 'モデル処理の障害', approval_denied: '利用承認なし' };
const jobReasons: Record<string, string> = { queued_overdue: '待機が長引いています', lease_expired: '処理の期限切れ',
  lease_unknown: '処理期限を確認できない', generation_paused: '意見整理が停止設定', worker_unconfirmed: '意見整理の応答を確認できない' };
const historyReasons: Record<string, string> = { budget_denied: '利用上限で送信を止めました', ledger_unavailable: '利用台帳を確認できず、モデルに送信していません',
  timeout: 'モデルの応答が時間切れになりました', connection_timed_out: 'モデルとの接続が時間切れになりました',
  connection_failed: 'モデルに接続できませんでした', rate_limit: 'モデル接続先の回数制限に達しました',
  provider_error: 'モデル接続先がエラーを返しました', output_validation: 'モデルの出力形式を確認できませんでした',
  search_failed: '資料検索を完了できませんでした', search_unavailable: '資料検索を利用できませんでした' };
const number = new Intl.NumberFormat('ja-JP', { maximumFractionDigits: 1 });
const usdNumber = new Intl.NumberFormat('en-US', { maximumFractionDigits: 6 });
const usd = (value?: number | null) => value == null ? '不明' : `${usdNumber.format(value)} USD`;
const stamp = (value: number) => new Date(value * 1000).toLocaleString('ja-JP', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' });
const duration = (value: number | null) => value == null ? '未計測' : value >= 1000 ? `${number.format(value / 1000)}秒` : `${number.format(value)} ms`;
const counts = (values: Record<string, number>, labels = states) => Object.entries(values).map(([key, count]) => `${labels[key] ?? key} ${number.format(count)}件`).join(' · ');
const labelFor = (trace: Trace) => names[trace.name] ?? trace.name;
const statusFor = (trace: Trace) => states[trace.status ?? trace.outcome] ?? states[trace.outcome] ?? '未確認';
const failed = (trace: Trace) => (trace.status ?? trace.outcome) === 'error';

function UsageDetails({ usage }: { usage: Usage }) {
  return <details className="ops-usage">
    <summary><span className="ops-summary-icon"><ChevronRight size={17} aria-hidden="true" />利用状況</span>
      <span>{usage.requests > 0 ? <>{number.format(usage.requests)}件{usage.estimate_known > 0 && <> · 推定 {usd(usage.estimate_usd)}</>}</> : '利用記録なし'}</span>
    </summary>
    <dl>
      <div><dt>推定費用</dt><dd>{usd(usage.estimate_usd)}{usage.estimate_known > 0 && <small>取得済み {number.format(usage.estimate_known)}/{number.format(usage.requests)}件</small>}</dd></div>
      <div><dt>予約額</dt><dd>{usd(usage.reserved_usd)}{usage.reservation_known > 0 && <small>取得済み {number.format(usage.reservation_known)}/{number.format(usage.requests)}件</small>}</dd></div>
      <div><dt>取得したトークン</dt><dd>{usage.input_tokens == null || usage.output_tokens == null ? '不明' : <>入力 {number.format(usage.input_tokens)} · 出力 {number.format(usage.output_tokens)}</>}
        {usage.token_usage_known > 0 && <small>{number.format(usage.token_usage_known)}/{number.format(usage.requests)}件</small>}</dd></div>
      {usage.denied > 0 && <div><dt>送信前に停止</dt><dd>{number.format(usage.denied)}件</dd></div>}
    </dl>
    <p>請求額は契約先で確認してください。</p>
  </details>;
}

function Metrics({ overview }: { overview: Overview }) {
  const modes = overview.coverage?.data_modes;
  return <>
    <p className="ops-note">{number.format(overview.sample_size)}工程 · 保存 {overview.retention_days}日間{overview.truncated && ' · 一部の記録を集計'}{overview.coverage?.retention_limited && ' · 保存期間内のみ'}</p>
    {modes && overview.sample_size > 0 && <p className="ops-note">記録時の設定 · {counts(Object.fromEntries(Object.entries(modes).filter(([, count]) => count > 0)), { demo: '模擬', llm: '実AI設定', unknown: '設定不明' })}</p>}
    {overview.coverage?.unscoped_spans ? <p className="ops-note">調査を特定できない工程 {number.format(overview.coverage.unscoped_spans)}件</p> : null}
    {overview.coverage?.dropped_spans ? <p className="ops-note">記録上限に達した工程 {number.format(overview.coverage.dropped_spans)}件</p> : null}
    {overview.activity.typed_replies > 0 && <p className="ops-note">文章での返答 {number.format(overview.activity.typed_replies)}件 · 施設案内へ {number.format(overview.activity.routed_to_guidance)}件</p>}
    {overview.activity.guidance > 0 && <p className="ops-note">施設案内 {number.format(overview.activity.guidance)}件 · 再検索 {number.format(overview.activity.searched_again)}件</p>}
    {overview.metrics.length === 0 ? <p className="ops-note">この範囲の工程は未観測です。</p> : <div className="ops-table" tabIndex={0} aria-label="工程別集計">
      <table><thead><tr><th scope="col">工程</th><th scope="col">件数・状態</th><th scope="col">中央値 / 95パーセンタイル</th><th scope="col">利用・内訳</th></tr></thead>
        <tbody>{overview.metrics.map(row => <tr key={JSON.stringify([row.name, row.task, row.model, row.effort, row.prompt_version])}>
          <th scope="row">{names[row.name] ?? row.name}<small>{[row.task && (tasks[row.task] ?? row.task), row.model, row.effort, row.prompt_version].filter(Boolean).join(' · ')}</small></th>
          <td>{number.format(row.count)}件<small>{counts(row.outcomes)}</small>{row.retried > 0 && <small>複数試行 {row.retried}件</small>}</td>
          <td>{duration(row.p50_ms)} / {duration(row.p95_ms)}{row.queue_p95_ms != null && <small>待機の95パーセンタイル {duration(row.queue_p95_ms)}</small>}</td>
          <td>{counts(row.reasons, reasons)}{row.name === 'provider.call' && <small>推定 {usd(row.estimate_usd)} · 予約 {usd(row.reserved_usd)}</small>}</td>
        </tr>)}</tbody>
      </table>
    </div>}
  </>;
}

function TraceDetail({ detail, traceId, onSubject }: { detail: Detail; traceId: string; onSubject: (subject: string) => void }) {
  const start = Math.min(...detail.spans.map(row => row.started_at));
  const end = Math.max(1, ...detail.spans.map(row => (row.started_at - start) * 1000 + row.duration_ms));
  const subject = detail.spans.find(row => row.subject)?.subject;
  return <>
    <div className="ops-inspection-meta">
      <p className="ops-note">{detail.spans.length}工程{detail.truncated && ' · 一部を表示'}</p>
      {subject && <button type="button" className="text-button" onClick={() => onSubject(subject)}>同じ会話の処理を見る <ArrowRight size={15} aria-hidden="true" /></button>}
    </div>
    {!!detail.missing_parents && <p className="ops-note">範囲外または未記録の親工程 {detail.missing_parents}件</p>}
    {!!detail.dropped_spans && <p className="ops-note">記録上限に達した工程 {detail.dropped_spans}件</p>}
    <ol className="ops-timeline">
      {detail.spans.map(row => <li key={row.span_id}>
        <div className="ops-timeline-label"><strong>{labelFor(row)}</strong><span className={failed(row) ? 'ops-error-label' : ''}>{statusFor(row)}</span><time>{duration(row.duration_ms)}</time></div>
        <div className="ops-timeline-track" aria-hidden="true"><span style={{ left: `${(row.started_at - start) * 100000 / end}%`, width: `max(2px, ${row.duration_ms * 100 / end}%)` }} /></div>
        {Object.keys(row.attributes).length > 0 && <details className="ops-trace-attributes">
          <summary>記録の詳細</summary><dl>{Object.entries(row.attributes).map(([key, value]) => <div key={key}>
            <dt>{attributeNames[key] ?? key}</dt><dd>{key === 'reason' && typeof value === 'string' ? reasons[value] ?? value : value}</dd></div>)}</dl>
        </details>}
      </li>)}
    </ol>
    <details className="ops-trace-id"><summary>トレースID</summary><code>{traceId}</code></details>
  </>;
}


function useOpsRequest<T>(path: string, revision: number) {
  const [result, setResult] = useState<{ path: string; revision: number; data?: T; failed?: boolean }>();
  useEffect(() => {
    if (!path) return;
    const request = new AbortController();
    void api<T>(path, 'GET', undefined, request.signal).then(data => {
      if (!request.signal.aborted) setResult({ path, revision, data });
    }).catch(() => {
      if (!request.signal.aborted) setResult({ path, revision, failed: true });
    });
    return () => request.abort();
  }, [path, revision]);
  return result?.path === path && result.revision === revision ? result : undefined;
}

const panels = [
  { id: 'documents', label: '案内資料', icon: BookOpen },
  { id: 'jobs', label: '意見整理', icon: ListChecks },
  { id: 'history', label: '処理履歴', icon: History },
] as const;

const waitLabel = (seconds?: number | null) => seconds == null ? '' : seconds >= 3600 ? `${Math.floor(seconds / 3600)}時間` : seconds >= 60 ? `${Math.floor(seconds / 60)}分` : `${Math.floor(seconds)}秒`;

function Pager({ page, pageSize, total, onPage }: { page: number; pageSize: number; total: number; onPage: (page: number) => void }) {
  const last = Math.max(1, Math.ceil(total / pageSize));
  if (last === 1 && page <= 1) return null;
  return <nav className="ops-pager" aria-label="ページ移動">
    <StaffToolButton label="前のページ" icon={ChevronLeft} disabled={page <= 1} onClick={() => onPage(Math.min(last, page - 1))} />
    <span>{page} / {last}</span>
    <StaffToolButton label="次のページ" icon={ChevronRight} disabled={page >= last} onClick={() => onPage(page + 1)} />
  </nav>;
}

function targetHref(path: string, scope: OpsScope, fields: Record<string, string>) {
  const query = new URLSearchParams({ ...(scope.survey ? { survey_id: scope.survey } : {}), ...fields, return_to: opsHref(scope) });
  return `${path}?${query}`;
}

function DocumentList({ page, scope, onPage }: { page: Page<CurrentDocument>; scope: OpsScope; onPage: (page: number) => void }) {
  if (page.applicable === false) return <p className="ops-note">案内資料は施設全体で確認できます。</p>;
  return <>
    {page.items.length ? <ul className="ops-data-list">{page.items.map(item => <li key={item.source_id}>
      <a className="ops-row" href={targetHref('/admin/knowledge', scope, { source_id: item.source_id, revision_id: item.revision_id, freshness: 'expired' })}>
        <span><strong>{item.title}</strong><small>{item.version != null ? `第${item.version}版 · ` : ''}{item.effective_to}まで</small></span><ChevronRight size={17} aria-hidden="true" />
      </a>
    </li>)}</ul> : <p className="ops-note">{page.total ? 'このページに資料はありません。' : '現在、期限切れの案内資料はありません。'}</p>}
    {page.total > 1 && <a className="text-button ops-target-link" href={targetHref('/admin/knowledge', scope, { freshness: 'expired' })}>期限切れの資料だけを見る<ChevronRight size={16} aria-hidden="true" /></a>}
    <Pager page={page.page} pageSize={page.page_size} total={page.total} onPage={onPage} />
  </>;
}

function JobList({ page, scope, onPage }: { page: Page<CurrentJob>; scope: OpsScope; onPage: (page: number) => void }) {
  return <>
    {page.items.length ? <ul className="ops-data-list">{page.items.map(item => {
      const label = tasks[item.task] ?? '意見整理';
      const content = <span><strong>{label}</strong><small>{states[item.state] ?? '未確認'}{item.reason && jobReasons[item.reason] && ` · ${jobReasons[item.reason]}`}</small></span>;
      return <li key={item.job_id}>{item.survey_id && item.conversation_id ? <a className="ops-row"
        href={targetHref('/admin/conversations', scope, { survey_id: item.survey_id, conversation_id: item.conversation_id, ops_job: item.job_id })}>
        {content}<ChevronRight size={17} aria-hidden="true" />
      </a> : <div className="ops-row">{content}</div>}</li>;
    })}</ul> : <p className="ops-note">{page.total ? 'このページに処理はありません。' : '現在、確認が必要な意見整理はありません。'}</p>}
    <Pager page={page.page} pageSize={page.page_size} total={page.total} onPage={onPage} />
  </>;
}

export default function DiagnosticsPage({ surveys }: { surveys: Pick<Survey, 'id' | 'title'>[] }) {
  const [scope, setScope] = useState(() => readOpsScope(new URLSearchParams(location.search)));
  const [revision, setRevision] = useState(0);
  const [compact, setCompact] = useState(() => window.matchMedia('(max-width: 900px)').matches);
  const [autoPanel, setAutoPanel] = useState(true);
  const heading = useRef<HTMLHeadingElement>(null);
  const rows = useRef<Partial<Record<OpsPanel, HTMLElement | null>>>({});
  const previous = useRef<OpsScope | null>(null);
  const historyOpener = useRef('');

  useEffect(() => {
    const media = window.matchMedia('(max-width: 900px)');
    const resize = () => setCompact(media.matches);
    media.addEventListener('change', resize);
    return () => media.removeEventListener('change', resize);
  }, []);

  useEffect(() => {
    const sync = () => setScope(readOpsScope(new URLSearchParams(location.search)));
    window.addEventListener('popstate', sync);
    window.addEventListener('rdp:navigate', sync);
    return () => { window.removeEventListener('popstate', sync); window.removeEventListener('rdp:navigate', sync); };
  }, []);
  useEffect(() => {
    const before = previous.current;
    previous.current = scope;
    if (scope.view && (scope.view !== before?.view || scope.trace !== before?.trace)) {
      const opener = before?.trace && !scope.trace ? document.getElementById(historyOpener.current) : null;
      if (opener) opener.focus();
      else {
        heading.current?.focus({ preventScroll: true });
        if (window.matchMedia('(max-width: 900px)').matches) heading.current?.scrollIntoView({ block: 'start' });
      }
    } else if (!scope.view && before?.view) rows.current[before.view]?.focus();
  }, [scope]);

  const change = (next: Partial<OpsScope>) => openOps(scope, next);
  const currentParams = new URLSearchParams();
  if (scope.survey) currentParams.set('survey_id', scope.survey);
  const historyParams = new URLSearchParams(currentParams);
  historyParams.set('hours', String(scope.hours));
  if (scope.subject) historyParams.set('subject', scope.subject);
  const current = useOpsRequest<Overview>(`/ops?${new URLSearchParams({ hours: '24', ...Object.fromEntries(currentParams) })}`, revision);
  const useDefaultHistory = scope.hours === 24 && !scope.subject;
  const historic = useOpsRequest<Overview>(scope.view === 'history' && !useDefaultHistory ? `/ops?${historyParams}` : '', revision);
  const historyOverview = (useDefaultHistory ? current : historic)?.data;
  const data = current?.data?.current;
  const docCount = data?.expired_sources.applicable === false ? undefined : data?.expired_sources.total;
  const jobCount = data?.jobs.total;
  const view = scope.view || (compact || !autoPanel ? '' : docCount ? 'documents' : jobCount ? 'jobs' : '');
  const visibleScope: OpsScope = { ...scope, view };
  const closePanel = () => {
    setAutoPanel(false);
    change({ view: '', page: 1 });
    if (!scope.view && view) requestAnimationFrame(() => rows.current[view]?.focus());
  };
  const paging = { page: String(scope.page), page_size: '15' };
  const documentPath = view === 'documents' ? `/ops/current/documents?${new URLSearchParams({ ...Object.fromEntries(currentParams), ...paging })}` : '';
  const jobPath = view === 'jobs' ? `/ops/current/jobs?${new URLSearchParams({ ...Object.fromEntries(currentParams), ...paging })}` : '';
  const traceParams = new URLSearchParams(historyParams);
  traceParams.set('status', scope.status);
  if (scope.incident) traceParams.set('incident', scope.incident);
  const tracesPath = scope.view === 'history' && !scope.trace ? `/ops/traces?${new URLSearchParams({ ...Object.fromEntries(traceParams), ...paging })}` : '';
  const documents = useOpsRequest<Page<CurrentDocument>>(documentPath, revision);
  const jobs = useOpsRequest<Page<CurrentJob>>(jobPath, revision);
  const traces = useOpsRequest<TracePage>(tracesPath, revision);
  const detail = useOpsRequest<Detail>(scope.trace ? `/ops/traces/${encodeURIComponent(scope.trace)}?${traceParams}` : '', revision);
  const wait = waitLabel(data?.jobs.oldest_waiting_seconds ?? data?.oldest_waiting_seconds);
  const summaryState = current?.failed || data?.state === 'unknown' ? '現在の状況を確認できません' :
    data?.state === 'partial' ? '状況の一部を確認できません' : data?.state === 'clear' ? '確認が必要な項目はありません' : '';
  const chooseTrace = (id: string, opener?: HTMLButtonElement) => {
    historyOpener.current = opener?.id ?? '';
    change({ trace: id });
  };
  const loading = (failed?: boolean, text = '取得中') => <p className={failed ? 'ops-error-label' : 'ops-note'} role={failed ? 'alert' : 'status'}>
    {failed ? '記録を読み込めませんでした。' : text}
  </p>;
  const timelineReasons = detail?.data?.spans.map(span => typeof span.attributes.reason === 'string' ? historyReasons[span.attributes.reason] : undefined).filter(Boolean) ?? [];
  const detailIncidents = detail?.data?.incidents ?? [];
  const showIncidentNames = !timelineReasons.length || new Set(detailIncidents.map(item => item.code)).size > 1;
  const currentSection = panels.find(panel => panel.id === view);

  return <div className="ops-page">
    <div className="ops-toolbar">
      <label>調査 <select value={scope.survey} onChange={event => change({ survey: event.target.value, subject: '', trace: '', page: 1 })}>
        <option value="">施設全体</option>{surveys.map(item => <option value={item.id} key={item.id}>{item.title}</option>)}
      </select></label>
      <StaffToolButton label="運用状況を更新" icon={RefreshCw} onClick={() => setRevision(value => value + 1)} />
    </div>
    <div className={`ops-layout${view ? ' has-detail' : ''}`}>
      <div className="ops-list">
        {summaryState ? <p className="ops-note" role={current?.failed ? 'alert' : undefined}>{summaryState}</p> : !current && loading(false, '現在の状況を取得中')}
        <ul className="ops-work-rows" aria-label="運用項目">
          {panels.map(({ id, label, icon: Icon }) => {
            const count = id === 'documents' ? docCount : id === 'jobs' ? jobCount : undefined;
            const description = id === 'documents' ? count ? '有効期限切れ' : count === 0 && data?.state !== 'unknown' && data?.state !== 'partial' ? '確認が必要な資料なし' : '' :
              id === 'jobs' ? count ? wait ? `待機中 · 最長${wait}` : '確認が必要な処理' : count === 0 && data?.state !== 'unknown' && data?.state !== 'partial' ? '確認が必要な処理なし' : '' : '';
            const document = id === 'documents' && docCount === 1 ? data?.expired_sources.items[0] : undefined;
            const summary = <>
              <Icon size={19} aria-hidden="true" /><span><strong>{label}</strong>{description && <small>{description}</small>}</span>
              {!!count && <span className="ops-count">{number.format(count)}件{id === 'jobs' && 'の処理'}</span>}<ChevronRight size={17} aria-hidden="true" />
            </>;
            return <li key={id}>{document ? <a className="ops-row" ref={link => { rows.current[id] = link; }} aria-current={view === id ? 'true' : undefined}
              href={targetHref('/admin/knowledge', { ...scope, view: 'documents', page: 1, trace: '' },
                { source_id: document.source_id, revision_id: document.revision_id, freshness: 'expired' })}>{summary}</a> :
              <button type="button" className="ops-row" ref={button => { rows.current[id] = button; }} aria-pressed={view === id}
                aria-controls={view === id ? 'ops-section' : undefined} onClick={() => change({ view: id, page: 1, trace: '' })}>{summary}</button>}
            </li>;
          })}
        </ul>
      </div>
      {currentSection && <section className="ops-section" id="ops-section" aria-label={currentSection.label} onKeyDown={event => {
        if (event.key !== 'Escape' || event.defaultPrevented) return;
        event.preventDefault(); if (scope.trace) change({ trace: '' }); else closePanel();
      }}>
        <div className="ops-section-heading">
          <h2 ref={heading} tabIndex={-1}>{scope.trace ? '個別処理' : currentSection.label}</h2>
          <StaffToolButton label={scope.trace ? '処理履歴へ戻る' : '一覧へ戻る'} icon={ArrowLeft} onClick={() => { if (scope.trace) change({ trace: '' }); else closePanel(); }} />
        </div>
        {view === 'documents' && (documents?.data ? <DocumentList page={documents.data} scope={visibleScope} onPage={page => change({ view, page })} /> : loading(documents?.failed))}
        {view === 'jobs' && (jobs?.data ? <JobList page={jobs.data} scope={visibleScope} onPage={page => change({ view, page })} /> : loading(jobs?.failed))}
        {scope.view === 'history' && <>
          <div className="ops-history-filters">
            <label>期間 <select value={scope.hours} onChange={event => change({ hours: Number(event.target.value), trace: '', page: 1 })}>
              <option value={1}>直近1時間</option><option value={24}>直近24時間</option><option value={168}>直近7日間</option>
            </select></label>
            <label>結果 <select value={scope.status} onChange={event => change({ status: event.target.value as OpsScope['status'], incident: '', trace: '', page: 1 })}>
              <option value="all">すべて</option><option value="failed">失敗</option><option value="held">保留</option>
            </select></label>
          </div>
          {scope.incident && <div className="ops-subject"><span>{incidents[scope.incident] ?? '処理の記録'}</span><button type="button" className="text-button" aria-label="障害の絞り込みを解除" onClick={() => change({ incident: '', page: 1, trace: '' })}>解除</button></div>}
          {scope.subject && <div className="ops-subject"><span>同じ会話を表示中</span><button type="button" className="text-button" aria-label="会話の絞り込みを解除" onClick={() => change({ subject: '', page: 1, trace: '' })}>解除</button></div>}
          {scope.trace ? <>
            {detail?.data ? <>
              {timelineReasons.length > 0 && <ul className="ops-notices">{[...new Set(timelineReasons)].map(reason => <li key={reason}><CircleAlert size={16} aria-hidden="true" />{reason}</li>)}</ul>}
              {detailIncidents.length > 0 ? <ul className="ops-notices">{detailIncidents.map((item, index) => <li key={`${item.code}/${index}`}>
                {showIncidentNames && `${incidents[item.code] ?? '処理の記録'} · `}{item.assessment === 'later_success' ?
                  `同じ設定の後続処理で成功${item.later_success_at ? `（${stamp(item.later_success_at)}）` : ''}。元の会話の結果は別途確認してください。` :
                  'その後の状況は未確認です。'}</li>)}</ul> : detail.data.spans.some(failed) && <p className="ops-note">その後の状況は未確認です。</p>}
              <details className="ops-trace-technical"><summary>記録の詳細</summary><TraceDetail detail={detail.data} traceId={scope.trace} onSubject={subject => change({ subject, page: 1, trace: '' })}/></details>
            </> : loading(detail?.failed)}
          </> : <>
            {scope.status !== 'held' && !scope.incident && !!historyOverview?.history?.incidents.length && <ul className="ops-notices ops-history-incidents">{historyOverview.history.incidents.map(item => {
              const multiple = (item.trace_count ?? item.count) > 1;
              const description = multiple ? `${number.format(item.count)}件 · 該当する処理を見る` :
                `${number.format(item.count)}件 · ${item.assessment === 'later_success' ? '後続の成功記録あり' : 'その後は未確認'}`;
              return <li key={item.code}>{item.trace_id ? <button id={`ops-incident-${item.code}`} type="button" className="ops-row" onClick={event => {
                if (multiple) change({ incident: item.code, status: 'failed', page: 1 });
                else chooseTrace(item.trace_id!, event.currentTarget);
              }}><span><strong>{incidents[item.code] ?? '処理の記録'}</strong><small>{description}</small></span><ChevronRight size={17} aria-hidden="true" />
              </button> : <p>{incidents[item.code] ?? '処理の記録'} {number.format(item.count)}件</p>}</li>;
            })}</ul>}
            {!traces?.data ? loading(traces?.failed) : <>
              {traces.data.traces.length ? <ul className="ops-data-list">{traces.data.traces.map(trace => <li key={trace.trace_id}>
                <button id={`ops-trace-${trace.trace_id}`} type="button" className="ops-row" onClick={event => chooseTrace(trace.trace_id, event.currentTarget)}>
                  <span><strong>{names[trace.name] ?? '処理の記録'}</strong><small>{stamp(trace.started_at)}</small></span><span className={statusFor(trace) === '失敗' ? 'ops-error-label' : 'ops-note'}>{statusFor(trace)}</span><ChevronRight size={17} aria-hidden="true" />
                </button></li>)}</ul> : <p className="ops-note">この範囲の処理記録はありません。</p>}
              <Pager page={traces.data.page} pageSize={traces.data.page_size} total={traces.data.total} onPage={page => change({ page })} />
            </>}
            {historyOverview && <details className="ops-trace-technical"><summary>集計と利用状況</summary>
              {historyOverview.usage && <UsageDetails usage={historyOverview.usage} />}
              <Metrics overview={historyOverview} />
            </details>}
          </>}
        </>}
      </section>}
    </div>
  </div>;
}
