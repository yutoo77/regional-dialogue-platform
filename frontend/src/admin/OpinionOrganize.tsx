import { useEffect, useRef, useState, type FormEvent } from 'react';
import { LoaderCircle } from 'lucide-react';
import { api, type Candidate, type Conversation, type Survey } from '../api';
import { useUnsavedChanges } from '../navigation';
import { Dialog } from './OpinionDialogs';
import type { OpinionTopic, OpinionVoice } from './opinionTopics';
import type { SemanticTheme } from './SemanticThemes';
import type { SurveyDisplay } from './topicDisplay';

type Action = 'category' | 'move' | 'unlink' | 'rename' | 'merge' | 'hide';
type ThemeCollection = { state: string; version: number; themes: SemanticTheme[] };
const actions: Record<Action, string> = {
  category: '分類を変える',
  move: '別の話題へ移す',
  unlink: 'この話題から外す',
  rename: '話題名を変える',
  merge: '別の話題にまとめる',
  hide: '話題を外す',
};

interface Props {
  surveyId: string;
  origin: string | null;
  schemaId: string | null;
  topic: OpinionTopic;
  themeId?: string;
  voice?: OpinionVoice;
  display?: SurveyDisplay | null;
  onClose: () => void;
  onSaved: (message: string, nextTopic?: string) => void;
}

