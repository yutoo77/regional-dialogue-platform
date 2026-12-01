import { useState } from 'react';
import { ChevronDown } from 'lucide-react';
import { counts, duration, names, number, reasons, stamp, tasks, usd } from './opsDisplay';

type Mode = 'demo' | 'llm' | 'unknown';
type Metric = {
  name: string; task: string | null; model: string | null; effort: string | null; prompt_version?: string | null; data_mode?: Mode;
  count: number; outcomes: Record<string, number>; reasons: Record<string, number>; p50_ms: number | null; p95_ms: number | null;
  queue_p95_ms: number | null; queue_known?: number; retried: number;
  token_usage_known: number; estimate_known: number; reservation_known: number;
  estimate_usd?: number | null; reserved_usd?: number | null; input_tokens?: number | null; output_tokens?: number | null;
};
type Usage = {
  requests: number; denied: number; token_usage_known: number; estimate_known: number; reservation_known: number;
  input_tokens: number | null; output_tokens: number | null; cached_tokens?: number | null; reasoning_tokens?: number | null;
  estimate_usd: number | null; reserved_usd: number | null;
};
export type UsageReport = {
  sample_size: number; retention_days: number; metrics: Metric[]; usage: Usage;
  response_latency: { name: 'turn.request'; count: number; p50_ms: number | null; p95_ms: number | null };
  activity: { typed_replies: number; routed_to_guidance: number; guidance: number; searched_again: number };
  coverage: { data_modes: Record<Mode, number>; unscoped_spans: number; dropped_spans: number;
    last_write_failure_at: number | null; retention_limited: boolean };
  scope: { survey_id: string | null; since: number; data_as_of: number };
};

const modeNames: Record<Mode, string> = { llm: '実AI設定', demo: '模擬設定', unknown: '設定不明' };
const coverage = (known: number, total: number) => `取得 ${number.format(known)} / ${number.format(total)}件`;
const tokens = (value?: number | null) => value == null ? '不明' : number.format(value);

function Spend({ usage, partial }: { usage: Usage; partial: boolean }) {
  return <details className="ops-trace-technical ops-analysis-disclosure">
    <summary>利用明細</summary>
    <dl>
      {usage.requests > 0 ? <>
        <div><dt>推定費用</dt><dd>{usd(usage.estimate_usd)}<small>{coverage(usage.estimate_known, usage.requests)}</small></dd></div>
        <div><dt>事前予約額</dt><dd>{usd(usage.reserved_usd)}<small>{coverage(usage.reservation_known, usage.requests)}</small></dd></div>
        <div><dt>トークン</dt><dd>入力 {tokens(usage.input_tokens)} / 出力 {tokens(usage.output_tokens)}<small>{coverage(usage.token_usage_known, usage.requests)}</small></dd></div>
      </> : <div><dt>モデル利用</dt><dd>{partial ? '確認できた呼び出しなし' : '呼び出しなし'}</dd></div>}
      {usage.cached_tokens != null && <div><dt>キャッシュ入力</dt><dd>{tokens(usage.cached_tokens)}</dd></div>}
      {usage.reasoning_tokens != null && <div><dt>推論トークン</dt><dd>{tokens(usage.reasoning_tokens)}</dd></div>}
      <div><dt>送信前に停止</dt><dd>{number.format(usage.denied)}件</dd></div>
    </dl>
    <p className="ops-note">実際の請求額は契約先で確認できます。</p>
  </details>;
}

function MetricRow({ row, scale, modelView, showMode }: { row: Metric; scale: number; modelView: boolean; showMode: boolean }) {
  const label = modelView ? row.model ?? 'モデル不明' : names[row.name] ?? row.name;
  const context = [row.task && (tasks[row.task] ?? row.task), !modelView && row.model, row.effort,
    showMode && modeNames[row.data_mode ?? 'unknown']].filter(Boolean).join(' · ');
  return <li><details className="ops-metric">
    <summary>
      <span className="ops-metric-label"><strong>{label}</strong>{context && <small>{context}</small>}</span>
      <span className="ops-metric-value">{duration(row.p50_ms)} <span>/</span> {duration(row.p95_ms)}</span>
      <ChevronDown size={16} aria-hidden="true"/>
      <span className="ops-measure-track" aria-hidden="true">
        {row.p95_ms != null && <span className="ops-tail" style={{ width: `${100 * row.p95_ms / scale}%` }} />}
        {row.p50_ms != null && <span className="ops-center" style={{ width: `${100 * row.p50_ms / scale}%` }} />}
      </span>
    </summary>
    <dl>
      <div><dt>計測</dt><dd>{number.format(row.count)}件 · {modeNames[row.data_mode ?? 'unknown']}</dd></div>
      <div><dt>処理結果</dt><dd>{counts(row.outcomes)}</dd></div>
      {row.retried > 0 && <div><dt>複数回試行</dt><dd>{number.format(row.retried)}件</dd></div>}
      {Object.keys(row.reasons).length > 0 && <div><dt>理由</dt><dd>{counts(row.reasons, reasons)}</dd></div>}
      {row.name === 'worker.job' && <div><dt>開始までの待機 P95</dt><dd>{duration(row.queue_p95_ms)}{row.queue_known != null && <small>{coverage(row.queue_known, row.count)}</small>}</dd></div>}
      {row.prompt_version && <div><dt>プロンプト版</dt><dd>{row.prompt_version}</dd></div>}
      {modelView && <>
        <div><dt>推定費用</dt><dd>{usd(row.estimate_usd)}<small>{coverage(row.estimate_known, row.count)}</small></dd></div>
        <div><dt>事前予約額</dt><dd>{usd(row.reserved_usd)}<small>{coverage(row.reservation_known, row.count)}</small></dd></div>
        <div><dt>トークン</dt><dd>入力 {tokens(row.input_tokens)} / 出力 {tokens(row.output_tokens)}<small>{coverage(row.token_usage_known, row.count)}</small></dd></div>
      </>}
    </dl>
  </details></li>;
}

