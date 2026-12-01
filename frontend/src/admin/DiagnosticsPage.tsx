import { useEffect, useRef, useState } from 'react';
import { Activity, ArrowLeft, ArrowRight, ChevronRight, CircleAlert, CircleCheck, RefreshCw } from 'lucide-react';
import { api, type Survey } from '../api';
import './diagnostics.css';

type Trace = { trace_id: string; span_id: string; parent_id: string | null; subject: string | null;
  name: string; started_at: number; duration_ms: number; outcome: string; status?: string;
  attributes: Record<string, string | number> };
type Metric = { name: string; task: string | null; model: string | null; effort: string | null; prompt_version?: string | null;
  count: number; outcomes: Record<string, number>; reasons: Record<string, number>; p50_ms: number | null; p95_ms: number | null;
  queue_p95_ms: number | null; retried: number; token_usage_known: number; estimate_known: number; estimate_usd: number | null;
  input_tokens?: number | null; output_tokens?: number | null; cached_tokens?: number | null;
  reserved_usd?: number | null; reservation_known?: number };
type Alert = { code: string; severity: 'warning' | 'error'; count: number; destination: 'knowledge' | 'review' | 'guide' | 'device'; trace_id?: string };
type Usage = { requests: number; denied: number; token_usage_known: number; estimate_known: number; reservation_known: number;
  input_tokens: number | null; output_tokens: number | null; estimate_usd: number | null; reserved_usd: number | null };
type Bucket = { start: number; count: number; errors: number; held: number };
type Overview = { sample_size: number; truncated: boolean; retention_days: number; metrics: Metric[]; traces: Trace[];
  worker: { state: string; age_seconds: number | null; mode?: string };
  activity: { typed_replies: number; routed_to_guidance: number; guidance: number; searched_again: number };
  queue: { task: string; state: string; count: number; oldest_queued_seconds: number | null }[];
  state?: 'attention' | 'observed' | 'unobserved'; alerts?: Alert[]; data_mode?: string; usage?: Usage; trend?: Bucket[];
  traces_truncated?: boolean;
  coverage?: { spans: number; unscoped_spans: number; dropped_spans: number; last_write_failure_at: number | null; retention_limited: boolean;
    data_modes?: { demo: number; llm: number; unknown: number } };
  scope?: { since: number; data_as_of: number; hours: number; facility_id: string; survey_id: string | null; subject: string | null } };
type Detail = { spans: Trace[]; truncated: boolean; missing_parents?: number; dropped_spans?: number };

const states: Record<string, string> = { ok: '完了', held: '保留', fallback: '代替経路', error: '失敗', skipped: '対象外',
  queued: '待機中', running: '処理中', succeeded: '完了', failed: '失敗', recent: '応答あり', stale: '応答なし',
  unknown: '未確認', attention: '要確認', observed: '記録あり', unobserved: '記録なし' };
const names: Record<string, string> = { 'turn.reply': '来訪者への返答', 'turn.request': '来訪者との対話', 'provider.call': 'モデル実行',
  'provider.denied': '送信前に停止', 'rag.search': '資料検索', 'rag.assess': '根拠判定', 'guidance.verify': '案内と出典の確認',
  'worker.job': '会話後の整理',
  'turn.route': '対話経路の選択', 'turn.receive': '発言の保存', 'turn.save': '返答の保存',
  'conversation.close': '会話終了', 'embedding.query': '検索文のEmbedding', 'guidance': '施設案内', 'guidance.generate': '案内生成',
  'extract.generate': '意見抽出', 'extract.verify': '原文・引用の検査', 'summary.generate': '要約生成', 'summary.verify': '要約の検査' };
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
const alerts: Record<string, string> = { documents_expired: '期限切れの案内資料',
  worker_unconfirmed: '意見整理の応答を確認できません', generation_paused: '意見整理が停止しています',
  jobs_waiting: '意見整理が滞留しています', jobs_failed: '意見整理に失敗しました',
  model_unavailable: 'AIへの接続・処理に失敗しました', budget_exhausted: '利用上限でAI処理を停止しました',
  search_unavailable: '案内資料の検索に失敗しました', processing_failed: '処理が完了しませんでした' };
