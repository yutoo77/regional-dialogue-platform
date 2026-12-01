import { useEffect, useRef, useState, type FormEvent } from 'react';
import { ArrowLeft, LoaderCircle, Search } from 'lucide-react';
import { api } from '../api';
import type { KnowledgeReference } from './KnowledgeReferences';
import { StaffToolButton } from './StaffToolButton';

interface SearchHit extends KnowledgeReference { matched_terms?: string[] }
interface SearchResult {
  results: SearchHit[];
  availability?: 'current' | 'unknown_only' | 'expired_only' | 'future_only' | 'unavailable' | 'conflict';
  notices?: string[];
  excluded_counts?: Record<string, number>;
  keywords?: string[];
}
const availabilityText: Record<string, string> = {
  unknown_only: '適用開始日が分からない資料だけが見つかりました。現在の案内とは断定できません。',
  expired_only: '関係する資料は期限切れです。',
  future_only: '関係する資料はまだ適用されていません。',
  unavailable: '案内に使える情報は見つかりませんでした。',
  conflict: '資料によって記載が異なる可能性があります。出典と適用期間を確認してください。',
};
const excludedStatus: Record<string, string> = { expired: '期限切れ', future: '適用前', draft: '下書き', retired: '使用終了' };

export default function KnowledgeSearch({ facilityId, onClose }: { facilityId: string; onClose: () => void }) {
  const [query, setQuery] = useState('');
  const [searched, setSearched] = useState('');
  const [result, setResult] = useState<SearchResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const request = useRef(0);
  const question = useRef<HTMLInputElement>(null);
  useEffect(() => {
    question.current?.focus();
    return () => { request.current += 1; };
  }, []);

  const search = async (event: FormEvent) => {
    event.preventDefault();
    const text = query.trim();
    if (!text || busy) return;
    const epoch = ++request.current;
    setBusy(true);
    setError('');
    try {
      const response = await api<SearchResult | SearchHit[]>('/knowledge/search?' + new URLSearchParams({ facility_id: facilityId, query: text }));
      if (request.current !== epoch) return;
      setResult(Array.isArray(response) ? { results: response } : response);
      setSearched(text);
    } catch (reason) {
      if (request.current === epoch) setError(reason instanceof Error ? reason.message : '検索できませんでした。');
    } finally {
      if (request.current === epoch) setBusy(false);
    }
  };
  const availability = result?.availability && availabilityText[result.availability];
  const excluded = Object.entries(result?.excluded_counts || {}).filter(([, count]) => count > 0);
  const showSearchNotes = !!(result?.notices?.length || result?.keywords?.length || excluded.length);

  return <section className="knowledge-search" aria-label="案内資料の検索" onKeyDown={event => {
    if (event.key !== 'Escape' || event.defaultPrevented) return;
    event.preventDefault();
    onClose();
  }}>
    <header className="knowledge-editor-heading">
      <h2>案内を探す</h2>
      <StaffToolButton label="一覧へ" icon={ArrowLeft} tooltipSide="left" onClick={onClose}/>
    </header>
    <form onSubmit={search}>
      <label>案内の質問<input ref={question} aria-label="案内の質問" value={query} onChange={event => setQuery(event.target.value)} placeholder="例：休める場所はどこですか？"/></label>
      <StaffToolButton type="submit" label={busy ? '検索中' : '資料を検索'} icon={busy ? LoaderCircle : Search}
        disabled={busy || !query.trim()} aria-busy={busy}/>
    </form>
    {error && <p role="alert" className="results-error">{error}</p>}
    {result && <div aria-live="polite" aria-busy={busy}>
      <h3>「{searched}」の検索結果</h3>
      {availability && <p className="knowledge-caution">{availability}</p>}
      {!result.results.length && !availability && <p>案内に使える情報は見つかりませんでした。</p>}
      {result.results.map((hit, index) => <article className="knowledge-match" key={(hit.document_id || hit.source_id) + index}>
        <header><h3>{hit.title}</h3><span>第{hit.version}版{hit.fictional && ' · 架空資料'}</span></header>
        <p>{hit.excerpt || hit.content}</p>
        {(hit.freshness === 'unknown' || hit.notice) && <p className="knowledge-caution">
          {hit.notice || '適用開始日が不明です。現在有効な案内としては断定できません。'}
        </p>}
        <details className="knowledge-disclosure">
          <summary>適用期間と一致した箇所</summary>
          <p className="knowledge-match-period">{hit.effective_from || '開始日不明'}〜{hit.effective_to || '終了日未設定'}</p>
          {!!hit.matched_terms?.length && <p>質問と関係する表現　{hit.matched_terms.join('・')}</p>}
        </details>
      </article>)}
      {showSearchNotes && <details className="knowledge-disclosure">
        <summary>検索の補足</summary>
        {result.notices?.map((notice, index) => <p key={index}>{notice}</p>)}
        {!!result.keywords?.length && <p>検索した表現　{result.keywords.join('・')}</p>}
        {!!excluded.length && <p>対象外　{excluded.map(([key, count]) => (excludedStatus[key] || key) + ' ' + count + '件').join('、')}</p>}
      </details>}
    </div>}
  </section>;
}
