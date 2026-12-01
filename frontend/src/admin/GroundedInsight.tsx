import { useRef, useState } from 'react';
import { ArrowRight, LoaderCircle } from 'lucide-react';
import { api, dateLabel } from '../api';
import KnowledgeReferences, { type KnowledgeReference } from './KnowledgeReferences';
import { useStaffAccess } from './StaffAccess';

export interface GroundedClaim {
  id: string; text: string; kind: string; interpretation_type: 'direct' | 'commonality' | 'hypothesis';
  supporting_observation_ids: string[];
  supporting_evidence: { observation_id: string; message_id: string; quote: string }[];
  combined_claim_ids?: string[]; topic_id?: string | null; review_urls?: string[]; knowledge_results?: KnowledgeReference[];
}
export interface SavedInsight {
  state: 'not_requested' | 'queued' | 'running' | 'current' | 'stale' | 'failed';
  origin: 'llm' | 'demo_fixture' | null; claims: GroundedClaim[];
  overview_claim_id?: string; configuration_current?: boolean; generated_at?: string | null; source_fingerprint?: string; notices?: string[];
  postprocessing_status?: 'pending'|'running'|'failed'|'stale'|'succeeded'; postprocessing_job_id?: string | null; processing_notice?: string | null;
}
const kindLabels: Record<string, string> = { overview: '保存時の全体像', positive: '良かった体験', concern: '困りごと・要望', difference: '意見の違い', uncertainty: 'まだ分からないこと', attention: '確かめたい申告', suggestion: '改善検討の材料' };
export const insightStateText: Record<SavedInsight['state'], string> = { not_requested: '文章の整理はまだ実行していません。', queued: '届いた声から要点を整理する順番を待っています。', running: '保存した声をもとに、要点を整理しています。', stale: '根拠の変更を反映する必要があるため、以前の文章は表示していません。', failed: '文章の整理は完了しませんでした。分類・件数と原文の声は引き続き確認できます。', current: '' };

export function SavedInsightReading({ insight, reviewUrl, themeIds = [], onTheme }: {
  insight: SavedInsight;
  reviewUrl: (id: string, topicId?: string, focusId?: string) => string;
  themeIds?: string[];
  onTheme?: (id: string) => void;
}) {
  const { canEdit } = useStaffAccess();
  const order = ['overview', 'attention', 'concern', 'positive', 'difference', 'uncertainty', 'suggestion'];
  const ordered = [...insight.claims].sort((a, b) => order.indexOf(a.kind) - order.indexOf(b.kind));
  const summarySource = insight.origin === 'demo_fixture' ? '架空データの要約'
    : insight.origin === 'llm' ? 'AIによる要約' : '作成元の記録なし';
  const claimCard = (claim: GroundedClaim) => <article className={claim.interpretation_type === 'hypothesis' ? 'grounded-claim hypothesis' : 'grounded-claim'} key={claim.id || claim.supporting_observation_ids.join(':')}>
    <h3>{kindLabels[claim.kind] || '届いた声の整理'}{claim.interpretation_type === 'hypothesis' && <span>未確認の解釈</span>}</h3>
    <p>{claim.text}</p>
    <details data-restorable-details id={'claim-details-' + claim.id}><summary>この整理の根拠を見る</summary>
      <p className="grounded-evidence-note">{claim.interpretation_type === 'commonality' ? '複数の声から読み取れる共通点です。同じ出来事や原因かどうかは原文で確かめられます。' : claim.interpretation_type === 'hypothesis' ? '職員の判断材料です。現地の事実や対応は別途確認します。' : '送信された発言に対応する内容です。'}</p>
      {claim.supporting_evidence.map((evidence, index) => {
        const focusId = 'claim-review-' + claim.id + '-' + index;
        return <div className="grounded-evidence" key={focusId}>
          <blockquote>{evidence.quote}</blockquote>
          <a id={focusId} className="text-button" href={reviewUrl(evidence.observation_id, undefined, focusId)}>{canEdit ? '元の声・詳細・訂正' : '元の声を見る'}<ArrowRight size={15}/></a>
        </div>;
      })}
    </details>
    {claim.topic_id && onTheme && themeIds.includes(claim.topic_id) && <a className="text-button grounded-theme-link" href={'#related-' + claim.topic_id} onClick={event => {
      event.preventDefault();
      if (claim.topic_id) onTheme(claim.topic_id);
    }}>関連する声を比べる<ArrowRight size={15}/></a>}
    {!!claim.knowledge_results?.length && <KnowledgeReferences sources={claim.knowledge_results}/>}
  </article>;
  return <>
      <p className="results-disclosure">{summarySource}{insight.generated_at && ` · 作成日 ${dateLabel(insight.generated_at)}`}</p>
      {ordered.length ? <div className="grounded-claims">{ordered.map(claimCard)}</div> : <p>この条件で文章にまとめられる声はありません。</p>}
  </>;
}