function ProcessingTimes({ metrics }: { metrics: Metric[] }) {
  const [group, setGroup] = useState('stages');
  const [all, setAll] = useState(false);
  const modelView = group === 'models';
  const rows = metrics.filter(row => modelView ? row.name === 'provider.call' : row.name !== 'provider.call')
    .sort((left, right) => (right.p95_ms ?? -1) - (left.p95_ms ?? -1) || left.name.localeCompare(right.name));
  const scale = Math.max(1, rows[0]?.p95_ms ?? 0);
  const mixedModes = new Set(rows.map(row => row.data_mode ?? 'unknown')).size > 1;
  return <section className="ops-comparison" aria-label="処理時間">
    <div className="ops-analysis-heading"><h3>処理時間</h3>
      <select aria-label="処理時間の内訳" value={group} onChange={event => { setGroup(event.target.value); setAll(false); }}>
        <option value="stages">工程別</option><option value="models">モデル別</option>
      </select>
    </div>
    {rows.length > 0 ? <>
      <p className="ops-scale-key"><span>P50</span><span>P95</span></p>
      <ul className="ops-metrics-list">{(all ? rows : rows.slice(0, 4)).map(row => <MetricRow
        key={JSON.stringify([row.name, row.model, row.task, row.effort, row.prompt_version, row.data_mode])}
        row={row} scale={scale} modelView={modelView} showMode={mixedModes} />)}</ul>
      {rows.length > 4 && <button className="text-button" type="button" aria-expanded={all} onClick={() => setAll(value => !value)}>
        {all ? '上位4件に戻す' : `残り${number.format(rows.length - 4)}件を表示`}
      </button>}
    </> : <p className="ops-note">この期間の{modelView ? 'モデル実行' : '工程'}は未観測です。</p>}
  </section>;
}

export function OpsUsage({ report }: { report: UsageReport }) {
  const { usage, coverage: observation, response_latency: latency, activity } = report;
  const modes = Object.entries(observation.data_modes).filter(([, count]) => count > 0);
  const missing = !!(observation.dropped_spans || observation.last_write_failure_at || observation.retention_limited ||
    report.scope.survey_id && observation.unscoped_spans);
  return <div className="ops-analysis">
    <div className="ops-analysis-meta"><span>{stamp(report.scope.since)} 〜 {stamp(report.scope.data_as_of)}</span>
      {modes.length > 0 && <span>{modes.map(([mode]) => modeNames[mode as Mode]).join('・')}</span>}</div>
    {missing && <p className="ops-note">集計に含まれない記録があります。</p>}
    {report.sample_size === 0 ? <p className="ops-note">この期間の記録はありません。</p> : <>
      <dl className="ops-totals">
        <div><dt>応答時間 <small>P50</small></dt><dd>{duration(latency.p50_ms)}<small>{duration(latency.p95_ms)} P95 · {number.format(latency.count)}件</small></dd></div>
        <div><dt>モデル利用</dt><dd>{number.format(usage.requests)}<span>件</span></dd></div>
        <div><dt>推定費用</dt><dd>{usage.requests === 0 && !missing ? '対象なし' : usd(usage.estimate_usd)}
          {usage.requests > 0 && <small>{coverage(usage.estimate_known, usage.requests)}</small>}</dd></div>
      </dl>
      <ProcessingTimes metrics={report.metrics} />
      <Spend usage={usage} partial={missing} />
    </>}
    <details className="ops-trace-technical ops-analysis-disclosure"><summary>計測範囲</summary>
      <p className="ops-note">サーバーで会話設定を読み込んだ後から、返答を保存するか処理が失敗するまでを計測します。通信や画面表示の時間は含みません。</p>
      <p className="ops-note">P50は中央値、P95は観測値の95%が収まる時間です。各工程は個別に計測しています。</p>
      <dl>
        <div><dt>保存された工程</dt><dd>{number.format(report.sample_size)}件{modes.map(([mode, n]) => <small key={mode}>{modeNames[mode as Mode]} {number.format(n)}件</small>)}</dd></div>
        {activity.guidance > 0 && <div><dt>施設案内</dt><dd>{number.format(activity.guidance)}件 · 再検索 {number.format(activity.searched_again)}件</dd></div>}
        {activity.typed_replies > 0 && <div><dt>返答の経路</dt><dd>{number.format(activity.typed_replies)}件中、施設案内へ {number.format(activity.routed_to_guidance)}件</dd></div>}
        {!!observation.unscoped_spans && <div><dt>調査不明の工程</dt><dd>{number.format(observation.unscoped_spans)}件</dd></div>}
        {!!observation.dropped_spans && <div><dt>記録上限で欠測</dt><dd>{number.format(observation.dropped_spans)}工程</dd></div>}
        {!!observation.last_write_failure_at && <div><dt>記録の保存失敗</dt><dd>{stamp(observation.last_write_failure_at)}</dd></div>}
        <div><dt>保存期間</dt><dd>{report.retention_days}日{observation.retention_limited && ' · 保持期間内のみを集計'}</dd></div>
      </dl>
    </details>
  </div>;
}