export default function OpinionOrganize({ surveyId, origin, schemaId, topic, themeId, voice, display, onClose, onSaved }: Props) {
  const [action, setAction] = useState<Action>(voice ? 'move' : 'rename');
  const [candidate, setCandidate] = useState<Candidate | null>(null);
  const [categories, setCategories] = useState<string[]>([]);
  const [collection, setCollection] = useState<ThemeCollection | null>(null);
  const [category, setCategory] = useState('');
  const [name, setName] = useState(topic.title);
  const [target, setTarget] = useState('');
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [loadingVoice, setLoadingVoice] = useState(!!voice);
  const [loadingThemes, setLoadingThemes] = useState(true);
  const [voiceError, setVoiceError] = useState('');
  const [themeError, setThemeError] = useState('');
  const [error, setError] = useState('');
  const submitting = useRef(false);

  useEffect(() => {
    if (!voice?.conversation_id) return;
    const controller = new AbortController();
    void Promise.all([
      api<Conversation>('/conversations/' + encodeURIComponent(voice.conversation_id), 'GET', undefined, controller.signal),
      api<Survey>('/surveys/' + encodeURIComponent(surveyId), 'GET', undefined, controller.signal),
    ]).then(([conversation, survey]) => {
      if (controller.signal.aborted) return;
      const found = conversation.survey_id === surveyId && conversation.candidates.find(item => item.id === voice.id);
      const schema = found && survey.schemas.find(item => item.id === found.schema_id);
      if (!found || !schema) throw new Error('この声の分類を取得できませんでした。');
      setCandidate(found);
      setCategory(found.category);
      setCategories(schema.categories);
    }).catch(reason => {
      if (!controller.signal.aborted) setVoiceError(reason instanceof Error ? reason.message : 'この声の分類を取得できませんでした。');
    }).finally(() => { if (!controller.signal.aborted) setLoadingVoice(false); });
    return () => controller.abort();
  }, [voice?.id, voice?.conversation_id, surveyId]);

  useEffect(() => {
    const controller = new AbortController();
    const params = new URLSearchParams({ survey_id: surveyId });
    if (origin) params.set('origin', origin);
    if (schemaId) params.set('schema_id', schemaId);
    void api<ThemeCollection>('/themes?' + params, 'GET', undefined, controller.signal)
      .then(result => {
        if (controller.signal.aborted) return;
        setCollection(result);
        const stored = result.themes.find(item => item.id === themeId);
        if (stored) setName(stored.label);
      }).catch(reason => {
        if (!controller.signal.aborted) setThemeError(reason instanceof Error ? reason.message : '話題を取得できませんでした。');
      }).finally(() => { if (!controller.signal.aborted) setLoadingThemes(false); });
    return () => controller.abort();
  }, [surveyId, origin, schemaId, themeId]);

  const source = collection?.themes.find(theme => theme.id === themeId);
  const current = collection?.state === 'current';
  const group = voice ? (voice.section === 'inquiry' ? 'inquiry' : 'experience') : (source?.topic_type ?? 'experience');
  const targetSchema = candidate?.schema_id ?? voice?.schema_id ?? source?.schema_id;
  const targets = current && targetSchema ? (collection?.themes ?? []).filter(theme =>
    theme.id !== source?.id && theme.schema_id === targetSchema && (theme.topic_type ?? 'experience') === group
    && !theme.hidden && theme.relatedness !== 'possible' && (!candidate || !theme.member_ids.includes(candidate.id))) : [];
  const available: Action[] = voice
    ? ['category', 'move', ...(themeId ? ['unlink'] as const : [])]
    : ['rename', ...(topic.tentative ? [] : ['merge'] as const), 'hide'];
  const destination = targets.find(item => item.id === target);
  const newExclusions = [...new Set([...(source?.excluded_ids ?? []), ...(voice ? [voice.id] : [])])];
  const categoryChanged = !!candidate && categories.includes(category) && candidate.category !== category;
  const ready = {
    category: categoryChanged,
    move: !!origin && !!candidate && !!destination && current,
    unlink: !!source && !!voice && source.member_ids.includes(voice.id) && current && newExclusions.length <= 200,
    rename: !!source && !!name.trim() && name.trim() !== source.label && current,
    merge: !!origin && !!source && !!destination && current,
    hide: !!source && current,
  }[action];
  const dirty = categoryChanged || !!target || !!note || (name !== (source?.label ?? topic.title));
  const confirm = useUnsavedChanges(dirty || busy, '整理の変更を取り消しますか？');
  const displaySchema = display?.schemas.find(item => item.schema_id === candidate?.schema_id);
  const useVoice = action === 'category' || action === 'move';
  const useThemes = action !== 'category';
  const isLoading = (useVoice && loadingVoice) || (useThemes && loadingThemes);

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!ready || submitting.current) return;
    submitting.current = true;
    setBusy(true);
    setError('');
    try {
      if (action === 'category' && candidate) {
        await api('/candidates/' + encodeURIComponent(candidate.id), 'PATCH', {
          status: candidate.status, category, expected_revision: candidate.revision, note: note.trim(),
        });
        onSaved('分類を変更しました。', source ? topic.id : '');
      } else if ((action === 'move' || action === 'merge') && collection && destination) {
        await api('/themes/adjust', 'POST', {
          operation: action, survey_id: surveyId, origin, schema_id: schemaId,
          expected_version: collection.version, source_topic_id: source?.id ?? null, target_topic_id: destination.id,
          ...(action === 'move' && candidate ? { candidate_id: candidate.id, expected_candidate_revision: candidate.revision } : {}),
          note: note.trim(),
        });
        onSaved(action === 'move' ? '声を別の話題へ移しました。' : '話題をまとめました。', destination.id);
      } else if (source) {
        await api('/themes/' + encodeURIComponent(source.id), 'PATCH', {
          expected_revision: source.revision, scope: { survey_id: surveyId, origin, schema_id: schemaId },
          ...(action === 'rename' ? { label: name.trim() } : action === 'hide' ? { hidden: true } : {
            excluded_ids: newExclusions,
            added_ids: (source.added_ids ?? []).filter(id => id !== voice?.id),
          }),
          note: note.trim(),
        });
        onSaved(action === 'rename' ? '話題名を変更しました。' : action === 'hide' ? '話題を外しました。' : '声を話題から外しました。',
          action === 'hide' || action === 'unlink' && source.member_ids.length === 1 ? '' : topic.id);
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '整理を保存できませんでした。');
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  return <Dialog title={voice ? '話題と分類を編集' : '話題を編集'} onClose={onClose} canClose={() => !busy && confirm()}>
    <p className="opinion-dialog-feedback">{voice?.summary || topic.title}</p>
    <form className="opinion-case-form opinion-organize-form" onSubmit={event => void save(event)}>
      <fieldset disabled={busy}>
        <label>操作
          <select value={action} onChange={event => {
            setAction(event.target.value as Action);
            setTarget('');
            setError('');
          }}>
            {available.map(item => <option key={item} value={item}>{actions[item]}</option>)}
          </select>
        </label>
        {isLoading && <p role="status" className="opinion-loading"><LoaderCircle size={17} className="spin" aria-hidden="true"/>整理に使う項目を読み込み中</p>}
        {useVoice && voiceError && <p role="alert" className="opinion-error">{voiceError}</p>}
        {useThemes && themeError && <p role="alert" className="opinion-error">{themeError}</p>}
        {useThemes && !loadingThemes && !themeError && !current && collection?.state !== 'not_prepared' &&
          <p className="opinion-dialog-feedback">話題が更新されています。最新の意見を開いてから整理してください。</p>}
        {action === 'category' && !!candidate && <label>分類
          <select value={category} onChange={event => setCategory(event.target.value)}>
            {!categories.includes(candidate.category) && <option value={candidate.category}>{candidate.category}（現在）</option>}
            {categories.map(item => {
              const label = displaySchema?.categories.find(entry => entry.category === item)?.display_name;
              return <option key={item} value={item}>{label && item !== label ? label + '（' + item + '）' : item}</option>;
            })}
          </select>
        </label>}
        {(action === 'move' || action === 'merge') && !isLoading && !themeError && <>
          {targets.length > 0 ? <label>{action === 'move' ? '移動先' : 'まとめる先'}
            <select value={target} onChange={event => setTarget(event.target.value)}>
              <option value="">話題を選ぶ</option>
              {targets.map(theme => <option value={theme.id} key={theme.id}>{theme.label}（{theme.member_ids.length}件）</option>)}
            </select>
          </label> : <p className="opinion-dialog-feedback">この調査の設定版と意見の種類に合う話題はありません。</p>}
          {action === 'merge' && destination && source && <p className="opinion-dialog-feedback">「{source.label}」の声を「{destination.label}」にまとめます。</p>}
        </>}
        {action === 'rename' && source && <label>話題名<input value={name} onChange={event => setName(event.target.value)} maxLength={120} required/></label>}
        {(action === 'unlink' || action === 'hide') && <p className="opinion-dialog-feedback">話題から外れた声は一覧から確認できます。</p>}
        {action === 'unlink' && newExclusions.length > 200 &&
          <p className="opinion-dialog-feedback">この画面で外せる声は合計200件までです。</p>}
        {ready && <label>変更メモ（任意）<textarea rows={2} maxLength={2000} value={note} onChange={event => setNote(event.target.value)}/></label>}
        {error && <p role="alert" className="opinion-error">{error} 入力は保持しています。</p>}
        <div className="opinion-form-actions">
          <button type="button" className="button secondary" onClick={() => { if (confirm()) onClose(); }}>取消</button>
          <button type="submit" className="button" disabled={!ready || isLoading}>{busy && <LoaderCircle size={17} className="spin" aria-hidden="true"/>}{actions[action]}</button>
        </div>
      </fieldset>
    </form>
  </Dialog>;
}
