import { useEffect, useRef, useState } from 'react';
import { api, originLabel } from '../api';
import { SavedInsightReading, insightStateText } from './GroundedInsight';
import type { VoiceResults } from './ResultsPage';

const anchor = '#saved-summary';

export default function TrendSavedSummary({ surveyId, schemaId, origins, sourceUrl }: {
  surveyId: string;
  schemaId: string;
  origins: string[];
  sourceUrl: (id: string, hash: string) => string;
}) {
  const [open, setOpen] = useState(() => window.location.hash.split('/')[0] === anchor);
  const [origin, setOrigin] = useState(() => origins.find(item => encodeURIComponent(item) === window.location.hash.split('/')[1]) ?? origins[0]);
  const summaryHash = origins.length > 1 ? anchor + '/' + encodeURIComponent(origin) : anchor;
  const panel = useRef<HTMLDetailsElement>(null);
  const sourceFocus = useRef<string | undefined>(window.location.hash.split('/')[2]);
  const [data, setData] = useState<VoiceResults | null>(null);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    if (!open) return;
    const query = new URLSearchParams({ survey_id: surveyId, origin });
    if (schemaId) query.set('schema_id', schemaId);
    const controller = new AbortController();
    let pending = false;
    const refresh = async () => {
      if (pending || document.hidden) return;
      pending = true;
      try {
        const next = await api<VoiceResults>('/results?' + query, 'GET', undefined, controller.signal);
        if (!controller.signal.aborted) { setData(next); setError(''); }
      } catch (failure) {
        if (!controller.signal.aborted) {
          setData(null);
          setError(failure instanceof Error ? failure.message : '要約を読み込めませんでした。');
        }
      } finally { pending = false; }
    };
    void refresh();
    const timer = window.setInterval(refresh, 15000);
    document.addEventListener('visibilitychange', refresh);
    return () => {
      controller.abort();
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', refresh);
    };
  }, [open, surveyId, schemaId, origin, retry]);

  useEffect(() => {
    if (!data || !sourceFocus.current) return;
    const link = [...(panel.current?.querySelectorAll<HTMLAnchorElement>('a[id]') ?? [])]
      .find(item => encodeURIComponent(item.id) === sourceFocus.current);
    if (link) {
      const evidence = link.closest('details');
      if (evidence) evidence.open = true;
      link.focus();
    }
    sourceFocus.current = undefined;
    const url = new URL(window.location.href);
    url.hash = summaryHash;
    window.history.replaceState(window.history.state, '', url);
  }, [data, summaryHash]);

  const insight = data?.insight;
  return <details ref={panel} className="trend-saved-summary" id="saved-summary" open={open} onToggle={event => {
    const expanded = event.currentTarget.open;
    if (expanded === open) return;
    setOpen(expanded);
    setData(null); setError('');
    const url = new URL(window.location.href);
    url.hash = expanded ? summaryHash : '';
    window.history.replaceState(window.history.state, '', url);
  }}>
    <summary>意見の要約</summary>
    {open && origins.length > 1 && <label className="trend-summary-origin">対象データ
      <select value={origin} onChange={event => {
        const value = event.currentTarget.value;
        setOrigin(value); setData(null); setError('');
        const url = new URL(window.location.href);
        url.hash = anchor + '/' + encodeURIComponent(value);
        window.history.replaceState(window.history.state, '', url);
      }}>{origins.map(item => <option key={item} value={item}>{originLabel(item)}</option>)}</select>
    </label>}
    {open && (error ? <p role="alert">{error} <button className="text-button" type="button" onClick={() => setRetry(value => value + 1)}>再読み込み</button></p>
      : !data ? <p role="status">読み込み中…</p>
      : data.state === 'updating' ? <p role="status">新しい意見を整理しています。</p>
      : insight?.state === 'current' ? <>
        <SavedInsightReading insight={insight} reviewUrl={(id, _topic, focusId) =>
          sourceUrl(id, focusId ? anchor + '/' + encodeURIComponent(origin) + '/' + encodeURIComponent(focusId) : summaryHash)}/>
        {insight.configuration_current === false && <p>以前の設定で保存した要約です。</p>}
      </> : <p role="status">{!insight || insight.state === 'not_requested' ? 'この調査にはまだ要約がありません。' : insightStateText[insight.state]}</p>)}
  </details>;
}