export default function GroundedInsight({ insight, surveyId, origin, schemaId, demoMode, generationEnabled, onRefresh, reviewUrl, periodLimited = false, themeIds = [], onTheme }: { insight?: SavedInsight; surveyId: string; origin?: string | null; schemaId?: string | null; demoMode: boolean; generationEnabled: boolean; onRefresh: () => void; reviewUrl: (id: string, topicId?: string, focusId?: string) => string; onTheme: (id: string) => void; periodLimited?: boolean; themeIds?: string[] }) {
  const { canManage } = useStaffAccess();
  const [requesting, setRequesting] = useState(false), [error, setError] = useState('');
  const [replaying, setReplaying] = useState(false), [replayError, setReplayError] = useState('');
  const submitting = useRef(false);
  if (!insight) return null;
  if (periodLimited) return <p className="results-disclosure">指定期間の件数・分類・原文を表示しています。調査全体の文章整理と関連話題は、全期間の表示で確認できます。</p>;
  const pending = insight.state === 'queued' || insight.state === 'running';
  const generate = async () => {
    if (!generationEnabled || submitting.current || pending) return;
    submitting.current = true; setRequesting(true); setError('');
    try { await api('/results/generate', 'POST', { survey_id: surveyId, ...(origin ? { origin } : {}), ...(schemaId ? { schema_id: schemaId } : {}) }); onRefresh(); }
    catch (reason) { setError(reason instanceof Error ? reason.message : '文章の整理を開始できませんでした。保存した声は残っています。'); }
    finally { submitting.current = false; setRequesting(false); }
  };
  const replayRelations = async () => {
    if (!insight.postprocessing_job_id || submitting.current) return;
    submitting.current = true; setReplaying(true); setReplayError('');
    try { await api('/jobs/'+encodeURIComponent(insight.postprocessing_job_id)+'/replay-relations','POST'); onRefresh(); }
    catch (reason) { setReplayError((reason instanceof Error ? reason.message : '関連話題へ反映できませんでした。')+' 現在の原文と整理内容を確かめてください。新たな生成は実行していません。'); onRefresh(); }
    finally { submitting.current=false; setReplaying(false); }
  };
  return <section className="grounded-insight" aria-label="根拠付きの要点">
    {insight.state === 'current' ? <details className="grounded-saved" data-restorable-details id="saved-insight">
      <summary>保存した整理文</summary>
      <SavedInsightReading insight={insight} reviewUrl={reviewUrl} themeIds={themeIds} onTheme={onTheme}/>
    </details> : <p role={pending ? 'status' : undefined} className="grounded-insight-state">{pending && <LoaderCircle className="spin" size={18}/>} {insightStateText[insight.state]}</p>}
    {insight.postprocessing_status === 'failed' && insight.state === 'current' && <div className="grounded-processing-note"><p role="status">{insight.processing_notice || '文章は保存済みですが、関連話題への反映が完了していません。'}</p>{canManage && insight.postprocessing_job_id && <button className="button secondary" disabled={replaying || requesting} onClick={() => void replayRelations()}>{replaying && <LoaderCircle className="spin" size={17}/>}関連話題の反映を再試行</button>}{canManage && <p>保存済みの出力を再適用します。有料APIや本文の再生成は使いません。</p>}</div>}
    {insight.state === 'current' && ['pending', 'running', 'stale'].includes(insight.postprocessing_status || '') && insight.processing_notice && <p className="results-disclosure" role="status">{insight.processing_notice}</p>}
    {replayError && <p className="results-error" role="alert">{replayError}</p>}
    {!!insight.notices?.length && <details><summary>整理の状態と確認範囲</summary>{insight.notices.map((notice, index) => <p key={index}>{notice}</p>)}<p>形式・引用・参照IDの機械検査は、解釈が正しいことの証明ではありません。数値は保存データから計算しています。</p></details>}
    {canManage && demoMode && !replayError && insight.postprocessing_status !== 'failed' && ['not_requested', 'failed', 'stale'].includes(insight.state) && <div className="grounded-generate">
      {generationEnabled ? <button className="button secondary" disabled={requesting || pending} onClick={() => void generate()}>{requesting && <LoaderCircle className="spin" size={17}/>}保存した声を要約</button>
        : <p>現在は新しい要約を作成できません。</p>}
    </div>}
    {error && <p className="results-error" role="alert">{error}</p>}
  </section>;
}
