import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react';
import { ArrowRight, ChevronRight, LoaderCircle, X } from 'lucide-react';
import { api, sentimentLabel } from '../api';
import type { ResultTopic, TopicSection, VoiceSection } from './ResultsPage';
import { useUnsavedChanges } from '../navigation';
import { InquiryEvidence } from './InquiryResults';
import KnowledgeReferences, { type KnowledgeReference } from './KnowledgeReferences';
import { useStaffAccess } from './StaffAccess';

export interface ThemeObservation { id: string; summary: string; conversation_id?: string; schema_id?: string; display_subject?: { key: string; label: string } | null; kind?: string; attributes?: { name: string; label: string; raw_text: string; value: string | number | boolean; approximate?: boolean; evidence?: { message_id: string; quote: string }[] }[]; location?: string | null; category?: string; sentiment?: string; information_type?: string; uncertainty?: string[]; evidence: { message_id: string; quote: string }[]; review_url?: string }
export interface SemanticTheme { id: string; schema_id?: string; hidden?: boolean; aliases?: string[]; label: string; method: string; reason: string; member_ids: string[]; excluded_ids?: string[]; added_ids?: string[]; excluded_observations?: ThemeObservation[]; conversations: number; inquiries?: number; observations: ThemeObservation[]; revision: number; topic_type?: 'experience'|'inquiry'; relatedness?: 'related'|'possible'; methods?: string[]; comparison?: {commonality?:string;differences?:string[];locations?:string[];categories?:string[];sentiments?:string[];uncertainty?:string[]}; update?: {added_ids?:string[];removed_ids?:string[];changed_ids?:string[]}; membership?: {observation_id:string;revision:number;methods:string[];relation_status:'related'|'possible';model?:string|null;prompt_version?:string|null;reason:string}[]; manual_adjustment?: boolean; knowledge_results?: KnowledgeReference[] }
interface ThemeEdit { theme: SemanticTheme; label: string; memberIds: string[]; note: string }

const displaySentiment = (value: string) => sentimentLabel[value as keyof typeof sentimentLabel] || value;

export function observationSection(item: ThemeObservation): VoiceSection {
  if (item.information_type === 'inquiry') return 'inquiry';
  if (['problem', 'improvement_request'].includes(item.kind || '') || ['negative', 'mixed'].includes(item.sentiment || '')) return 'concern';
  return item.kind === 'appreciation' || item.sentiment === 'positive' ? 'positive' : 'other';
}
interface VoiceTopicProps {
  themes: SemanticTheme[];
  topics: ResultTopic[];
  inquiries: ResultTopic[];
  issueEditor?: { candidateId: string; form: ReactNode };
  featuredIds: string[];
  section: TopicSection;
  activeTopic: string;
  returnCandidate: string;
  onToggleTopic: (id: string) => void;
  onRestoreTopic: (topicId: string, candidateId: string) => void;
  reviewUrl: (id: string, topicId?: string, focusId?: string) => string;
  onIssue: (item: ThemeObservation, label: string, opener: HTMLButtonElement) => void;
  onChanged: () => void;
  resetToken: number;
  scope: { survey_id: string; origin?: string | null; schema_id?: string | null };
}

