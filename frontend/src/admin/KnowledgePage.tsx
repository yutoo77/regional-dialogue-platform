import { useEffect, useId, useRef, useState, type FormEvent } from 'react';
import { ArrowLeft, BookOpen, Check, ChevronRight, Ellipsis, FileSearch, Files, LoaderCircle, PencilLine, Plus, Search, X } from 'lucide-react';
import { api, ApiResponseError, dateLabel, type Survey } from '../api';
import { confirmNavigation, useUnsavedChanges } from '../navigation';
import KnowledgeBulkImport from './KnowledgeBulkImport';
import KnowledgeSearch from './KnowledgeSearch';
import { useStaffAccess } from './StaffAccess';
import { StaffToolButton } from './StaffToolButton';
import { opsIdentifier, opsReturnTo } from './opsNavigation';
import './knowledge.css';

export interface KnowledgeSource {
  id: string; source_id: string; facility_id: string; title: string; content: string;
  source_type: 'manual' | 'official_document' | 'fictional'; source_url: string | null;
  status: 'draft' | 'active' | 'retired'; fictional: boolean; revision: number; version: number;
  external_id?: string | null; freshness?: string; effective_from: string | null; effective_to: string | null;
  retrieved_at?: string; source_updated_at?: string | null; notice?: string;
  versions?: { id: string; version: number; status: string; title: string; retrieved_at?: string; effective_from?: string | null; effective_to?: string | null }[];
}
type Draft = Pick<KnowledgeSource, 'title' | 'content' | 'source_type' | 'source_url' | 'status' | 'fictional' | 'effective_from' | 'effective_to' | 'source_updated_at'>;
const emptyDraft = (): Draft => ({ title: '', content: '', source_type: 'manual', source_url: '', status: 'draft', fictional: false, effective_from: '', effective_to: '', source_updated_at: '' });
const draftOf = (source: KnowledgeSource): Draft => ({ title: source.title, content: source.content, source_type: source.source_type, source_url: source.source_url || '', status: source.status, fictional: source.fictional, effective_from: source.effective_from || '', effective_to: source.effective_to || '', source_updated_at: source.source_updated_at || '' });
const statusLabel = { draft: '下書き', active: '案内に使用', retired: '使用終了' };
const sourceTypeLabel = { manual: '担当者が登録した案内', official_document: '施設の公式資料', fictional: '架空資料' };
const freshnessLabel = (source: KnowledgeSource) => {
  if (source.status !== 'active') return statusLabel[source.status];
  if (source.freshness === 'applicable') return '現在の案内';
  if (source.freshness === 'expired') return '期限切れ';
  if (source.freshness === 'future') return '適用前';
  return '適用開始日が不明';
};
const searchKey = (value: string) => value.normalize('NFKC').toLocaleLowerCase('ja').trim();

