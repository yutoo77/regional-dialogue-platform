import { useState } from 'react';
import { api } from '../api';

interface Diagnostics {
  mode: string; generation_enabled: boolean; notice?: string;
  roles: { task: string; valid: boolean; key_configured: boolean; accounting_supported: boolean; error?: string | null;
    settings?: { model: string; reasoning_effort: string | null; max_output_tokens: number; timeout_seconds: number; prompt_version: string } | null }[];
  allowance: { requests_reserved: number; request_limit: number; reserved_usd: number; budget_usd: number } | null;
  by_task: {task:string;requests_reserved:number;reserved_usd:number}[];
  executions: { task: string; state: string; elapsed_ms?: number | null; created_at: string }[];
}
const labels: Record<string, string> = { schema: '収集の準備', dialogue: '来訪者との対話', extract: '情報の整理', summary: '職員向けの要点', knowledge_route: '案内の参照判断' };

export default function LLMDiagnostics() {
  const [data, setData] = useState<Diagnostics | null>(null), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const load = async () => {
    if (busy) return; setBusy(true); setError('');
    try { setData(await api<Diagnostics>('/llm/diagnostics')); }
    catch (reason) { setError(reason instanceof Error ? reason.message : '診断を取得できませんでした。'); }
    finally { setBusy(false); }
  };
  return <details className="device-details llm-diagnostics"><summary>AI接続と処理の診断</summary><p>設定と保存済みの使用記録だけを読みます。この操作で生成APIを呼ぶことはありません。</p><button type="button" className="button secondary" disabled={busy} onClick={() => void load()}>{busy ? '確認中…' : '設定と使用状況を確認'}</button>
    {error && <p role="alert">{error}</p>}{data && <><p>{data.notice || (data.generation_enabled ? '生成の設定は有効です。実行時に共通の回数・費用上限を検査します。' : 'この起動では生成を停止しています。')}</p>
      {data.allowance && <p>予約済み {data.allowance.requests_reserved} / {data.allowance.request_limit}回 · 見積もり予約 ${data.allowance.reserved_usd.toFixed(4)} / ${data.allowance.budget_usd}。予約額は請求実額ではありません。</p>}
      <div className="llm-role-list">{data.roles.map(role => <article key={role.task}><h3>{labels[role.task] || role.task}</h3>{role.valid && role.settings ? <><p>{role.settings.model} · 推論 {role.settings.reasoning_effort || '指定なし'}</p><p>出力上限 {role.settings.max_output_tokens} tokens · 待機上限 {role.settings.timeout_seconds}秒</p><p>{role.key_configured ? '認証設定あり' : '認証設定なし'} · {role.accounting_supported ? '費用上限に対応' : '料金未登録のため送信停止'}</p><p>記録済み {data.by_task.filter(item=>item.task===role.task).reduce((sum,item)=>sum+item.requests_reserved,0)}回 · 予約 ${data.by_task.filter(item=>item.task===role.task).reduce((sum,item)=>sum+item.reserved_usd,0).toFixed(4)}（過去の設定を含む）</p><small>指示の版：{role.settings.prompt_version}</small></> : <p role="alert">{role.error}</p>}</article>)}</div>
      {!!data.executions.length && <details><summary>保存された直近の処理時間</summary>{data.executions.slice(0, 10).map((item, index) => <p key={index}>{labels[item.task] || item.task} · {item.state === 'succeeded' ? '応答取得' : item.state === 'failed' ? '失敗' : '使用量未確定'} · {item.elapsed_ms == null ? '時間未記録' : `${(item.elapsed_ms / 1000).toFixed(2)}秒`}</p>)}<p>過去に時間を記録していない呼出しは推測で補いません。ここで応答を取得したことと、内容が意味的に正しいことは別です。</p></details>}
    </>}</details>;
}
