import { useEffect, useRef, useState, type ChangeEvent } from 'react';
import { ArrowLeft, FileUp, LoaderCircle, Plus } from 'lucide-react';
import { api, ApiResponseError } from '../api';
import { useUnsavedChanges } from '../navigation';
import type { KnowledgeSource } from './KnowledgePage';
import { StaffToolButton } from './StaffToolButton';

interface ImportItem { external_id: string; title: string; content: string; source_id?: string; expected_revision?: number; [key: string]: unknown }
interface ImportPreview { fingerprint: string; can_apply: boolean; counts: { create: number; update: number; unchanged: number; error: number }; items: { index: number; external_id: string; source_id?: string; action: 'create' | 'update' | 'unchanged' | 'error'; current_revision?: number; next_version?: number; title: string; errors: string[]; warnings: string[] }[]; notices?: string[] }
interface ImportResult { state: string; replayed: boolean; counts: ImportPreview['counts']; sources: KnowledgeSource[]; receipt_id: string }
const actionLabel = { create: '新規登録', update: '新版へ更新', unchanged: '変更なし', error: '修正が必要' };
const LIMIT_BYTES = 500_000;
const MAX_ITEMS = 30;
const newItem = (): ImportItem => ({ external_id: crypto.randomUUID(), title: '', content: '', status: 'draft' });
const serialize = (items: ImportItem[]) => JSON.stringify(items, null, 2);
const stringValue = (value: unknown) => typeof value === 'string' ? value : '';
const revisionFields = {
  title: '資料名', content: '案内本文', status: '使用状態', source_type: '資料の種類',
  source_url: '出典URL', source_updated_at: '資料の更新日', fictional: '架空資料',
  effective_from: '適用開始日', effective_to: '適用終了日',
} as const;
type RevisionField = keyof typeof revisionFields;
type VersionChoice = 'latest' | 'draft';

function readItems(input: string): ImportItem[] {
  if (new TextEncoder().encode(input).length > LIMIT_BYTES) throw new Error('資料データは500KB以内にしてください。');
  let value: unknown;
  try { value = JSON.parse(input.replace(/^\uFEFF/, '')); } catch { throw new Error('JSONの形式を確認してください。資料の配列、またはitemsに配列を持つ形式を使えます。'); }
  const items = Array.isArray(value) ? value : value && typeof value === 'object' && 'items' in value ? value.items : null;
  if (!Array.isArray(items) || items.length > MAX_ITEMS) throw new Error('1〜30件の資料をまとめて指定してください。');
  if (items.some(item => !item || typeof item !== 'object' || Array.isArray(item))) throw new Error('各資料は資料名・本文などを持つJSONオブジェクトにしてください。');
  return items as ImportItem[];
}

function asImportItem(source: KnowledgeSource): ImportItem {
  return {
    external_id: source.external_id || `existing-${source.source_id}`,
    source_id: source.source_id,
    expected_revision: source.revision,
    title: source.title,
    content: source.content,
    source_type: source.source_type,
    source_url: source.source_url,
    source_updated_at: source.source_updated_at || null,
    status: source.status,
    fictional: source.fictional,
    effective_from: source.effective_from,
    effective_to: source.effective_to,
  };
}

function fieldValue(item: ImportItem, field: RevisionField) {
  const value = item[field];
  if (field === 'status') return value ?? 'draft';
  if (field === 'source_type') return value ?? 'manual';
  if (field === 'fictional') return value === true || item.source_type === 'fictional';
  return value === '' ? null : value ?? null;
}

function compareRevision(draft: ImportItem, latest: KnowledgeSource, original?: KnowledgeSource) {
  const current = asImportItem(latest);
  const baseline = original && original.revision === draft.expected_revision ? asImportItem(original) : null;
  const merged: ImportItem = { ...draft, expected_revision: latest.revision };
  const conflicts: RevisionField[] = [];
  for (const field of Object.keys(revisionFields) as RevisionField[]) {
    const oldValue = baseline ? fieldValue(baseline, field) : undefined;
    const newValue = fieldValue(current, field);
    const editValue = fieldValue(draft, field);
    if (newValue === editValue || (baseline && newValue === oldValue)) continue;
    if (baseline && editValue === oldValue) Object.assign(merged, { [field]: current[field] });
    else conflicts.push(field);
  }
  return { current, merged, conflicts };
}

