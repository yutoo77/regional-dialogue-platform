export interface KnowledgeReference {
  id?: string; document_id?: string; source_id: string; title: string; version: number;
  content?: string; excerpt?: string; source_url?: string | null; fictional?: boolean;
  effective_from?: string | null; effective_to?: string | null; freshness?: string; notice?: string; notices?: string[];
}

/** Official background is intentionally separate from visitors' evidence. */
export default function KnowledgeReferences({ sources, visitor = false }: { sources: KnowledgeReference[]; visitor?: boolean }) {
  if (!sources.length) return null;
  return <details className="related-knowledge">
    <summary>{visitor ? '案内の出典' : `関連する施設の案内を確かめる（${sources.length}件）`}</summary>
    {!visitor && <p>施設側の資料です。来訪者が当時この設備を利用できたことや、見つけられたことの証拠ではありません。</p>}
    <div className="related-knowledge-list">{sources.map((source, index) => <article key={(source.document_id || source.id || source.source_id) + ':' + index}>
      <h4>{source.title}</h4>
      <p>{source.excerpt || source.content}</p>
      <div className="related-knowledge-meta">第{source.version}版 · {source.effective_from || '適用開始日不明'}〜{source.effective_to || '終了日未設定'}{source.fictional && ' · 架空資料'}</div>
      {(source.freshness === 'unknown' || source.notice) && <p className="knowledge-reference-caution">{source.notice || (visitor
        ? '資料がいつのものか確認できません。'
        : '適用時期が不明です。現在や体験当時の状況として断定できません。')}</p>}
      {source.notices?.map((notice, n) => <p className="knowledge-reference-caution" key={n}>{notice}</p>)}
      {source.source_url && /^https?:\/\//.test(source.source_url) && <a href={source.source_url} target="_blank" rel="noreferrer">資料の出典を開く</a>}
    </article>)}</div>
  </details>;
}