export default function SemanticThemes({ themes, topics, inquiries, issueEditor, featuredIds, section, activeTopic, returnCandidate, onToggleTopic, onRestoreTopic, reviewUrl, onIssue, onChanged, resetToken, scope }: VoiceTopicProps) {
  const { canEdit } = useStaffAccess();
  const [edit, setEdit] = useState<ThemeEdit | null>(null), [saving, setSaving] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState('');
  const [latest, setLatest] = useState<SemanticTheme | null>(null), [checking, setChecking] = useState(false);
  const editor = useRef<HTMLFormElement>(null), submitting = useRef(false);
  const detail = useRef<HTMLElement>(null);
  const moveToDetails = useRef(false);
  const dirty = !!edit && (edit.label !== edit.theme.label || !!edit.note || [...edit.memberIds].sort().join('|') !== [...edit.theme.member_ids].sort().join('|'));
  const confirmLeave = useUnsavedChanges(dirty || saving, saving ? '話題の関連付けを保存中です。移動しますか？' : '話題の未保存の編集を破棄して移動しますか？');
  useEffect(() => { setEdit(null); setLatest(null); setError(''); setNotice(''); }, [resetToken]);
  useEffect(() => { if (edit) editor.current?.querySelector<HTMLInputElement>('input')?.focus(); }, [edit?.theme.id]);
  const startEdit = (theme: SemanticTheme) => { if (!confirmLeave()) return; setEdit({ theme, label: theme.label, memberIds: [...theme.member_ids], note: '' }); setLatest(null); setError(''); setNotice(''); };
  const checkLatest = async () => {
    if (!edit || checking) return; setChecking(true);
    try {
      const params = new URLSearchParams({survey_id:scope.survey_id}); if (scope.origin) params.set('origin',scope.origin); if (scope.schema_id) params.set('schema_id',scope.schema_id);
      const response = await api<{themes:SemanticTheme[]}>('/themes?' + params);
      const item = response.themes.find(theme => theme.id === edit.theme.id);
      if (item) setLatest(item); else setError('この話題は現在の対象に見つかりません。編集は保持しています。元の声と現在の結果を確認してください。');
    } catch { setError('最新の関連付けを取得できませんでした。入力は残しています。'); }
    finally { setChecking(false); }
  };
  const rebase = () => {
    if (!edit || !latest) return;
    const removed = edit.theme.member_ids.filter(id => !edit.memberIds.includes(id)), added = edit.memberIds.filter(id => !edit.theme.member_ids.includes(id));
    setEdit({ ...edit, theme: latest, label: edit.label !== edit.theme.label ? edit.label : latest.label, memberIds: [...new Set([...latest.member_ids.filter(id => !removed.includes(id)), ...added])] });
    setLatest(null); setError(''); setNotice('最新の関連付けへ、今回の変更を引き継ぎました。対象の声を確認してから保存してください。');
  };
  const save = async (event: FormEvent) => {
    event.preventDefault(); if (!edit || !edit.label.trim() || submitting.current) return;
    submitting.current = true; setSaving(true); setError(''); setNotice('');
    try {
      const removed = edit.theme.member_ids.filter(id => !edit.memberIds.includes(id));
      const additions = edit.memberIds.filter(id => !edit.theme.member_ids.includes(id));
      const excludedIds = [...new Set([...(edit.theme.excluded_ids || []), ...removed])].filter(id => !edit.memberIds.includes(id));
      const addedIds = [...new Set([...(edit.theme.added_ids || []), ...additions])].filter(id => edit.memberIds.includes(id));
      await api('/themes/' + encodeURIComponent(edit.theme.id), 'PATCH', {
        expected_revision: edit.theme.revision, ...(scope.origin ? { scope } : {}),
        label: edit.label.trim(), excluded_ids: excludedIds, added_ids: addedIds, note: edit.note.trim(),
      });
      setEdit(null); setNotice('話題の関連付けを保存しました。元の意見や確認状態は変更していません。'); onChanged();
    } catch (reason) { setError(reason instanceof Error ? reason.message : '保存できませんでした。入力は残しています。'); }
    finally { submitting.current = false; setSaving(false); }
  };
  const restore = async (theme: SemanticTheme) => {
    if (submitting.current) return;
    submitting.current = true; setSaving(true); setError(''); setNotice('');
    try {
      await api('/themes/' + encodeURIComponent(theme.id), 'PATCH', {
        expected_revision: theme.revision, ...(scope.origin ? { scope } : {}), hidden: false,
      });
      setNotice('話題を一覧に戻しました。'); onChanged();
    } catch (reason) { setError(reason instanceof Error ? reason.message : '話題を一覧に戻せませんでした。'); }
    finally { submitting.current = false; setSaving(false); }
  };
  const sourceObservations = topics.flatMap(topic => {
    if (topic.observations?.length) return topic.observations.map(item => ({
      ...item, location: item.location ?? topic.location, category: item.category ?? topic.category,
      sentiment: item.sentiment ?? topic.sentiment,
    }));
    return topic.representative_quotes.map(quote => ({
      id: quote.candidate_id, summary: topic.label, conversation_id: quote.conversation_id,
      location: topic.location, category: topic.category, sentiment: topic.sentiment, evidence: [quote],
    }));
  });
  const observationsById = new Map(sourceObservations.map(item => [item.id, item]));
  const options = [...new Map([
    ...themes.flatMap(theme => [...theme.observations, ...(theme.excluded_observations || [])]),
    ...sourceObservations,
    ...(edit?.theme.observations || []),
  ].map(item => [item.id, item])).values()];
  const observationMatches = (item: ThemeObservation) => section === 'all' || observationSection(item) === section;
  const presentTheme = (theme: SemanticTheme) => {
    const observations = theme.observations
      .map(item => ({ ...observationsById.get(item.id), ...item }))
      .filter(observationMatches);
    if (!observations.length && (theme.member_ids.length > 0 || section !== 'all')) return null;
    return { theme, observations };
  };
  const visibleThemes = themes.map(presentTheme).filter(item => item !== null);
  const related = visibleThemes.filter(item => item.theme.relatedness !== 'possible');
  const possible = visibleThemes.filter(item => item.theme.relatedness === 'possible');
  const relatedIds = new Set(related.flatMap(item => item.observations.map(observation => observation.id)));
  const independent = topics.map(topic => {
    const members = topic.candidate_ids.map(id => observationsById.get(id)).filter(item => item !== undefined);
    const observations = members.filter(item => !relatedIds.has(item.id) && observationMatches(item));
    return { topic, observations };
  }).filter(item => item.observations.length > 0);

  function countConversations(observations: ThemeObservation[], fallback: number) {
    return observations.every(item => item.conversation_id)
      ? new Set(observations.map(item => item.conversation_id)).size
      : Math.min(fallback, observations.length);
  }
  function showObservations(observations: ThemeObservation[], topicId: string, label: string) {
    return <div className="semantic-observation-grid">{observations.map(observation => {
      const focusId = 'review-' + topicId + '-' + observation.id;
      return <article className="semantic-observation" key={observation.id}>
        <p className="results-location">{[observation.location || '場所の特定なし', observation.category,
          observation.sentiment && displaySentiment(observation.sentiment)].filter(Boolean).join(' · ')}</p>
        <h4>{observation.summary}</h4>
        {!!observation.evidence.length && <details className="semantic-evidence">
          <summary>引用と属性</summary>
          {observation.evidence.slice(0, 2).map((evidence, index) => <blockquote key={index}>{evidence.quote}</blockquote>)}
          {!!observation.attributes?.length && <dl className="results-attributes">{observation.attributes.map((attribute, index) =>
          <div key={attribute.name + index}>
            <dt>{attribute.label || attribute.name}</dt>
            <dd>{attribute.raw_text || String(attribute.value)}{attribute.approximate && !/くらい|約|頃|ほど|およそ/.test(attribute.raw_text) && '（おおよそ）'}</dd>
          </div>)}</dl>}
        </details>}
        <div className="results-actions">
          <a id={focusId} className="text-button" href={reviewUrl(observation.id, topicId, focusId)}>元の声を見る<ArrowRight size={15}/></a>
          {canEdit && !!observation.evidence[0] && <button className="text-button" onClick={event => onIssue(observation, label, event.currentTarget)}>対応を検討</button>}
        </div>
        {issueEditor?.candidateId === observation.id && issueEditor.form}
      </article>;
    })}</div>;
  }

  type Entry = {
    id: string; label: string; opinions: number; conversations: number;
    observations: ThemeObservation[]; theme?: SemanticTheme; inquiry?: ResultTopic;
  };
  const asEntry = ({ theme, observations }: { theme: SemanticTheme; observations: ThemeObservation[] }): Entry => ({
    id: theme.id, label: theme.label, opinions: observations.length,
    conversations: countConversations(observations, theme.conversations), observations, theme,
  });
  const mainEntries: Entry[] = [...related.map(asEntry), ...independent.map(({ topic, observations }) => ({
    id: topic.id, label: topic.label || topic.category, opinions: observations.length,
    conversations: countConversations(observations, topic.conversations), observations,
  }))];
  const tentative = possible.map(asEntry);
  const questions: Entry[] = inquiries.map(topic => ({
    id: topic.id, label: topic.label || topic.category, opinions: topic.opinions,
    conversations: topic.conversations, observations: [], inquiry: topic,
  }));
  const entries = [...mainEntries, ...tentative, ...questions];
  const requested = entries.find(entry => entry.id === activeTopic || entry.theme?.aliases?.includes(activeTopic));
  const containsReturnedOpinion = (entry: Entry) => (entry.inquiry?.observations ?? entry.observations)
    .some(opinion => opinion.id === returnCandidate);
  // The completed topic job can replace a temporary topic while the opinion is open.
  const selected = activeTopic && returnCandidate && (!requested || !containsReturnedOpinion(requested))
    ? entries.find(containsReturnedOpinion) ?? requested : requested;
  const restoredTopicId = selected?.id;
  useEffect(() => {
    if (returnCandidate && restoredTopicId && restoredTopicId !== activeTopic) {
      onRestoreTopic(restoredTopicId, returnCandidate);
    }
  }, [activeTopic, returnCandidate, restoredTopicId, onRestoreTopic]);
  const featured = new Set(featuredIds);
  const previews = new Map<string, string>();
  for (const entry of [...mainEntries, ...questions]) {
    const example = (entry.inquiry?.observations ?? entry.observations).find(
      item => !featured.has(item.id) && item.evidence.length && item.summary.trim() && item.summary !== entry.label,
    );
    if (example) {
      featured.add(example.id);
      previews.set(entry.id, example.summary);
    }
  }

  useEffect(() => {
    if (!moveToDetails.current) return;
    moveToDetails.current = false;
    if (selected && window.matchMedia('(max-width: 1050px)').matches) {
      detail.current?.scrollIntoView({ block: 'start' });
      detail.current?.focus({ preventScroll: true });
    }
  }, [selected?.id]);

  function row(entry: Entry) {
    const action = entry.inquiry ? '問い合わせの原文を見る' : entry.theme ? '関連する声と原文を比べる' : '届いた声と根拠を見る';
    const preview = activeTopic === entry.id ? undefined : previews.get(entry.id);
    return <div key={entry.id} id={'related-' + entry.id} className={entry.theme ? 'semantic-theme' : entry.inquiry ? 'inquiry-topic' : 'results-topic'}>
      <button type="button" className="results-topic-button" id={'open-topic-' + entry.id} aria-expanded={activeTopic === entry.id}
        aria-describedby={preview ? 'topic-preview-' + entry.id : undefined}
        aria-controls={activeTopic === entry.id ? 'results-topic-detail' : undefined}
        onClick={() => { moveToDetails.current = activeTopic !== entry.id; onToggleTopic(entry.id); }}>
        <span className="topic-row-copy">
          <span className="topic-row-label">{entry.label}</span>
          {preview && <span id={'topic-preview-' + entry.id} aria-hidden="true" className="topic-row-preview">{preview}</span>}
        </span>
        <span className="topic-row-meta">{entry.opinions}件 <span>· {entry.conversations}会話</span></span>
        <span className="sr-only">{action}</span>
        <ChevronRight size={16} aria-hidden="true"/>
      </button>
    </div>;
  }
  function comparison(entry: Entry) {
    const theme = entry.theme;
    const summary = theme?.comparison;
    if (!theme || !summary || !entry.observations.length) return null;
    const partial = entry.observations.length < theme.observations.length;
    const places = partial ? [...new Set(entry.observations.map(item => item.location || '場所の特定なし'))] : summary.locations;
    const sentiments = partial ? [...new Set(entry.observations.map(item => item.sentiment).filter(Boolean))] : summary.sentiments;
    return <section className="semantic-comparison-summary" aria-label="共通点と違い">
      <h4>共通点と違い</h4>
      {!partial && summary.commonality && <p>{summary.commonality}</p>}
      {!partial && !!summary.differences?.length && <ul>{summary.differences.map(difference => <li key={difference}>{difference}</li>)}</ul>}
      <dl>
        {!!places?.length && <div><dt>語られた場所</dt><dd>{places.join('／')}</dd></div>}
        {!!sentiments?.length && <div><dt>体験の評価</dt><dd>{sentiments.map(value => value && displaySentiment(value)).join('／')}</dd></div>}
      </dl>
      {!partial && !!summary.uncertainty?.length && <p className="knowledge-caution">不確かな点は{summary.uncertainty.join('／')}です。</p>}
    </section>;
  }
  if (!mainEntries.length && !tentative.length && !questions.length && !edit) return null;

  return <section className="semantic-themes" aria-label="意味が関連する話題">
    <div className={selected ? 'topic-workspace has-topic' : 'topic-workspace'}>
      <div className="topic-index">
        <div className="semantic-theme-grid">{mainEntries.map(row)}</div>
        {!!questions.length && <section className="inquiry-results" aria-label="施設案内への問い合わせ">
          <h3>施設案内への問い合わせ</h3>
          <div className="inquiry-topic-list">{questions.map(row)}</div>
        </section>}
        {!!tentative.length && <details className="possible-topics" open={tentative.some(item => item.id === activeTopic) || undefined}>
          <summary>関連の候補（{tentative.length}件）</summary>
          <div className="semantic-theme-grid">{tentative.map(row)}</div>
        </details>}
      </div>
      {selected && <section key={selected.id} ref={detail} className="topic-detail" id="results-topic-detail" aria-label="話題の詳細" tabIndex={-1}>
        <header className="topic-detail-header">
          <div><h3>{selected.label}</h3><p>{selected.opinions}件 · {selected.conversations}会話</p></div>
          <button className="text-button topic-close" type="button" onClick={() => {
            document.getElementById('open-topic-' + selected.id)?.focus();
            onToggleTopic(selected.id);
          }}><X size={17} aria-hidden="true"/>閉じる</button>
        </header>
        {selected.inquiry ? <InquiryEvidence topic={selected.inquiry} reviewUrl={reviewUrl}/> : <div className="topic-row-body">
          {selected.theme?.hidden
            ? <div className="semantic-empty">
                <p>一覧から外した話題です。</p>
                {canEdit && <button type="button" className="button secondary" disabled={saving}
                  onClick={() => selected.theme && void restore(selected.theme)}>話題を一覧に戻す</button>}
              </div>
            : !selected.observations.length && <p className="semantic-empty">現在、この話題への関連付けは0件です。</p>}
          {error && !edit && <p className="results-error" role="alert">{error}</p>}
          {selected.theme?.relatedness === 'possible' && <p className="semantic-possible">関連の候補です。別の話題である可能性があります。</p>}
          {comparison(selected)}
          {showObservations(selected.observations, selected.id, selected.label)}
          {!!selected.theme?.knowledge_results?.length && <KnowledgeReferences sources={selected.theme.knowledge_results}/>}
          {selected.theme && <details className="semantic-method"><summary>{canEdit ? '関連付けの根拠と変更' : '関連付けの根拠'}</summary>
            <p>{selected.theme.reason}</p>
            <p>話題ごとの件数には同じ声が含まれる場合があります。同じ出来事や原因かどうかは原文で確かめられます。</p>
            {selected.theme.update && <p>前回の整理から、追加{selected.theme.update.added_ids?.length || 0}件、変更{selected.theme.update.changed_ids?.length || 0}件、対象外{selected.theme.update.removed_ids?.length || 0}件。</p>}
            {canEdit && !selected.theme.hidden && <button className="text-button" onClick={() => selected.theme && startEdit(selected.theme)} disabled={saving}>この話題の関連付けを調整</button>}
          </details>}
        </div>}
    {notice && <p className="knowledge-notice" role="status">{notice}</p>}
    {edit && <form className="panel semantic-theme-editor" ref={editor} onSubmit={save} aria-label="話題の関連付けを編集"><h3>話題の関連付けを調整</h3>{error && <button className="button secondary" type="button" disabled={checking || saving} onClick={() => void checkLatest()}>{checking && <LoaderCircle size={16} className="spin"/>}最新の関連付けを確認</button>}{latest && <section className="knowledge-recovery" aria-label="最新の関連付け"><h4>{latest.label}</h4><p>{latest.member_ids.length}件の声が関連付いています。下の入力は保持しています。</p><ul>{latest.observations.map(item => <li key={item.id}>{item.summary}</li>)}</ul><button className="button secondary" type="button" onClick={rebase}>最新の関連付けへ変更を引き継ぐ</button></section>}<p>このまとめの名前と、関連する声を調整できます。別の出来事の統合や、発言の事実認定は行いません。</p><fieldset disabled={saving}><label>話題名<input aria-label="話題名" value={edit.label} required maxLength={120} onChange={event => setEdit({ ...edit, label: event.target.value })}/></label><fieldset className="semantic-members"><legend>この話題に関連する声</legend>{options.map(observation => <label key={observation.id} data-observation-id={observation.id}><input type="checkbox" checked={edit.memberIds.includes(observation.id)} onChange={event => setEdit({ ...edit, memberIds: event.target.checked ? [...edit.memberIds, observation.id] : edit.memberIds.filter(id => id !== observation.id) })}/><span>{observation.summary}{observation.location && <small>{observation.location}</small>}{observation.evidence[0]?.quote && <q className="semantic-member-quote">{observation.evidence[0].quote}</q>}</span></label>)}</fieldset><label>変更メモ（任意）<textarea aria-label="話題の変更メモ" rows={2} maxLength={2000} value={edit.note} onChange={event => setEdit({ ...edit, note: event.target.value })}/></label><div className="results-actions"><button className="button" disabled={!dirty || !edit.label.trim()}>{saving && <LoaderCircle size={17} className="spin"/>}関連付けを保存</button><button type="button" className="button secondary" onClick={() => { if (confirmLeave()) setEdit(null); }}>取り消す</button></div></fieldset>{error && <p className="results-error" role="alert">{error}</p>}</form>}
      </section>}
    </div>
  </section>;
}