export default function KnowledgePage({ survey, demoMode }: { survey?: Survey; demoMode: boolean }) {
  const { account, canManage } = useStaffAccess();
  const facilityId = account?.facility_id || survey?.facility_id || survey?.id || '';
  const entry = new URLSearchParams(location.search);
  const returnTo = opsReturnTo(entry.get('return_to'));
  const requestedSource = returnTo ? opsIdentifier(entry.get('source_id')) : '';
  const requestedRevision = returnTo ? opsIdentifier(entry.get('revision_id')) : '';
  const [sources, setSources] = useState<KnowledgeSource[]>([]), [loading, setLoading] = useState(!!facilityId), [error, setError] = useState(''), [notice, setNotice] = useState('');
  const [loadError, setLoadError] = useState(''), [loadRevision, setLoadRevision] = useState(0), [conflict, setConflict] = useState(false);
  const [selected, setSelected] = useState<KnowledgeSource | null>(null), [draft, setDraft] = useState<Draft | null>(null), [baseline, setBaseline] = useState(''), [saving, setSaving] = useState(false);
  const [latest, setLatest] = useState<KnowledgeSource | null>(null), [checking, setChecking] = useState(false);
  const [bulkOpen, setBulkOpen] = useState(false), [searchOpen, setSearchOpen] = useState(false), [filter, setFilter] = useState(() => returnTo && entry.get('freshness') === 'expired' ? 'expired' : 'all'), [nameQuery, setNameQuery] = useState('');
  const [nameSearchOpen, setNameSearchOpen] = useState(false), [toolsOpen, setToolsOpen] = useState(false);
  const scope = useRef(facilityId); scope.current = facilityId;
  const openedTicket = useRef('');
  const detailId = useId(), nameSearchId = useId(), menuId = useId();
  const form = useRef<HTMLFormElement>(null), detailHeading = useRef<HTMLHeadingElement>(null);
  const editButton = useRef<HTMLButtonElement>(null), readTarget = useRef<'heading' | 'edit'>('heading');
  const opener = useRef<HTMLElement | null>(null), addButton = useRef<HTMLButtonElement>(null);
  const contentSearch = useRef<HTMLButtonElement>(null), toolsButton = useRef<HTMLButtonElement>(null), toolsMenu = useRef<HTMLDivElement>(null);
  const nameSearchButton = useRef<HTMLButtonElement>(null), nameInput = useRef<HTMLInputElement>(null);
  const dirty = !!draft && JSON.stringify(draft) !== baseline;
  const confirmLeave = useUnsavedChanges(saving || dirty, saving ? '資料を保存中です。移動すると結果を確認できません。移動しますか？' : '資料の未保存の編集を破棄して移動しますか？');
  useEffect(() => {
    if (nameSearchOpen) nameInput.current?.focus();
  }, [nameSearchOpen]);
  useEffect(() => {
    if (!toolsOpen) return;
    const closeOutside = (event: PointerEvent) => {
      if (event.target instanceof Node && !toolsMenu.current?.contains(event.target)) setToolsOpen(false);
    };
    document.addEventListener('pointerdown', closeOutside);
    return () => document.removeEventListener('pointerdown', closeOutside);
  }, [toolsOpen]);
  useEffect(() => {
    if (!facilityId) return;
    let current = true; setLoading(true); setLoadError('');
    void api<KnowledgeSource[]>('/knowledge?facility_id=' + encodeURIComponent(facilityId)).then(items => {
      if (!current) return;
      setSources(items);
      const ticket = requestedSource && `${facilityId}/${requestedSource}/${requestedRevision}`;
      if (!ticket || openedTicket.current === ticket) return;
      openedTicket.current = ticket;
      const item = items.find(source => source.source_id === requestedSource);
      if (!item) { setError('指定された案内資料が見つかりません。'); return; }
      setSelected(item);
      if (requestedRevision && item.id !== requestedRevision) setNotice('資料が更新されています。現在の版を表示しています。');
    }).catch(() => { if (current) setLoadError('資料を読み込めませんでした。'); }).finally(() => { if (current) setLoading(false); });
    return () => { current = false; };
  }, [facilityId, loadRevision, requestedSource, requestedRevision]);
  useEffect(() => {
    if (!draft) return;
    const input = form.current?.querySelector<HTMLInputElement>('input');
    input?.focus({ preventScroll: true });
    if (window.matchMedia('(max-width: 900px)').matches) form.current?.scrollIntoView({ block: 'start' });
  }, [selected?.source_id, !!draft]);
  const openDocument = (source: KnowledgeSource | undefined, button: HTMLElement) => {
    if (!confirmNavigation()) return;
    opener.current = button; setBulkOpen(false);
    setToolsOpen(false);
    setSearchOpen(false);
    if (source) {
      if (selected?.source_id === source.source_id && !draft) {
        detailHeading.current?.focus({ preventScroll: true });
        return;
      }
      if (selected?.source_id !== source.source_id) setNotice('');
      readTarget.current = 'heading';
      setDraft(null); setSelected(source); setError(''); setConflict(false); return;
    }
    if (!canManage) return;
    const next = emptyDraft(); setSelected(null); setDraft(next); setBaseline(JSON.stringify(next)); setLatest(null); setError(''); setNotice(''); setConflict(false);
  };
  const editSelected = () => {
    if (!selected || !canManage) return;
    const next = draftOf(selected);
    setDraft(next); setBaseline(JSON.stringify(next)); setLatest(null); setError(''); setNotice(''); setConflict(false);
  };
  useEffect(() => {
    if (!selected || draft) return;
    const target = (readTarget.current === 'edit' && editButton.current) || detailHeading.current;
    target?.focus({ preventScroll: true });
    if (window.matchMedia('(max-width: 900px)').matches) detailHeading.current?.scrollIntoView({ block: 'start' });
    readTarget.current = 'heading';
  }, [selected?.source_id, !!draft]);
  const closeEditor = () => {
    if (!confirmLeave()) return;
    setDraft(null); setLatest(null); setSearchOpen(false); setError(''); setConflict(false); setNotice('');
    if (draft && selected) { readTarget.current = 'edit'; return; }
    setSelected(null);
    requestAnimationFrame(() => (opener.current?.isConnected ? opener.current : addButton.current ?? nameSearchButton.current)?.focus());
  };
  const update = <K extends keyof Draft>(key: K, value: Draft[K]) => { if (draft) setDraft({ ...draft, [key]: value }); };
  const save = async (event: FormEvent) => {
    event.preventDefault(); if (!canManage || !draft || !dirty || saving || checking || !draft.title.trim() || !draft.content.trim()) return;
    const expectedScope = facilityId; setSaving(true); setError(''); setNotice(''); setConflict(false);
    const data = { ...draft, title: draft.title.trim(), content: draft.content.trim(), source_url: draft.source_url?.trim() || null, effective_from: draft.effective_from || null, effective_to: draft.effective_to || null, source_updated_at: draft.source_updated_at || null };
    try {
      const item = await api<KnowledgeSource>(selected ? '/knowledge/' + encodeURIComponent(selected.source_id) : '/knowledge', selected ? 'PUT' : 'POST', selected ? { ...data, expected_revision: selected.revision } : { ...data, facility_id: facilityId });
      if (scope.current !== expectedScope) return;
      setSources(items => items.some(previous => previous.source_id === item.source_id)
        ? items.map(previous => previous.source_id === item.source_id ? item : previous)
        : [item, ...items]);
      setSelected(item); setDraft(null); setLatest(null);
      readTarget.current = 'edit';
      setNotice(`資料の第${item.version}版を保存しました。`);
    } catch (reason) {
      if (scope.current === expectedScope) {
        setConflict(reason instanceof ApiResponseError && reason.status === 409);
        setError(reason instanceof Error ? reason.message : '保存できませんでした。編集は残しています。');
      }
    }
    finally { if (scope.current === expectedScope) setSaving(false); }
  };
  const checkLatest = async () => {
    if (!selected || checking) return;
    const expectedScope = facilityId, sourceId = selected.source_id; setChecking(true);
    try { const items = await api<KnowledgeSource[]>('/knowledge?facility_id=' + encodeURIComponent(facilityId)); if (scope.current === expectedScope) { setSources(items); const item = items.find(source => source.source_id === sourceId); if (item) setLatest(item); else setError('対象の資料は見つかりません。編集内容は残しています。'); } }
    catch { if (scope.current === expectedScope) setError('最新の版を取得できませんでした。編集内容は残しています。'); }
    finally { if (scope.current === expectedScope) setChecking(false); }
  };
  const rebase = () => {
    if (!latest || !draft || !selected) return;
    const before = draftOf(selected), current = draftOf(latest);
    const changed = Object.fromEntries(Object.entries(draft).filter(([key, value]) => value !== before[key as keyof Draft]));
    setSelected(latest); setDraft({ ...current, ...changed }); setBaseline(JSON.stringify(current)); setLatest(null); setError(''); setConflict(false); setNotice('最新版に編集を引き継ぎました。確認してから保存してください。');
  };
  const importDemo = async () => {
    if (saving || !confirmNavigation()) return;
    const expectedScope = facilityId; setSaving(true); setError('');
    try { await api('/knowledge/demo?facility_id=' + encodeURIComponent(facilityId), 'POST'); const items = await api<KnowledgeSource[]>('/knowledge?facility_id=' + encodeURIComponent(facilityId)); if (scope.current === expectedScope) { setSources(items); setDraft(null); setNotice('架空施設の案内資料を登録しました。実在する施設の公式情報ではありません。'); } }
    catch (reason) { if (scope.current === expectedScope) setError(reason instanceof Error ? reason.message : '架空資料を登録できませんでした。'); }
    finally { if (scope.current === expectedScope) setSaving(false); }
  };
  const groups = [
    { id:'all', label:'すべて', accepts:(_source:KnowledgeSource) => true },
    { id:'current', label:'現在の案内', accepts:(source:KnowledgeSource) => source.status === 'active' && source.freshness === 'applicable' },
    { id:'unknown', label:'日付を確認', accepts:(source:KnowledgeSource) => source.status === 'active' && !['applicable','expired','future'].includes(source.freshness || '') },
    { id:'inactive', label:'期限切れ・適用前', accepts:(source:KnowledgeSource) => ['expired','future'].includes(source.freshness || '') },
    { id:'draft', label:'下書き・終了', accepts:(source:KnowledgeSource) => source.status !== 'active' },
    ...(returnTo ? [{ id: 'expired', label: '期限切れのみ', accepts: (source: KnowledgeSource) => source.status === 'active' && source.freshness === 'expired' }] : []),
  ];
  const visibleSources = sources.filter((groups.find(group => group.id === filter) || groups[0]).accepts).filter(source => searchKey(source.title).includes(searchKey(nameQuery)));
  const openBulk = () => {
    if (!confirmNavigation()) return;
    setToolsOpen(false);
    setDraft(null); setSelected(null); setSearchOpen(false); setBulkOpen(true); setError(''); setNotice(''); setConflict(false);
  };
  const openSearch = () => {
    if (searchOpen) {
      setSearchOpen(false);
      contentSearch.current?.focus();
      return;
    }
    if (!confirmNavigation()) return;
    setToolsOpen(false);
    setDraft(null); setSelected(null); setBulkOpen(false); setSearchOpen(true); setError(''); setNotice(''); setConflict(false);
  };
  const showSavedSources = (saved: KnowledgeSource[]) => {
    const updated = new Set(saved.map(source => source.source_id));
    setSources(items => [...saved, ...items.filter(source => !updated.has(source.source_id))]);
  };
  if (!facilityId) return <section className="knowledge-empty"><BookOpen size={22} aria-hidden="true"/><h2>案内資料を見る調査を選んでください</h2></section>;

  const hasDetail = !!(selected || draft || bulkOpen || searchOpen);
  const dates = draft && <div className="knowledge-dates">
    <label>適用開始日<input aria-label="適用開始日" type="date" value={draft.effective_from || ''} onChange={event => update('effective_from', event.target.value)}/></label>
    <label>適用終了日<input aria-label="適用終了日" type="date" min={draft.effective_from || undefined} value={draft.effective_to || ''} onChange={event => update('effective_to', event.target.value)}/></label>
  </div>;

  return <section className="knowledge-page">
    {returnTo && <a className="text-button ops-return-link" href={returnTo}><ArrowLeft size={16} aria-hidden="true" />運用状況へ戻る</a>}
    <header className="knowledge-workspace-header">
      <div className="knowledge-inventory-filters">
        <select aria-label="施設資料の状態" value={filter} onChange={event => setFilter(event.target.value)}>
          {groups.map(group => <option key={group.id} value={group.id}>{group.label}</option>)}
        </select>
        <StaffToolButton ref={nameSearchButton} label="資料名で検索" icon={Search}
          aria-expanded={nameSearchOpen} aria-controls={nameSearchOpen ? nameSearchId : undefined}
          onClick={() => setNameSearchOpen(open => !open)}/>
      </div>
      <div className="knowledge-heading-actions">
        <StaffToolButton ref={contentSearch} label="本文を検索" icon={FileSearch}
          aria-expanded={searchOpen} disabled={saving || checking} onClick={openSearch}/>
        {canManage && <>
          <StaffToolButton ref={addButton} label="資料を追加" icon={Plus}
            onClick={event => openDocument(undefined, event.currentTarget)} disabled={saving || checking}/>
          {demoMode ? <div className="knowledge-tools" ref={toolsMenu} onBlur={event => {
            if (event.relatedTarget instanceof Node && !event.currentTarget.contains(event.relatedTarget)) setToolsOpen(false);
          }} onKeyDown={event => {
            if (event.key !== 'Escape' || !toolsOpen) return;
            event.preventDefault(); setToolsOpen(false); toolsButton.current?.focus();
          }}>
            <StaffToolButton ref={toolsButton} label="登録ツール" icon={Ellipsis} tooltipSide="left"
              aria-expanded={toolsOpen} aria-controls={toolsOpen ? menuId : undefined}
              onClick={() => setToolsOpen(open => !open)} disabled={saving || checking}/>
            {toolsOpen && <div className="knowledge-tool-menu" id={menuId} role="group" aria-label="登録ツール">
              <button type="button" className="text-button" onClick={openBulk} disabled={saving || checking || bulkOpen}>まとめて登録・更新</button>
              <button type="button" className="text-button" onClick={() => {
                setToolsOpen(false); toolsButton.current?.focus();
                void importDemo();
              }} disabled={saving || checking}>架空施設の資料を登録</button>
            </div>}
          </div> : <StaffToolButton ref={toolsButton} label="まとめて登録・更新" icon={Files} tooltipSide="left"
            onClick={openBulk} disabled={saving || checking || bulkOpen}/>}
        </>}
      </div>
      {nameSearchOpen ? <div className="knowledge-name-query" id={nameSearchId}>
        <input ref={nameInput} aria-label="資料名で検索" type="search" value={nameQuery}
          placeholder="資料名で検索" onChange={event => setNameQuery(event.target.value)}
          onKeyDown={event => {
            if (event.key !== 'Escape' || event.nativeEvent.isComposing) return;
            event.preventDefault(); setNameSearchOpen(false); nameSearchButton.current?.focus();
          }}/>
        <StaffToolButton label="検索を閉じる" icon={X}
          onClick={() => { setNameSearchOpen(false); nameSearchButton.current?.focus(); }}/>
      </div> : nameQuery && <div className="knowledge-active-query">
        <button type="button" className="text-button" onClick={() => setNameSearchOpen(true)}>{nameQuery}</button>
        <StaffToolButton label="検索を解除" icon={X} onClick={() => { setNameQuery(''); nameSearchButton.current?.focus(); }}/>
      </div>}
    </header>
    {error && !draft && <p className="results-error" role="alert">{error}</p>}
    {notice && !draft && !selected && <p className="knowledge-notice" role="status">{notice}</p>}

    <div className={hasDetail ? 'knowledge-layout has-detail' : 'knowledge-layout'}>
      <section className="knowledge-sources" aria-label="登録した案内資料">
        {loading && <p className="knowledge-list-message" role="status"><LoaderCircle size={17} className="spin" aria-hidden="true"/>資料を読み込んでいます…</p>}
        {loadError && <div className="knowledge-list-message">
          <p role="alert">{loadError}</p>
          <button type="button" className="text-button" onClick={() => setLoadRevision(value => value + 1)}>再読み込み</button>
        </div>}
        {!loading && !loadError && !visibleSources.length && <p className="knowledge-list-message">{sources.length ? '条件に合う資料がありません。' : '資料がありません。'}</p>}
        <ul className="knowledge-source-list">
          {visibleSources.map(source => {
            const current = selected?.source_id === source.source_id;
            return <li key={source.source_id}>
              <button type="button" className={current ? 'knowledge-source selected' : 'knowledge-source'}
                aria-current={current ? 'true' : undefined} aria-controls={current ? detailId : undefined}
                onClick={event => openDocument(source, event.currentTarget)} disabled={saving || checking}>
                <strong>{source.title}</strong>
                <span className="knowledge-row-status">{freshnessLabel(source)}{source.fictional && <small>架空資料</small>}</span>
                <ChevronRight size={17} aria-hidden="true"/>
              </button>
            </li>;
          })}
        </ul>
      </section>

      {bulkOpen ? <KnowledgeBulkImport facilityId={facilityId} sources={sources} onSaved={showSavedSources} onReloaded={setSources}
        onClose={() => { setBulkOpen(false); requestAnimationFrame(() => toolsButton.current?.focus()); }}/>
      : draft ? <form id={detailId} ref={form} className="knowledge-editor" onSubmit={save} aria-label="案内資料を編集" onKeyDown={event => {
          if (event.key !== 'Escape' || event.defaultPrevented || saving || checking) return;
          event.preventDefault();
          closeEditor();
        }}>
          <header className="knowledge-editor-heading">
            <div>
              <h2>{selected ? '資料を編集' : '新しい案内資料'}</h2>
              {selected && <p>{selected.title}</p>}
            </div>
            <div className="knowledge-mobile-back"><StaffToolButton label={selected ? '本文へ' : '一覧へ'} icon={ArrowLeft}
              tooltipSide="left" onClick={closeEditor} disabled={saving || checking}/></div>
          </header>
          {error && <p className="results-error" role="alert">{error}</p>}
          {notice && <p className="knowledge-notice" role="status">{notice}</p>}
          {conflict && selected && <button type="button" className="button secondary" disabled={checking || saving} onClick={() => void checkLatest()}>
            {checking && <LoaderCircle size={16} className="spin" aria-hidden="true"/>}最新の版と見比べる
          </button>}
          {latest && <section className="knowledge-recovery" aria-label="最新の資料と編集中の内容">
            <h3>保存されている第{latest.version}版</h3><p>{latest.title}</p><blockquote>{latest.content}</blockquote>
            <p>変更した項目を最新版に引き継げます。内容を見比べてから保存してください。</p>
            <button type="button" className="button secondary" onClick={rebase}>最新の版へ編集を引き継ぐ</button>
          </section>}
          <fieldset disabled={saving || checking}>
            <label>資料名<input aria-label="資料名" required maxLength={160} value={draft.title} onChange={event => update('title', event.target.value)} placeholder="例：休憩場所の案内"/></label>
            <label>案内する内容<textarea aria-label="案内する内容" rows={6} required maxLength={20000} value={draft.content} onChange={event => update('content', event.target.value)} placeholder="来訪者に伝える案内文を入力、または貼り付け"/></label>
            <section className="knowledge-publication" aria-label="案内への使用">
              <label>使用状態<select aria-label="資料の使用状態" value={draft.status} onChange={event => update('status', event.target.value as Draft['status'])}>
                <option value="draft">下書き（案内に使わない）</option><option value="active">案内に使用する</option><option value="retired">使用終了</option>
              </select></label>
              {draft.status === 'active' ? dates : <details className="knowledge-disclosure">
                <summary>適用期間</summary>{dates}
              </details>}
              {draft.status === 'active' && !draft.effective_from && <p className="knowledge-caution">開始日が不明な資料は、その旨を添えて案内します。</p>}
            </section>
            <details className="knowledge-disclosure">
              <summary>出典と資料の種類</summary>
              <label>資料の種類<select aria-label="資料の種類" value={draft.source_type} onChange={event => {
                const source_type = event.target.value as Draft['source_type'];
                setDraft({ ...draft, source_type, fictional: source_type === 'fictional' || draft.fictional });
              }}><option value="manual">職員が登録した案内</option><option value="official_document">施設の公式資料</option><option value="fictional">開発・デモ用の架空資料</option></select></label>
              <label>出典URL（任意）<input type="url" aria-label="出典URL" value={draft.source_url || ''} onChange={event => update('source_url', event.target.value)} placeholder="https://…"/></label>
              <label>資料の内容の更新日（任意）<input type="date" aria-label="資料の内容の更新日" value={draft.source_updated_at?.slice(0, 10) || ''} onChange={event => update('source_updated_at', event.target.value)}/></label>
              <label className="knowledge-check"><input type="checkbox" checked={draft.fictional} disabled={draft.source_type === 'fictional'} onChange={event => update('fictional', event.target.checked)}/>架空の資料として区別する</label>
            </details>
            <div className="results-actions knowledge-save-bar">
              <button type="submit" className="button" disabled={!dirty || !draft.title.trim() || !draft.content.trim()}>
                {saving ? <LoaderCircle size={17} className="spin" aria-hidden="true"/> : <Check size={17} aria-hidden="true"/>}
                {selected ? '新しい版として保存' : '資料を保存'}
              </button>
              <button type="button" className="text-button" onClick={closeEditor}>キャンセル</button>
              {dirty && <span>未保存の変更あり</span>}
            </div>
          </fieldset>
        </form>
      : selected ? <section id={detailId} className="knowledge-editor knowledge-reader" aria-label="案内資料の詳細" onKeyDown={event => {
          if (event.key !== 'Escape' || event.defaultPrevented) return;
          event.preventDefault();
          closeEditor();
        }}>
          <header className="knowledge-editor-heading">
            <div>
              <h2 ref={detailHeading} tabIndex={-1}>{selected.title}</h2>
              <p>{freshnessLabel(selected)}{selected.fictional && ' · 架空資料'}</p>
              {returnTo && <p>現在の版 第{selected.version}版 · 適用期間 {selected.effective_from || '開始日不明'}〜{selected.effective_to || '終了日未設定'}</p>}
            </div>
            <div className="knowledge-detail-actions">
              {canManage && <StaffToolButton ref={editButton} label="編集" icon={PencilLine} onClick={editSelected}/>}
              <StaffToolButton label="一覧へ" icon={ArrowLeft} tooltipSide="left" onClick={closeEditor}/>
            </div>
          </header>
          {notice && <p className="knowledge-notice" role="status"><Check size={16} aria-hidden="true"/>{notice}</p>}
          <p className="knowledge-read-content">{selected.content}</p>
          <details className="knowledge-disclosure">
            <summary>出典・版履歴</summary>
            <dl className="knowledge-read-meta">
              <dt>適用期間</dt><dd>{selected.effective_from || '開始日不明'}〜{selected.effective_to || '終了日未設定'}</dd>
              <dt>出典</dt>
              <dd className="knowledge-read-source">
                <span>{sourceTypeLabel[selected.source_type] || '種類未記録'}</span>
                {selected.source_url && /^https?:\/\//i.test(selected.source_url) && <a href={selected.source_url} target="_blank" rel="noreferrer">登録された出典を開く</a>}
              </dd>
              <dt>現在の版</dt><dd>第{selected.version}版{selected.retrieved_at && ' · ' + dateLabel(selected.retrieved_at)}</dd>
            </dl>
            {!!selected.versions?.length && <ul className="knowledge-history">{selected.versions.map(version => <li key={version.id}>
              <strong>第{version.version}版</strong><span>{version.title} · {statusLabel[version.status as keyof typeof statusLabel] || version.status}<br/>
                {version.effective_from || '適用開始日不明'}〜{version.effective_to || '終了日未設定'}</span>
            </li>)}</ul>}
          </details>
        </section>
      : searchOpen ? <KnowledgeSearch key={facilityId} facilityId={facilityId}
          onClose={() => { setSearchOpen(false); requestAnimationFrame(() => contentSearch.current?.focus()); }}/> : null}
    </div>
  </section>;
}
