import { canRetryOpinionJob, submitOpinionRetry, type ProcessingJob } from './ConversationProcessing';
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { ArrowRight, ChevronRight, CircleAlert, LoaderCircle, MessageCircle, RefreshCw } from 'lucide-react';
import { api, dateLabel, originLabel } from '../api';
import { confirmNavigation, navigateTo, useUnsavedChanges } from '../navigation';
import GroundedInsight, { type SavedInsight } from './GroundedInsight';
import SemanticThemes, { observationSection, type SemanticTheme, type ThemeObservation } from './SemanticThemes';
import { useStaffAccess } from './StaffAccess';
import StaffAssignee from './StaffAssignee';
import OpinionsPage from './OpinionsPage';
import './results.css';

export type VoiceSection = 'positive' | 'concern' | 'inquiry' | 'other';
export type TopicSection = VoiceSection | 'all';
export interface ResultQuote { candidate_id: string; conversation_id: string; message_id: string; quote: string; revision: number }
export interface ResultTopic {
  id: string;
  label: string;
  category: string;
  location: string | null;
  sentiment: string;
  section?: VoiceSection;
  opinions: number;
  conversations: number;
  candidate_ids: string[];
  representative_quotes: ResultQuote[];
  observations?: ThemeObservation[];
  source_categories?: string[];
}
export interface VoiceResults {
  survey_id: string;
  scope: { date_from: string | null; date_to: string | null; origin: string | null; schema_id: string | null; excluded_other_origins?: number };
  available_origins?: string[];
  version: number;
  fingerprint: string;
  generated_at: string;
  state: string;
  headline: string;
  overview?: { text: string; counts: Record<VoiceSection, number>; highlights?: { kind: VoiceSection; text: string; candidate_id: string }[] };
  counts: { conversations: number; represented_conversations?: number; opinions: number; included: number; voices?: number; inquiries?: number; held: number; excluded: number; unreviewed: number; processing_pending: number; processing_failed: number; open_conversations?: number };
  topics: ResultTopic[];
  inquiry_topics?: ResultTopic[];
  inquiry_counts?: { opinions: number; conversations: number; topics: number };
  exceptions: { candidate_id: string; summary: string; reasons: { code: string; message: string }[] }[];
  insight?: SavedInsight;
  themes?: SemanticTheme[];
}
interface IssueDraft { id: string; title: string; originalTitle: string; note: string; assigneeId: string }

const periods = { all: '全期間', '7': '直近7日', '30': '直近30日' };
const sectionLabels = { all: 'すべて', positive: '良かった体験', concern: '困りごと・要望', inquiry: '案内の問い合わせ', other: 'その他の体験' };
type Period = keyof typeof periods;
const todayInJapan = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Tokyo' }).format(new Date());
function localDates(days: number) {
  const last = todayInJapan();
  const first = new Date(last + 'T12:00:00Z');
  first.setUTCDate(first.getUTCDate() - days + 1);
  return { first: first.toISOString().slice(0, 10), last };
}
function topicSection(topic: ResultTopic): VoiceSection {
  if (topic.section) return topic.section;
  return observationSection({ id: topic.id, summary: topic.label, evidence: [], sentiment: topic.sentiment });
}

interface ResultsPageProps { surveyId: string; onStart?: () => void; demoMode?: boolean; generationEnabled: boolean }

export default function ResultsPage(props: ResultsPageProps) {
  const analysis = new URLSearchParams(window.location.search).get('analysis') === '1';
  return analysis ? <ResultsAnalysis {...props}/> : <OpinionsPage surveyId={props.surveyId} onStart={props.onStart}/>;
}

