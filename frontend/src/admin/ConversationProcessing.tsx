import { useEffect, useRef, useState } from 'react';
import { LoaderCircle } from 'lucide-react';
import { api } from '../api';
import { useStaffAccess } from './StaffAccess';

export interface ProcessingJob { id: string; state: string; task: string; conversation_id: string; error?: string; retryable?: boolean; attempts?: number }
const hasAttempts = (job: ProcessingJob): job is ProcessingJob & { attempts: number } =>
  typeof job.attempts === 'number' && Number.isInteger(job.attempts) && job.attempts >= 0;
export const canRetryOpinionJob = (job: ProcessingJob) => job.state === 'failed' && job.task !== 'summary' && job.retryable === true && hasAttempts(job) && job.attempts < 3;
export function submitOpinionRetry(job: ProcessingJob) {
  if (!canRetryOpinionJob(job)) return Promise.reject(new Error('この処理は再試行できません。'));
  return api('/jobs/' + encodeURIComponent(job.id) + '/retry', 'POST');
}

export function ConversationProcessing({ jobId, surveyId, conversationId, refresh }: { jobId: string; surveyId: string; conversationId: string;
  refresh: () => Promise<void> }) {
  const { canManage } = useStaffAccess();
  const [job, setJob] = useState<ProcessingJob>();
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [attempt, setAttempt] = useState(0);
  const [busy, setBusy] = useState(false);
  const running = useRef(false);
  useEffect(() => {
    const request = new AbortController();
    void api<ProcessingJob[]>(`/jobs?survey_id=${encodeURIComponent(surveyId)}`, 'GET', undefined, request.signal)
      .then(items => { if (!request.signal.aborted) setJob(items.find(item => item.id === jobId && item.conversation_id === conversationId)); })
      .catch(() => { if (!request.signal.aborted) setError('意見整理の記録を取得できませんでした。'); })
      .finally(() => { if (!request.signal.aborted) setLoaded(true); });
    return () => request.abort();
  }, [jobId, surveyId, conversationId, attempt]);
  async function retry() {
    if (!job || !canManage || !canRetryOpinionJob(job) || running.current) return;
    running.current = true;
    setBusy(true); setError(''); setNotice('');
    try {
      await submitOpinionRetry(job);
      setJob(undefined); setLoaded(false); setAttempt(value => value + 1);
      setNotice('保存した発言の整理を再試行します。');
      try { await refresh(); } catch { /* The job was accepted; reload the view independently. */ }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '再試行を開始できませんでした。');
    } finally { running.current = false; setBusy(false); }
  }
  const state = job?.state === 'queued' ? '待機中' : job?.state === 'running' ? '処理中' :
    job?.state === 'failed' ? '整理に失敗' : job?.state === 'succeeded' ? '整理済み' : '';
  return <section className="review-extra ops-conversation-processing" aria-label="意見整理の状況">
    <h3>意見整理</h3>
    {error && <p role="alert">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    {state ? <p>{state}</p> : !error && <p>{loaded ? '現在の処理一覧に該当する記録はありません。' : '処理記録を取得中'}</p>}
    {job?.state === 'failed' && job.error && <p>{job.error}</p>}
    {job?.state === 'failed' && canManage && (job.retryable == null || job.retryable === true && !hasAttempts(job)) && <p>再試行の可否を確認できません。</p>}
    {job && canManage && canRetryOpinionJob(job) && <>
      <p>再試行はAPIの利用上限に含まれます。</p>
      <button className="button secondary" disabled={busy} onClick={() => void retry()}>
        {busy && <LoaderCircle size={16} className="spin" aria-hidden="true" />}この会話の整理を再試行
      </button>
    </>}
  </section>;
}
