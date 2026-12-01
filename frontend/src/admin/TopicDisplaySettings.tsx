import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Check, LoaderCircle } from 'lucide-react';
import { api, ApiResponseError } from '../api';
import { useUnsavedChanges } from '../navigation';
import { topicDisplayFor, topicDisplayPath, topicIcons, type CategoryDisplay, type SchemaDisplay, type SurveyDisplay, type TopicIcon } from './topicDisplay';
import './topic-display.css';

type DraftCategory = CategoryDisplay & { inherit_icon?: true };

const fields = (categories: DraftCategory[]) => categories.map(({ id, display_name, icon, inherit_icon }) => ({
  id, display_name: display_name?.trim() || null, icon, ...(inherit_icon ? { inherit_icon } : {}),
}));

const iconOrigin = { ai: 'AI提案', demo: 'サンプル提案', manual: '手動設定', default: '' };

export default function TopicDisplaySettings({ surveyId }: { surveyId: string }) {
  const [data, setData] = useState<SurveyDisplay | null>(null);
  const [schemaId, setSchemaId] = useState('');
  const [draft, setDraft] = useState<DraftCategory[]>([]);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [reload, setReload] = useState(0);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [conflict, setConflict] = useState(false);
  const savingRef = useRef(false);
  const schema = data?.schemas.find(item => item.schema_id === schemaId);
  const dirty = !!schema && JSON.stringify(fields(schema.categories)) !== JSON.stringify(fields(draft));
  const confirmDiscard = useUnsavedChanges(dirty || saving, saving ? '設定を保存中です。この画面から移動しますか？' : '分類表示の未保存の変更を破棄しますか？');

  useEffect(() => {
    if (!surveyId) return;
    const controller = new AbortController();
    setLoading(true);
    setError('');
    void api<SurveyDisplay>(topicDisplayFor(surveyId), 'GET', undefined, controller.signal).then(result => {
      if (controller.signal.aborted) return;
      const current = result.schemas.find(item => item.schema_id === schemaId) || result.schemas[0];
      setData(result);
      setSchemaId(current?.schema_id ?? '');
      setDraft(current?.categories ?? []);
      setConflict(false);
    }).catch(cause => {
      if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '分類の表示設定を読み込めませんでした。');
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [surveyId, reload]);

  function switchSchema(nextId: string) {
    if (!confirmDiscard()) return;
    setSchemaId(nextId);
    setDraft(data?.schemas.find(item => item.schema_id === nextId)?.categories ?? []);
    setError('');
    setNotice('');
    setConflict(false);
  }

  function update(id: string, patch: Partial<Pick<DraftCategory, 'display_name' | 'icon' | 'icon_source' | 'inherit_icon'>>) {
    setDraft(rows => rows.map(row => row.id === id ? { ...row, ...patch } : row));
    setNotice('');
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!schema || !dirty || savingRef.current || conflict) return;
    savingRef.current = true;
    setSaving(true);
    setError('');
    setNotice('');
    try {
      const saved = await api<SchemaDisplay>(topicDisplayPath + '/' + encodeURIComponent(schema.schema_id), 'PUT', {
        expected_revision: schema.revision, categories: fields(draft),
      });
      setData(current => current && ({
        ...current, schemas: current.schemas.map(item => item.schema_id === saved.schema_id ? saved : item),
      }));
      setDraft(saved.categories);
      setNotice('分類の表示設定を保存しました。');
    } catch (cause) {
      if (cause instanceof ApiResponseError && cause.status === 409) {
        setConflict(true);
        setError('ほかの管理者が先に保存しました。入力した内容を保持しています。');
      } else {
        setError(cause instanceof Error ? cause.message : '保存できませんでした。入力した内容を保持しています。');
      }
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  }

  return <section className="topic-display-settings" aria-label="調査の分類表示">
    {!surveyId && <p>設定する調査を選んでください。</p>}
    {loading && <p role="status">分類を読み込み中です。</p>}
    {error && <p role="alert" className="staff-access-error">{error}</p>}
    {(conflict || !!error && !data) && <button className="button secondary" type="button" disabled={loading} onClick={() => {
      if (confirmDiscard()) { setNotice(''); setReload(value => value + 1); }
    }}>{conflict ? '最新の設定を読み込む' : '再取得'}</button>}
    {!loading && data && !schema && <p>使用可能な収集設定がありません。</p>}
    {schema && <form onSubmit={event => void save(event)}>
      <fieldset disabled={loading || saving}>
        <header className="topic-display-heading">
          <label>収集設定<select aria-label="収集設定の版" value={schemaId} onChange={event => switchSchema(event.target.value)}>
            {data?.schemas.map(item => <option value={item.schema_id} key={item.schema_id}>版 {item.schema_version}{item.active ? ' · 使用中' : ''}</option>)}
          </select></label>
          <p>{schema.revision > 0 ? '表示設定 版 ' + schema.revision : schema.categories.some(row => row.suggested_icon) ? '収集設定から表示' : '標準表示'}</p>
        </header>
        <p>表示名は空欄にすると、元の分類名に戻ります。</p>
        <div className="topic-display-list">
          <div className="topic-display-columns" aria-hidden="true"><span>分類</span><span>表示名</span><span>アイコン</span></div>
          {draft.map(row => {
            const Icon = (topicIcons[row.icon] || topicIcons.default).icon;
            const origin = row.inherit_icon ? '提案を使用' : iconOrigin[row.icon_source ?? 'default'];
            return <div className="topic-display-row" key={row.id}>
              <div className="topic-display-name"><Icon size={19} aria-hidden="true"/><strong>{row.category}</strong></div>
              <label><span>表示名</span><input aria-label={row.category + 'の表示名'} maxLength={100}
                value={row.display_name ?? ''} placeholder={row.category} onChange={event => update(row.id, { display_name: event.target.value })}/></label>
              <div className="topic-display-icon-field">
                <label><span>アイコン</span><select aria-label={row.category + 'のアイコン'} value={row.icon}
                  onChange={event => update(row.id, { icon: event.target.value as TopicIcon, icon_source: 'manual', inherit_icon: undefined })}>
                  {Object.entries(topicIcons).map(([key, option]) => <option key={key} value={key}>{option.name}</option>)}
                </select></label>
                {origin && <span className="topic-display-icon-origin">{origin}</span>}
                {row.icon_source === 'manual' && row.suggested_icon && !row.inherit_icon && <button type="button"
                  className="text-button" aria-label={row.category + 'のアイコンを提案に戻す'}
                  onClick={() => update(row.id, { icon: row.suggested_icon!, inherit_icon: true })}>提案に戻す</button>}
              </div>
            </div>;
          })}
        </div>
        <div className="topic-display-actions">
          <button className="button" type="submit" disabled={!dirty || conflict || saving}>
            {saving ? <LoaderCircle size={16} aria-hidden="true" className="spin"/> : <Check size={16} aria-hidden="true"/>}表示設定を保存
          </button>
          {dirty && !conflict && <button className="text-button" type="button" onClick={() => switchSchema(schemaId)}>変更を取り消す</button>}
          {dirty && <span>未保存の変更</span>}
        </div>
      </fieldset>
      {notice && <p role="status">{notice}</p>}
    </form>}
  </section>;
}