function revisionLabel(field: RevisionField, item: ImportItem) {
  const value = fieldValue(item, field);
  if (field === 'status') return ({ draft: '下書き', active: '案内に使用', retired: '使用終了' } as Record<string, string>)[String(value)] || String(value);
  if (field === 'source_type') return ({ manual: '担当者が登録した案内', official_document: '施設の公式資料', fictional: '架空資料' } as Record<string, string>)[String(value)] || String(value);
  if (field === 'fictional') return value ? 'はい' : 'いいえ';
  return value == null ? '未設定' : String(value);
}

export default function KnowledgeBulkImport({ facilityId, sources, onSaved, onReloaded, onClose }: { facilityId: string; sources: KnowledgeSource[]; onSaved: (items: KnowledgeSource[]) => void; onReloaded: (items: KnowledgeSource[]) => void; onClose: () => void }) {
  const [input, setInput] = useState(() => serialize([newItem()]));
  const [preview, setPreview] = useState<ImportPreview | null>(null), [saved, setSaved] = useState<ImportResult | null>(null);
  const [busy, setBusy] = useState<'preview' | 'save' | 'latest' | ''>(''), [error, setError] = useState(''), [baseline, setBaseline] = useState(input);
  const [conflict, setConflict] = useState(false);
  const [latest, setLatest] = useState<KnowledgeSource[] | null>(null);
  const [choices, setChoices] = useState<Record<string, Partial<Record<RevisionField, VersionChoice>>>>({});
  const originals = useRef(new Map(sources.map(source => [source.source_id, source])));
  const submission = useRef<{ fingerprint: string; id: string } | null>(null), running = useRef(false), editNumber = useRef(0);
  const firstNewField = useRef<HTMLInputElement | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => { heading.current?.focus(); }, []);
  const confirmLeave = useUnsavedChanges(!!busy || input !== baseline, busy === 'save' ? '資料をまとめて保存中です。移動しても保存される場合があります。移動しますか？' : '一括登録の未保存入力を破棄して移動しますか？');
  const changeInput = (value: string) => {
    editNumber.current += 1;
    setInput(value); setPreview(null); setSaved(null); setError(''); setChoices({});
  };
  let rows: ImportItem[] | null = null;
  try { rows = readItems(input); } catch { /* Keep invalid advanced input editable. */ }
  const updateRow = (index: number, updates: Partial<ImportItem>) => {
    if (rows) changeInput(serialize(rows.map((item, i) => i === index ? { ...item, ...updates } : item)));
  };
  const addRow = () => {
    if (!rows || rows.length >= MAX_ITEMS) return;
    changeInput(serialize([...rows, newItem()]));
    requestAnimationFrame(() => firstNewField.current?.focus());
  };
  const readFile = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]; event.target.value = '';
    if (!file) return;
    if (!confirmLeave()) return;
    if (file.size > LIMIT_BYTES) { setError('ファイルは500KB以内にしてください。'); return; }
    const revision = ++editNumber.current;
    try {
      const text = await file.text();
      if (revision === editNumber.current && !running.current) changeInput(text);
    } catch {
      if (revision === editNumber.current) setError('ファイルを読めませんでした。テキストを貼り付けてください。');
    }
  };
  const inspect = async () => {
    if (running.current) return;
    setError(''); setSaved(null); setPreview(null);
    try {
      const items = readItems(input);
      if (!items.length) throw new Error('確認する資料を追加してください。');
      running.current = true; setBusy('preview');
      const result = await api<ImportPreview>('/knowledge/import/preview', 'POST', { facility_id: facilityId, items });
      setPreview(result); setConflict(false);
    } catch (reason) { setError(reason instanceof Error ? reason.message : '内容を確認できませんでした。入力は残しています。'); }
    finally { running.current = false; setBusy(''); }
  };
  const apply = async () => {
    if (!preview?.can_apply || running.current) return;
    setError('');
    try {
      const items = readItems(input); running.current = true; setBusy('save');
      if (submission.current?.fingerprint !== preview.fingerprint) submission.current = { fingerprint: preview.fingerprint, id: crypto.randomUUID() };
      const result = await api<ImportResult>('/knowledge/import', 'POST', { facility_id: facilityId, items, preview_fingerprint: preview.fingerprint, client_request_id: submission.current.id });
      const savedInput = serialize(result.sources.map(asImportItem));
      setInput(savedInput); setSaved(result); setBaseline(savedInput); setPreview(null);
      setLatest(null); setConflict(false);
      result.sources.forEach(source => originals.current.set(source.source_id, source));
      onSaved(result.sources);
    } catch (reason) {
      if (reason instanceof ApiResponseError && reason.status >= 400 && reason.status < 500) setPreview(null);
      if (reason instanceof ApiResponseError && reason.status === 409) setConflict(true);
      setError(reason instanceof Error ? reason.message : '保存結果を取得できませんでした。');
    }
    finally { running.current = false; setBusy(''); }
  };
  const example = () => {
    if (!confirmLeave()) return;
    changeInput(JSON.stringify([{ external_id: 'fictional-rest-guide', title: '架空・休憩場所の案内', content: '動作確認用の架空資料です。展望エリアの東側に休憩スペースがあります。現地の空席は確認していません。', source_type: 'fictional', fictional: true, status: 'draft', effective_from: null, effective_to: null }], null, 2));
  };
  const exportExisting = () => {
    if (!confirmLeave()) return;
    sources.forEach(source => originals.current.set(source.source_id, source));
    changeInput(serialize(sources.map(asImportItem)));
  };
  const loadLatest = async () => {
    if (running.current) return;
    running.current = true; setBusy('latest'); setError('');
    try {
      const current = await api<KnowledgeSource[]>('/knowledge?' + new URLSearchParams({ facility_id: facilityId }));
      setLatest(current); setChoices({}); setConflict(false); onReloaded(current);
    } catch {
      setError('最新版を取得できませんでした。入力は保持しています。');
    } finally { running.current = false; setBusy(''); }
  };
  const mismatches = (rows || []).flatMap((row, index) => {
    const source = latest?.find(item => row.source_id ? item.source_id === row.source_id : item.external_id === row.external_id);
    if (!source || (row.expected_revision === source.revision && row.source_id === source.source_id)) return [];
    return [{ row, index, source, ...compareRevision(row, source, originals.current.get(source.source_id)) }];
  });
  const previewConflict = preview?.items.some(item => item.action === 'error' && item.current_revision != null && item.current_revision !== rows?.[item.index]?.expected_revision);
  return <section className="knowledge-bulk" aria-label="資料をまとめて登録・更新" onKeyDown={event => {
    if (event.key !== 'Escape' || event.defaultPrevented || busy) return;
    event.preventDefault();
    if (confirmLeave()) onClose();
  }}>
    <header className="knowledge-bulk-header"><h2 ref={heading} tabIndex={-1}>資料をまとめて登録・更新</h2>
      <StaffToolButton label="一括登録を閉じる" icon={ArrowLeft} tooltipSide="left" disabled={!!busy} onClick={() => { if (confirmLeave()) onClose(); }}/>
    </header>
    <fieldset disabled={!!busy}>
      <button className="text-button knowledge-load-existing" type="button" disabled={!sources.length || sources.length > MAX_ITEMS} onClick={exportExisting}>登録済み資料を編集用に読み込む</button>
      {rows ? <div className="knowledge-edit-rows">{rows.map((item, index, items) => (
        <fieldset key={`${item.external_id}-${index}`} className="knowledge-entry">
          <legend>{`資料 ${index + 1}`}{item.source_id && ' · 登録済み'}</legend>
          <div className="knowledge-entry-fields">
            <label>資料名<input ref={index === items.length - 1 ? firstNewField : undefined} aria-label={`資料${index + 1}の名前`} value={stringValue(item.title)} maxLength={160} onChange={event => updateRow(index, { title: event.target.value })}/></label>
            <label>案内本文<textarea aria-label={`資料${index + 1}の本文`} rows={3} maxLength={20000} value={stringValue(item.content)} onChange={event => updateRow(index, { content: event.target.value })}/></label>
          </div>
          <details><summary>使用状態・適用期間・出典</summary>
            <label>使用状態<select value={stringValue(item.status) || 'draft'} onChange={event => updateRow(index, { status: event.target.value })}><option value="draft">下書き</option><option value="active">案内に使用</option><option value="retired">使用終了</option></select></label>
            <div className="knowledge-dates">
              <label>適用開始日<input type="date" value={stringValue(item.effective_from)} onChange={event => updateRow(index, { effective_from: event.target.value || null })}/></label>
              <label>適用終了日<input type="date" value={stringValue(item.effective_to)} onChange={event => updateRow(index, { effective_to: event.target.value || null })}/></label>
            </div>
            <label>資料の種類<select value={stringValue(item.source_type) || 'manual'} onChange={event => updateRow(index, { source_type: event.target.value, fictional: event.target.value === 'fictional' || item.fictional === true })}><option value="manual">担当者が登録した案内</option><option value="official_document">施設の公式資料</option><option value="fictional">開発・デモ用の架空資料</option></select></label>
            <label>出典URL<input type="url" value={stringValue(item.source_url)} onChange={event => updateRow(index, { source_url: event.target.value || null })}/></label>
            <label className="knowledge-check"><input type="checkbox" checked={item.fictional === true || item.source_type === 'fictional'} disabled={item.source_type === 'fictional'} onChange={event => updateRow(index, { fictional: event.target.checked })}/>架空の資料</label>
          </details>
          <button className="text-button knowledge-remove-row" type="button" aria-label={`資料${index + 1}を入力から外す`} onClick={() => changeInput(serialize(rows.filter((_, i) => i !== index)))}>入力から外す</button>
        </fieldset>
      ))}</div> : <p className="knowledge-caution">行で表示できない入力があります。ファイル・JSONから内容を確かめてください。</p>}
      <button className="button secondary knowledge-add-row" type="button" onClick={addRow} disabled={!rows || rows.length >= MAX_ITEMS}><Plus size={17}/>入力欄を追加</button>
      <details className="knowledge-json"><summary>ファイル・JSONから入力</summary>
        <div className="knowledge-bulk-actions"><label className="button secondary knowledge-file"><FileUp size={17}/>JSONファイルを選ぶ<input type="file" accept=".json,application/json" aria-label="一括登録するJSONファイル" onChange={event => void readFile(event)}/></label><button className="text-button" type="button" onClick={example}>架空の入力例を入れる</button></div>
        <label>資料データ（JSON）<textarea aria-label="一括登録する資料データ" value={input} onChange={event => changeInput(event.target.value)} rows={7} spellCheck={false}/></label>
        <p>最大30資料・500KB。既存資料の更新では資料IDと改訂番号を引き継ぎます。</p>
      </details>
      <div className="results-actions"><button type="button" className={preview?.can_apply ? 'button secondary' : 'button'} disabled={rows?.length === 0} onClick={() => void inspect()}>{busy === 'preview' && <LoaderCircle className="spin" size={17}/>}保存前に内容を確認</button></div>
    </fieldset>
    {error && <p className="results-error" role="alert">{error}<span className="knowledge-error-help">{preview ? '入力は保持しています。同じ保存操作でもう一度、結果を確認できます。' : '入力は保持しています。内容を確かめてから、もう一度確認してください。'}</span></p>}
    {preview && <section className="knowledge-import-preview" aria-label="一括登録の保存前確認"><h3>保存する内容</h3><p>{preview.counts.create}件追加 · {preview.counts.update}件更新 · {preview.counts.unchanged}件変更なし{preview.counts.error > 0 && ` · ${preview.counts.error}件に修正が必要`}</p><div className="knowledge-import-rows">{preview.items.map((item, index) => <article key={item.index ?? index} className={item.action === 'error' ? 'has-error' : ''}><header><strong>{item.title || `${index + 1}件目の資料`}</strong><span>{actionLabel[item.action]}{item.next_version && item.action !== 'unchanged' && ` · 第${item.next_version}版`}</span></header>{item.errors?.map((message, n) => <p className="knowledge-row-error" key={n}>{message}</p>)}{item.warnings?.map((message, n) => <p className="knowledge-row-warning" key={n}>{message}</p>)}</article>)}</div>{preview.notices?.map((message, index) => <p className="knowledge-caution" key={index}>{message}</p>)}{!preview.can_apply && <p className="knowledge-caution">修正が必要な資料があります。全件を確認できるまで保存しません。</p>}<button type="button" className="button" disabled={!preview.can_apply || !!busy} onClick={() => void apply()}>{busy === 'save' && <LoaderCircle className="spin" size={17}/>}確認した内容をまとめて保存</button></section>}
    {(conflict || previewConflict) && <button type="button" className="button secondary" disabled={!!busy} onClick={() => void loadLatest()}>{busy === 'latest' && <LoaderCircle className="spin" size={17}/>}競合した資料を最新版と見比べる</button>}
    {latest && <section className="knowledge-recovery" aria-label="一括登録と最新版の比較">
      <h3>最新版と入力を見比べる</h3>
      {mismatches.length ? <p>両方で変わった項目は、残す内容を選んでください。</p> : <p>この入力に改訂番号が異なる資料はありません。保存前の確認をもう一度行ってください。</p>}
      {mismatches.map(({ row, index, source, current, merged, conflicts }) => <article className="knowledge-reconcile-row" key={source.source_id + ':' + index}>
        <h4>{row.title || source.title} <small>保存済みの第{source.version}版</small></h4>
        {conflicts.map(field => <fieldset key={field} className="knowledge-version-options" disabled={!!busy}>
          <legend>{revisionFields[field]}</legend>
          {(['latest', 'draft'] as const).map(option => <label key={option}>
            <input type="radio" name={`revision-${index}-${field}`} checked={choices[source.source_id]?.[field] === option} onChange={() => setChoices(previous => ({ ...previous, [source.source_id]: { ...previous[source.source_id], [field]: option } }))} />
            <span><strong>{option === 'latest' ? '最新版' : '自分の入力'}</strong><span>{revisionLabel(field, option === 'latest' ? current : row)}</span></span>
          </label>)}
        </fieldset>)}
        {!conflicts.length && <p>競合する項目はありません。変更した項目だけを最新版に引き継げます。</p>}
        <button type="button" className="button secondary" disabled={!!busy || conflicts.some(field => !choices[source.source_id]?.[field])} onClick={() => {
          const adopted = { ...merged, source_id: source.source_id };
          for (const field of conflicts) {
            if (choices[source.source_id]?.[field] === 'latest') Object.assign(adopted, { [field]: current[field] });
          }
          originals.current.set(source.source_id, source);
          updateRow(index, adopted);
        }}>この資料を最新版へ引き継ぐ</button>
      </article>)}
    </section>}
    {saved && <p className="knowledge-notice" role="status">保存結果　登録{saved.counts.create}件 · 更新{saved.counts.update}件 · 変更なし{saved.counts.unchanged}件{saved.replayed && '。前回の保存結果を確認しました。'}</p>}
  </section>;
}