const destinations = {
  knowledge: { path: '/admin/knowledge', label: '案内資料を見る' },
  review: { path: '/admin/conversations', label: '会話一覧を見る' },
  guide: { path: '/admin/guide', label: '案内役の設定を見る' },
} as const;
const number = new Intl.NumberFormat('ja-JP', { maximumFractionDigits: 1 });
const usdNumber = new Intl.NumberFormat('en-US', { maximumFractionDigits: 6 });
const usd = (value?: number | null) => value == null ? '不明' : `${usdNumber.format(value)} USD`;
const stamp = (value: number) => new Date(value * 1000).toLocaleString('ja-JP', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' });
const duration = (value: number | null) => value == null ? '未計測' : value >= 1000 ? `${number.format(value / 1000)}秒` : `${number.format(value)} ms`;
const counts = (values: Record<string, number>, labels = states) => Object.entries(values).map(([key, count]) => `${labels[key] ?? key} ${number.format(count)}件`).join(' · ');
const labelFor = (trace: Trace) => names[trace.name] ?? trace.name;
const statusFor = (trace: Trace) => states[trace.status ?? trace.outcome] ?? states[trace.outcome] ?? '未確認';
const failed = (trace: Trace) => (trace.status ?? trace.outcome) === 'error';

function Trend({ buckets }: { buckets: Bucket[] }) {
  const [active, setActive] = useState(buckets.length - 1);
  const selected = buckets[active];
  const ceiling = Math.max(1, ...buckets.map(bucket => bucket.count));
  const buttons = useRef<(HTMLButtonElement | null)[]>([]);
  return <section className="ops-activity" aria-labelledby="ops-activity-title">
    <div className="ops-section-head">
      <h2 id="ops-activity-title">処理の推移</h2>
      {selected && <span className="ops-chart-reading">
        <time dateTime={new Date(selected.start * 1000).toISOString()}>{stamp(selected.start)}〜</time>
        <strong>{selected.count > 0 ? `${number.format(selected.count)}件` : '記録なし'}</strong>
        {selected.errors > 0 && <span className="ops-error-label">失敗 {number.format(selected.errors)}件</span>}
        {selected.held > 0 && <span>保留 {number.format(selected.held)}件</span>}
      </span>}
    </div>
    <div className="ops-chart" role="group" aria-label="時間帯ごとの処理数">
      {buckets.map((bucket, index) => <button key={bucket.start} type="button" ref={element => { buttons.current[index] = element; }}
        className="ops-chart-bin" aria-pressed={index === active} tabIndex={index === active ? 0 : -1}
        aria-label={`${stamp(bucket.start)}から、${bucket.count > 0 ? `処理${bucket.count}件、失敗${bucket.errors}件、保留${bucket.held}件` : '記録なし'}`}
        onFocus={() => setActive(index)} onMouseEnter={() => setActive(index)} onClick={() => setActive(index)}
        onKeyDown={event => {
          const next = event.key === 'ArrowLeft' ? index - 1 : event.key === 'ArrowRight' ? index + 1 :
            event.key === 'Home' ? 0 : event.key === 'End' ? buckets.length - 1 : null;
          if (next === null) return;
          event.preventDefault(); buttons.current[Math.max(0, Math.min(next, buckets.length - 1))]?.focus();
        }}>
        <span className="ops-chart-bar" style={{ height: `max(2px, ${bucket.count / ceiling * 100}%)` }}>
          {bucket.errors > 0 && <span className="ops-chart-errors" style={{ height: `${Math.min(bucket.errors, bucket.count) / Math.max(1, bucket.count) * 100}%` }} />}
        </span>
      </button>)}
    </div>
    <div className="ops-chart-axis" aria-hidden="true"><span>{stamp(buckets[0].start)}</span><span>{stamp(buckets.at(-1)!.start)}</span></div>
  </section>;
}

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
          <td>{counts(row.reasons, reasons)}{row.name === 'provider.call' && <small>推定 {usd(row.estimate_usd)} · 予約 {usd(row.reserved_usd)}</small>}
          </td>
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

export default function DiagnosticsPage({ surveys }: { surveys: Pick<Survey, 'id' | 'title'>[] }) {
  const [hours, setHours] = useState(24);
  const [survey, setSurvey] = useState('');
  const [revision, setRevision] = useState(0);
  const [subject, setSubject] = useState<string>();
  const [selected, setSelected] = useState<string>();
  const [overview, setOverview] = useState<Overview>();
  const [detail, setDetail] = useState<Detail>();
  const [error, setError] = useState('');
  const [detailError, setDetailError] = useState('');
  const [problems, setProblems] = useState(false);
  const [technicalOpen, setTechnicalOpen] = useState(false);
  const [runtimeNotice, setRuntimeNotice] = useState<string>();
  const [mode, setMode] = useState<'traces' | 'metrics'>('traces');
  const detailsHeading = useRef<HTMLHeadingElement>(null);
  const traceButton = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    const request = new AbortController();
    setError('');
    setOverview(undefined);
    const query = new URLSearchParams({ hours: String(hours) });
    if (subject) query.set('subject', subject);
    if (survey) query.set('survey_id', survey);
    void api<Overview>(`/ops?${query}`, 'GET', undefined, request.signal)
      .then(next => { if (!request.signal.aborted) setOverview(next); })
      .catch(reason => { if (!request.signal.aborted) setError(reason.message); });
    return () => request.abort();
  }, [hours, subject, survey, revision]);

  useEffect(() => {
    const request = new AbortController();
    setDetail(undefined);
    setDetailError('');
    if (selected) {
      const query = new URLSearchParams();
      if (subject) query.set('subject', subject);
      if (survey) query.set('survey_id', survey);
      const path = `/ops/traces/${encodeURIComponent(selected)}${query.size ? `?${query}` : ''}`;
      void api<Detail>(path, 'GET', undefined, request.signal)
        .then(next => { if (!request.signal.aborted) setDetail(next); })
        .catch(() => { if (!request.signal.aborted) setDetailError('選択した処理記録を読み込めませんでした。'); });
    }
    return () => request.abort();
  }, [selected, survey, subject, revision]);

  function openTrace(traceId?: string, notice?: string) {
    setTechnicalOpen(true);
    setMode('traces');
    setSelected(traceId);
    setRuntimeNotice(notice);
    requestAnimationFrame(() => (traceId ? detailsHeading : traceButton).current?.focus());
  }

  const attention = (overview?.alerts?.length ?? 0) > 0 || overview?.state === 'attention';
  const unobserved = overview?.state === 'unobserved' || overview?.sample_size === 0;
  const StatusIcon = attention ? CircleAlert : unobserved ? Activity : CircleCheck;
  const title = attention ? '対応が必要な項目があります' : unobserved ? 'この期間の処理記録はありません' : '確認した範囲に要対応の項目はありません';
  const traceRows = overview?.traces.filter(row => !problems || failed(row)) ?? [];
  function action(alert: Alert) {
    if (alert.destination === 'device') {
      const notice = alert.code === 'budget_exhausted' ? '利用上限は運用担当者に確認してください。' : 'モデルの接続設定は運用担当者に確認してください。';
      return <button type="button" className="text-button" onClick={() => openTrace(alert.trace_id, notice)}>処理履歴を見る <ArrowRight size={15} aria-hidden="true" /></button>;
    }
    const target = destinations[alert.destination];
    if (!target) return <button type="button" className="text-button" onClick={() => openTrace(alert.trace_id)}>処理履歴を見る <ArrowRight size={15} aria-hidden="true" /></button>;
    return <a className="text-button" href={survey ? `${target.path}?survey_id=${encodeURIComponent(survey)}` : target.path}>{target.label}<ArrowRight size={15} aria-hidden="true" /></a>;
  }

  return <div className="ops-page">
    <div className="ops-filters">
      <label>期間 <select value={hours} onChange={event => { setSelected(undefined); setRuntimeNotice(undefined); setHours(Number(event.target.value)); }}>
        <option value={1}>直近1時間</option><option value={24}>直近24時間</option><option value={168}>直近7日間</option>
      </select></label>
      <label>調査 <select value={survey} onChange={event => { setSelected(undefined); setRuntimeNotice(undefined); setSubject(undefined); setSurvey(event.target.value); }}>
        <option value="">施設全体</option>{surveys.map(item => <option value={item.id} key={item.id}>{item.title}</option>)}
      </select></label>
      <button type="button" className="text-button ops-refresh" onClick={() => setRevision(value => value + 1)}><RefreshCw size={16} aria-hidden="true" />更新</button>
    </div>
    {subject && <div className="ops-conversation-filter">同じ会話の処理を表示中 <button type="button" className="text-button" onClick={() => setSubject(undefined)}>絞り込みを解除</button></div>}
    {error && <p role="alert" className="ops-error-label">{error}</p>}
    {!overview && !error && <p role="status" className="ops-note">運用記録を取得しています</p>}
    {overview && <>
      <section className="ops-overview" aria-labelledby="ops-status-title" data-state={attention ? 'attention' : unobserved ? 'unobserved' : 'observed'}>
        <div className="ops-status"><StatusIcon size={23} aria-hidden="true" /><div>
          <h2 id="ops-status-title">{title}</h2>
          <p>{survey ? '選択した調査' : '施設全体'}{overview.data_mode === 'demo' && ' · 現在: 模擬モード'}</p>
          {overview.coverage?.last_write_failure_at != null && <p>一部の運用記録を保存できませんでした。</p>}
        </div></div>
        {overview.alerts?.length ? <ul className="ops-alerts">{overview.alerts.map((alert, index) => <li key={`${alert.code}/${index}`}>
          <CircleAlert size={17} aria-hidden="true" className={alert.severity === 'error' ? 'ops-error-label' : 'ops-warning-label'} />
          <span>{alerts[alert.code] ?? '運用記録の確認が必要です'}{alert.count > 0 && <small>{number.format(alert.count)}件</small>}</span>
          {action(alert)}
        </li>)}</ul> : null}
      </section>
      {overview.trend?.some(bucket => bucket.count > 0) && <Trend key={`${hours}/${survey}/${subject ?? ''}`} buckets={overview.trend} />}
      {overview.usage && <UsageDetails usage={overview.usage} />}
      <details className="ops-technical" open={technicalOpen} onToggle={event => setTechnicalOpen(event.currentTarget.open)}>
        <summary><span className="ops-summary-icon"><ChevronRight size={17} aria-hidden="true" />診断の詳細</span></summary>
        <section className="ops-technical-content" aria-label="診断の詳細">
          <div className="ops-tab-buttons" aria-label="診断の表示切替" role="group">
            <button ref={traceButton} type="button" aria-pressed={mode === 'traces'} onClick={() => { setSelected(undefined); setRuntimeNotice(undefined); setMode('traces'); }}>処理履歴</button>
            <button type="button" aria-pressed={mode === 'metrics'} onClick={() => { setRuntimeNotice(undefined); setMode('metrics'); }}>工程別集計</button>
          </div>
          {runtimeNotice && <p className="ops-note">{runtimeNotice}</p>}
          {mode === 'metrics' ? <>
            <Metrics overview={overview} />
            <details className="ops-worker"><summary>集計の見方</summary>
              <p>95パーセンタイルは、処理の95%が収まる時間です。並行する工程の時間は重複します。</p>
            </details>
            <details className="ops-worker"><summary>意見整理の稼働と待機件数</summary>
              <p>運用環境全体の応答 {overview.worker.mode === 'disabled' ? '停止設定' : states[overview.worker.state] ?? '未確認'}{overview.worker.age_seconds != null && ` · 最終応答 ${number.format(overview.worker.age_seconds)}秒前`}</p>
              <p className="ops-note">現在のジョブ · {survey ? '選択した調査' : '施設全体'}</p>
              {overview.queue.length === 0 ? <p className="ops-note">現在の待機・処理記録はありません。</p> : <ul>{overview.queue.map(row => <li key={`${row.task}/${row.state}`}>
                {tasks[row.task] ?? row.task} · {states[row.state] ?? row.state} {number.format(row.count)}件
                {row.oldest_queued_seconds != null && ` · 最長 ${number.format(row.oldest_queued_seconds)}秒`}</li>)}</ul>}
            </details>
          </> : selected ? <div className="ops-inspection">
            <button type="button" className="text-button" onClick={() => { setSelected(undefined); setRuntimeNotice(undefined); requestAnimationFrame(() => traceButton.current?.focus()); }}><ArrowLeft size={15} aria-hidden="true" />処理履歴へ戻る</button>
            <h3 ref={detailsHeading} tabIndex={-1}>個別処理の内訳</h3>
            {detailError && <p role="alert" className="ops-error-label">{detailError}</p>}
            {!detail && !detailError && <p role="status" className="ops-note">処理記録を取得しています</p>}
            {detail && <TraceDetail detail={detail} traceId={selected} onSubject={value => { setSelected(undefined); setRuntimeNotice(undefined); setSubject(value); }} />}
          </div> : <>
            <div className="ops-trace-toolbar"><label><input type="checkbox" checked={problems} onChange={event => setProblems(event.target.checked)} />失敗した処理だけ</label>
              {overview.traces_truncated && <span className="ops-note">最近の記録のみ</span>}</div>
            {traceRows.length === 0 ? <p className="ops-note">この範囲の処理記録はありません。</p> : <ul className="ops-traces">{traceRows.map(trace =>
              <li key={trace.trace_id}><button type="button" onClick={() => openTrace(trace.trace_id)}>
                <span><strong>{labelFor(trace)}</strong><time dateTime={new Date(trace.started_at * 1000).toISOString()}>{stamp(trace.started_at)}</time></span>
                <span className={failed(trace) ? 'ops-error-label' : ''}>{statusFor(trace)}</span><span>{duration(trace.duration_ms)}</span><ChevronRight size={17} aria-hidden="true" />
              </button></li>)}</ul>}
          </>}
        </section>
      </details>
    </>}
  </div>;
}