function ResultsAnalysis({ surveyId, onStart, demoMode = false, generationEnabled }: ResultsPageProps) {
  const { canEdit, canManage, staffOnly } = useStaffAccess();
  const initial = new URLSearchParams(window.location.search);
  const schemaId = initial.get('schema_id') || '';
  const [period, setPeriod] = useState<Period>(() => initial.get('period') === '7' ? '7' : initial.get('period') === '30' ? '30' : 'all');
  const [origin, setOrigin] = useState(initial.get('origin') || '');
  const [section, setSection] = useState<TopicSection>(() => {
    const value = initial.get('section') || 'all';
    return Object.prototype.hasOwnProperty.call(sectionLabels, value) ? value as TopicSection : 'all';
  });
  const [activeTopic, setActiveTopic] = useState(initial.get('topic') || '');
  const [returnCandidate, setReturnCandidate] = useState(initial.get('return_candidate') || '');
  const [response, setResponse] = useState<{ query: string; data: VoiceResults } | null>(null);
  const [loading, setLoading] = useState(true), [error, setError] = useState(''), [refresh, setRefresh] = useState(0);
  const [issue, setIssue] = useState<IssueDraft | null>(null), [saving, setSaving] = useState(false), [issueError, setIssueError] = useState(''), [notice, setNotice] = useState('');
  const [jobs, setJobs] = useState<ProcessingJob[]>([]), [retrying, setRetrying] = useState(''), [jobError, setJobError] = useState('');
  const [themeReset, setThemeReset] = useState(0);
  const issueForm = useRef<HTMLFormElement>(null), submitting = useRef(false);
  const issueOpener = useRef<HTMLButtonElement>(null);
  const savedFocus = window.history.state?.rdpResultsFocus;
  const restoreScroll = useRef(initial.get('restore') === '1' || typeof savedFocus === 'string');
  const returnFocus = useRef(initial.get('focus') || (typeof savedFocus === 'string' ? savedFocus : ''));
  const restoreTopic = useCallback((topicId: string, candidateId: string) => {
    if (returnFocus.current.startsWith('review-')) returnFocus.current = `review-${topicId}-${candidateId}`;
    setActiveTopic(topicId);
  }, []);
  const issueDirty = !!issue && (issue.title !== issue.originalTitle || !!issue.note || !!issue.assigneeId);
  useUnsavedChanges(issueDirty || saving, saving ? '検討を登録中です。移動しますか？' : '検討の入力を破棄して移動しますか？');

  const params = new URLSearchParams({ survey_id: surveyId });
  if (origin) params.set('origin', origin);
  if (schemaId) params.set('schema_id', schemaId);
  if (period !== 'all') {
    const range = localDates(Number(period));
    params.set('date_from', range.first);
    params.set('date_to', range.last);
  }
  const query = params.toString();
  const opinionParams = new URLSearchParams({ survey_id: surveyId });
  if (period !== 'all') opinionParams.set('period', period);
  if (section !== 'all') opinionParams.set('section', section);
  if (origin) opinionParams.set('origin', origin);
  if (schemaId) opinionParams.set('schema_id', schemaId);
  const search = initial.get('q');
  if (search) opinionParams.set('q', search);
  const data = response?.query === query ? response.data : null;
  const availableOrigins = response?.data.available_origins || [];
  const scrollKey = `rdp:results-scroll:${surveyId}:${period}:${origin}:${section}`;

  useEffect(() => {
    if (!surveyId) return;
    let current = true;
    setLoading(true);
    setError('');
    void api<VoiceResults>('/results?' + query)
      .then(result => { if (current) setResponse({ query, data: result }); })
      .catch(reason => { if (current) setError(reason.message); })
      .finally(() => { if (current) setLoading(false); });
    return () => { current = false; };
  }, [query, refresh, surveyId]);

  useEffect(() => {
    if (data?.state !== 'updating' && !data?.counts.processing_pending && data?.insight?.state !== 'queued' && data?.insight?.state !== 'running') return;
    const timer = window.setTimeout(() => setRefresh(value => value + 1), 2500);
    return () => window.clearTimeout(timer);
  }, [data?.state, data?.counts.processing_pending, data?.insight?.state, data?.fingerprint, refresh]);

  useEffect(() => {
    if (!data?.counts.processing_failed && !data?.counts.processing_pending) { setJobs([]); return; }
    let current = true;
    setJobError('');
    void api<ProcessingJob[]>('/jobs?survey_id=' + encodeURIComponent(surveyId))
      .then(items => { if (current) setJobs(items); })
      .catch(() => { if (current) setJobError('整理処理の詳細を取得できませんでした。保存した会話は残っています。'); });
    return () => { current = false; };
  }, [surveyId, data?.fingerprint, refresh]);

  useEffect(() => {
    if (!surveyId) return;
    const url = new URL(window.location.href);
    const state = { period: period === 'all' ? '' : period, origin, section: section === 'all' ? '' : section,
      topic: activeTopic, return_candidate: activeTopic ? returnCandidate : '' };
    for (const [key, value] of Object.entries(state)) {
      if (value) url.searchParams.set(key, value);
      else url.searchParams.delete(key);
    }
    url.searchParams.delete('restore');
    url.searchParams.delete('focus');
    const historyState = { ...window.history.state };
    delete historyState.rdpResultsFocus;
    window.history.replaceState(historyState, '', url);
  }, [surveyId, period, origin, section, activeTopic, returnCandidate]);

  useEffect(() => {
    if (!data || data.state === 'updating' || !restoreScroll.current) return;
    const frame = window.requestAnimationFrame(() => {
      restoreScroll.current = false;
      try {
        const stored = window.sessionStorage.getItem(scrollKey);
        if (stored) {
          const saved = JSON.parse(stored) as { top: number; details: string[]; topicScroll?: number };
          saved.details.forEach(id => {
            const node = document.getElementById(id);
            if (node instanceof HTMLDetailsElement && node.hasAttribute('data-restorable-details')) node.open = true;
          });
          window.scrollTo({ top: saved.top, behavior: 'instant' });
          document.querySelector('.topic-detail')?.scrollTo({ top: saved.topicScroll || 0, behavior: 'instant' });
        } else if (activeTopic) {
          document.getElementById('related-' + activeTopic)?.scrollIntoView();
        }
      } catch { /* Scrolling is still available when session storage is disabled. */ }
      if (returnFocus.current) document.getElementById(returnFocus.current)?.focus({ preventScroll: true });
    });
    return () => window.cancelAnimationFrame(frame);
  }, [data, scrollKey, activeTopic]);

  useEffect(() => {
    if (issue) issueForm.current?.querySelector('input')?.focus();
  }, [issue?.id]);

  function change(next: () => void) {
    if (!confirmNavigation()) return;
    setIssue(null);
    setReturnCandidate('');
    setThemeReset(value => value + 1);
    next();
  }
  function switchTopic(id: string) {
    change(() => setActiveTopic(activeTopic === id ? '' : id));
  }
  function reviewUrl(candidateId: string, topicId = activeTopic, focusId?: string, openSource = true) {
    const back = new URLSearchParams({ survey_id: surveyId, restore: '1', analysis: '1' });
    if (period !== 'all') back.set('period', period);
    if (origin) back.set('origin', origin);
    if (section !== 'all') back.set('section', section);
    if (topicId) {
      back.set('topic', topicId);
      back.set('return_candidate', candidateId);
    }
    if (focusId) back.set('focus', focusId);
    return '/admin/review?' + new URLSearchParams({ survey_id: surveyId, candidate_id: candidateId, return_to: '/admin/results?' + back, ...(openSource ? { source: '1' } : {}) });
  }
  function openIssue(observation: ThemeObservation, label: string, opener: HTMLButtonElement) {
    if (!canEdit || !observation.evidence[0]) return;
    change(() => {
      setIssueError('');
      setNotice('');
      const title = `${label}の申告を確認する`.slice(0, 160);
      issueOpener.current = opener;
      setIssue({ id: observation.id, title, originalTitle: title, note: '', assigneeId: '' });
    });
  }
  function closeIssue() {
    setIssue(null);
    window.requestAnimationFrame(() => issueOpener.current?.focus({ preventScroll: true }));
  }
  async function saveIssue(event: FormEvent) {
    event.preventDefault();
    if (!issue || submitting.current || !issue.title.trim()) return;
    submitting.current = true;
    setSaving(true);
    setIssueError('');
    try {
      await api('/improvement-issues', 'POST', { title: issue.title.trim(), candidate_ids: [issue.id], note: issue.note, status: 'needs_review', ...(issue.assigneeId ? { assignee_id: issue.assigneeId } : {}) });
      closeIssue();
      setNotice('申告をもとに改善検討を登録しました。');
    } catch (reason) {
      setIssueError(reason instanceof Error ? reason.message : '登録できませんでした。入力は残しています。');
    } finally {
      submitting.current = false;
      setSaving(false);
    }
  }
  async function retryJob(id: string) {
    const job = jobs.find(item => item.id === id);
    if (!canManage || retrying || !job || !canRetryOpinionJob(job)) return;
    setRetrying(id);
    setJobError('');
    try {
      await submitOpinionRetry(job);
      setRefresh(value => value + 1);
      setNotice('保存した発言の整理を再試行します。');
    } catch (reason) {
      setJobError(reason instanceof Error ? reason.message : '再試行を開始できませんでした。');
    } finally {
      setRetrying('');
    }
  }

  const inquiryTopics = data?.inquiry_topics || [];
  const normalTopics = data?.topics.filter(topic => !inquiryTopics.some(item => item.id === topic.id)) || [];
  const normalThemes = data?.themes?.filter(theme => theme.topic_type !== 'inquiry' && !(theme.member_ids.length > 0 && theme.inquiries === theme.member_ids.length)) || [];
  const sectionCounts = data?.overview?.counts ?? {
    positive: normalTopics.filter(topic => topicSection(topic) === 'positive').reduce((sum, topic) => sum + topic.opinions, 0),
    concern: normalTopics.filter(topic => topicSection(topic) === 'concern').reduce((sum, topic) => sum + topic.opinions, 0),
    other: normalTopics.filter(topic => topicSection(topic) === 'other').reduce((sum, topic) => sum + topic.opinions, 0),
    inquiry: data?.inquiry_counts?.opinions || 0,
  };
  const highlights = (data?.overview?.highlights ?? []).filter(highlight => highlight.candidate_id && highlight.text.trim());
  const issueFormContent = issue && (
    <form ref={issueForm} className="panel results-issue-form" onSubmit={saveIssue} aria-label="申告から改善検討を作る">
      <h4>この申告をもとに調べる</h4>
      <fieldset disabled={saving}>
        <label>検討名<input value={issue.title} required maxLength={160} onChange={e => setIssue({ ...issue, title: e.target.value })}/></label>
        <label>検討メモ（任意）<textarea value={issue.note} rows={2} maxLength={4000} onChange={e => setIssue({ ...issue, note: e.target.value })}/></label>
        <StaffAssignee value={issue.assigneeId} onChange={assigneeId => setIssue({ ...issue, assigneeId })}/>
        <div className="results-actions">
          <button className="button">{saving && <LoaderCircle size={16} className="spin"/>}検討を登録</button>
          <button className="button secondary" type="button" onClick={() => { if (confirmNavigation()) closeIssue(); }}>取り消す</button>
        </div>
      </fieldset>
      {issueError && <p className="results-error" role="alert">{issueError}</p>}
    </form>
  );

  if (!surveyId) return <section className="panel results-welcome">
    <MessageCircle size={28}/><h2>調査を選んでください</h2>
    {onStart && <><p>調査を選ぶか、知りたいことを入力して収集を始めてください。</p>
      <button className="button" onClick={onStart}>目的を入力して始める<ArrowRight size={18}/></button></>}
  </section>;

  return <section className="results-page" onClickCapture={event => {
    if (!(event.target instanceof Element) || event.button !== 0 || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
    const link = event.target.closest('a[href^="/admin/review?"]');
    if (!link) return;
    window.history.replaceState({ ...window.history.state, rdpResultsFocus: link.id }, '');
    const details = [...event.currentTarget.querySelectorAll('details[open][data-restorable-details]')].map(node => node.id);
    const topicScroll = event.currentTarget.querySelector('.topic-detail')?.scrollTop || 0;
    try { window.sessionStorage.setItem(scrollKey, JSON.stringify({ top: window.scrollY, details, topicScroll })); }
    catch { /* Navigation can proceed with its URL state. */ }
  }}>
    <header className="opinion-analysis-heading">
      <h1>意見の記録と集計</h1>
      <a className="text-button" href={'/admin/results?' + opinionParams}>意見へ戻る</a>
    </header>
    <div className="results-toolbar">
      <div className="results-period" role="group" aria-label="まとめの期間">
        {(['all', '7', '30'] as const).map(value => <button key={value} type="button" aria-pressed={period === value} onClick={() => {
          if (period !== value) change(() => { setPeriod(value); setActiveTopic(''); });
        }}>{periods[value]}</button>)}
      </div>
      {availableOrigins.length > 1 && <label className="results-origin">対象データ
        <select aria-label="まとめのデータ由来" value={origin || response?.data.scope.origin || ''} onChange={event => change(() => { setOrigin(event.target.value); setActiveTopic(''); })}>
          {availableOrigins.map(value => <option value={value} key={value}>{originLabel(value)}</option>)}
        </select>
      </label>}
      <button className="text-button" aria-label="更新状況を確認" disabled={loading} onClick={() => setRefresh(value => value + 1)}><RefreshCw size={16} aria-hidden="true" className={loading ? 'spin' : ''}/>更新</button>
    </div>
    {!data && !error && <p className="results-loading" role="status"><LoaderCircle size={18} className="spin"/>届いた声を読み込んでいます…</p>}
    {error && <p className="results-error" role="alert">{data ? '最新の集計を取得できませんでした。最後に取得した件数と原文を表示しています。' : error} <button className="text-button" onClick={() => setRefresh(value => value + 1)}>再読み込み</button></p>}
    {data && <>
      <section className="results-headline" aria-label="声の全体像">
        <div className="results-overview-main">
          <p className="results-scope">{[
            data.scope.origin && originLabel(data.scope.origin),
            data.scope.date_from && data.scope.date_to ? `${data.scope.date_from}〜${data.scope.date_to}` : '全期間',
          ].filter(Boolean).join(' · ')}</p>
          {highlights.length ? <>
            <h2>意見のまとめ</h2>
            <ul className="results-highlights">{highlights.map(highlight => <li key={highlight.candidate_id}>
              <span>{sectionLabels[highlight.kind]}</span>
              <a id={'highlight-' + highlight.candidate_id} href={reviewUrl(highlight.candidate_id, '', 'highlight-' + highlight.candidate_id, false)}>
                {highlight.text}<ChevronRight size={15} aria-hidden="true"/>
              </a>
            </li>)}</ul>
          </> : <h2>{data.overview?.text || data.headline}</h2>}
          <details className="results-scope-details">
            <summary>集計の対象</summary>
            <p>来訪者の発言から自動整理した申告です。現地での確認は別途行います。</p>
            <p>候補{data.counts.opinions}件のうち集計対象{data.counts.included}件、保留{data.counts.held}件、除外{data.counts.excluded}件です。未確認または確認主体が未記録の声は{data.counts.unreviewed}件です。</p>
            {!!data.scope.excluded_other_origins && <p>別の由来のデータは「対象データ」から確認できます。</p>}
            <p>まとめ版 {data.version} · {dateLabel(data.generated_at)} 更新</p>
          </details>
        </div>
        <div className="results-counts" aria-label="対象の内訳">
          <div><strong>{data.counts.voices ?? data.counts.included - (data.counts.inquiries || 0)}<span>件の声</span></strong><span>来訪者の申告</span></div>
          <div><strong>{data.counts.represented_conversations ?? data.counts.conversations}<span>会話</span></strong><span>該当する会話</span></div>
          {!!data.counts.inquiries && <div className="results-inquiry-count"><span>案内の問い合わせ {data.counts.inquiries}件</span></div>}
        </div>
      </section>

      {!!data.counts.open_conversations && <p className="results-disclosure" role="status">{data.counts.open_conversations}件の会話を受付中です。会話終了後に整理します。</p>}
      {!!(data.counts.processing_pending || data.counts.processing_failed) && <section className="results-processing" aria-label="整理の進み具合">
        <h2>まだ整理できていない会話があります</h2>
        {!!data.counts.processing_pending && <p role="status">{data.counts.processing_pending}件を整理中です。完了するとまとめへ反映します。</p>}
        {!!data.counts.processing_failed && <>
          <p>{data.counts.processing_failed}件は整理に失敗しています。発言は保存されています。</p>
          <details><summary>失敗した処理と復帰</summary>
            <p>再試行は設定中のAI接続先を使用し、回数・費用の上限に含まれます。</p>
            {jobs.filter(job => job.state === 'failed' && job.task !== 'summary').map(job => <div key={job.id} className="results-job">
              <p>{job.error || '整理処理を完了できませんでした。'}</p>
              {canManage && <button className="button secondary" disabled={!!retrying || !canRetryOpinionJob(job)} onClick={() => void retryJob(job.id)}>
                {retrying === job.id && <LoaderCircle size={16} className="spin"/>}この会話の整理を再試行
              </button>}
            </div>)}
            {jobError && <p role="alert">{jobError}</p>}
          </details>
        </>}
        <a href={`/admin/conversations?survey_id=${surveyId}`} className="text-button">保存した会話を確認<ArrowRight size={15}/></a>
      </section>}

      {!!data.exceptions.length && <section className="results-exceptions" aria-label="内容を確かめたい申告">
        <h2><CircleAlert size={18} aria-hidden="true"/>内容を確かめたい申告 <span>{data.exceptions.length}件</span></h2>
        {data.exceptions.map(item => <article key={item.candidate_id}>
          <div><h3>{item.summary}</h3><ul>{item.reasons.map(reason => <li key={reason.code}>{reason.message}</li>)}</ul></div>
          <a className="button secondary" href={reviewUrl(item.candidate_id)}>来訪者の発言を見る<ArrowRight size={16}/></a>
        </article>)}
      </section>}

      {(normalTopics.length > 0 || inquiryTopics.length > 0 || normalThemes.length > 0) && <section className="results-topics">
        <header className="results-topics-heading"><h2>話題から読む</h2>
          <a className="text-button" href={`/admin/review?survey_id=${surveyId}`}>個別の意見を見る<ArrowRight size={15}/></a>
        </header>
        <div className="results-sections" role="group" aria-label="声の種類">
          {(Object.keys(sectionLabels) as TopicSection[]).filter(value => value === 'all' || sectionCounts[value] > 0 || section === value).map(value => <button key={value} type="button" aria-pressed={section === value} onClick={() => {
            if (section !== value) change(() => { setSection(value); setActiveTopic(''); });
          }}>{sectionLabels[value]}{value !== 'all' && <span>{sectionCounts[value]}</span>}</button>)}
        </div>
        <SemanticThemes themes={normalThemes} topics={normalTopics} section={section} activeTopic={activeTopic} onToggleTopic={switchTopic}
          returnCandidate={returnCandidate} onRestoreTopic={restoreTopic}
          featuredIds={highlights.map(highlight => highlight.candidate_id)}
          inquiries={section === 'all' || section === 'inquiry' ? inquiryTopics : []}
          issueEditor={issue && issueFormContent ? { candidateId: issue.id, form: issueFormContent } : undefined}
          scope={{ survey_id: surveyId, origin: data.scope.origin, schema_id: data.scope.schema_id }} reviewUrl={reviewUrl} onIssue={openIssue}
          onChanged={() => setRefresh(value => value + 1)} resetToken={themeReset}/>
        {section !== 'all' && !sectionCounts[section] && <p>この種類の声は現在の対象にありません。</p>}
      </section>}

      {notice && <p className="results-notice" role="status">{notice}{!notice.includes('再試行') && <a href={`/admin/insights?survey_id=${surveyId}&tab=issues`}>対応を見る</a>}</p>}


      {!error && data.state !== 'updating' && <GroundedInsight insight={data.insight} surveyId={surveyId} origin={data.scope.origin} schemaId={data.scope.schema_id}
        demoMode={demoMode} generationEnabled={generationEnabled} themeIds={normalThemes.map(theme => theme.id)} periodLimited={period !== 'all'} reviewUrl={reviewUrl}
        onTheme={id => change(() => {
          setSection('all');
          setActiveTopic(id);
          window.requestAnimationFrame(() => {
            const opener = document.getElementById('open-topic-' + id);
            opener?.scrollIntoView({ block: 'nearest' });
            opener?.focus({ preventScroll: true });
          });
        })} onRefresh={() => setRefresh(value => value + 1)}/>}

      {!staffOnly && !normalTopics.length && !inquiryTopics.length && !data.counts.processing_pending && !data.counts.processing_failed && data.state !== 'updating' && <p><button className="button secondary" onClick={() => navigateTo(`/visit/${surveyId}`)}>来訪者画面を開く<ArrowRight size={18}/></button></p>}
    </>}
  </section>;
}
