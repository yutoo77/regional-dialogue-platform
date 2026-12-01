import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode, type RefObject } from 'react';
import { ChevronRight, Copy, LoaderCircle, MessagesSquare, X } from 'lucide-react';
import { api, type Conversation } from '../api';
import { useUnsavedChanges } from '../navigation';
import StaffAssignee from './StaffAssignee';
import { StaffToolButton } from './StaffToolButton';
import type { OpinionVoice } from './opinionTopics';

export function Dialog({ title, children, onClose, canClose }: {
  title: string; children: ReactNode; onClose: () => void; canClose?: () => boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const headingId = useId();
  useEffect(() => {
    const dialog = ref.current;
    const opener = document.activeElement;
    dialog?.showModal();
    heading.current?.focus();
    return () => {
      if (dialog?.open) dialog.close();
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus({ preventScroll: true });
    };
  }, []);
  function close() {
    if (!canClose || canClose()) onClose();
  }
  return <dialog ref={ref} aria-labelledby={headingId} className="opinion-dialog"
    onCancel={event => { event.preventDefault(); close(); }}>
    <header className="opinion-dialog-header">
      <h2 id={headingId} tabIndex={-1} ref={heading}>{title}</h2>
      <StaffToolButton label="閉じる" icon={X} tooltipSide="left" onClick={close}/>
    </header>
    {children}
  </dialog>;
}

function markEvidence(text: string, quotes: string[]) {
  const ranges: { start: number; end: number }[] = [];
  for (const quote of new Set(quotes)) {
    if (!quote.trim()) continue;
    const start = text.indexOf(quote);
    if (start >= 0) ranges.push({ start, end: start + quote.length });
  }
  const merged: typeof ranges = [];
  for (const range of ranges.sort((a, b) => a.start - b.start)) {
    const previous = merged.at(-1);
    if (previous && range.start <= previous.end) previous.end = Math.max(previous.end, range.end);
    else merged.push(range);
  }
  let offset = 0;
  return [...merged.flatMap(({ start, end }) => {
    const prefix = text.slice(offset, start);
    offset = end;
    return [prefix, <mark key={start}>{text.slice(start, end)}</mark>];
  }), text.slice(offset)];
}

function originalDate(value: string) {
  return new Date(value).toLocaleDateString('ja-JP', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    timeZone: 'Asia/Tokyo',
  });
}

export function OpinionSourcePanel({ surveyId, voice, opener, onClose }: {
  surveyId: string; voice: OpinionVoice; opener: RefObject<HTMLElement | null>;
  onClose: () => void;
}) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const headingId = useId();
  const closeRef = useRef(onClose);
  const transcriptId = useId();
  closeRef.current = onClose;
  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    const scrollTop = window.scrollY;
    dialog.show();
    heading.current?.focus({ preventScroll: true });
    heading.current?.scrollIntoView({ block: 'nearest' });
    function escape(event: KeyboardEvent) {
      if (event.key !== 'Escape' || event.defaultPrevented || document.querySelector('dialog:modal')) return;
      event.preventDefault();
      closeRef.current();
    }
    window.addEventListener('keydown', escape);
    return () => {
      window.removeEventListener('keydown', escape);
      if (dialog.open) dialog.close();
      if (opener.current?.isConnected) {
        opener.current.focus({ preventScroll: true });
        if (matchMedia('(max-width: 1000px)').matches) window.scrollTo({ top: scrollTop, behavior: 'instant' });
      }
    };
  }, [opener]);
  const [entries, setEntries] = useState<Record<string, Conversation | null>>({});
  const [feedback, setFeedback] = useState('');
  const [wholeConversation, setWholeConversation] = useState(false);
  const conversationId = voice.conversation_id;
  useEffect(() => {
    setFeedback('');
    setWholeConversation(false);
    dialogRef.current?.scrollTo({ top: 0 });
  }, [voice.id]);
  useEffect(() => {
    if (!conversationId || conversationId in entries) return;
    const controller = new AbortController();
    void api<Conversation>('/conversations/' + encodeURIComponent(conversationId), 'GET', undefined, controller.signal)
      .then(result => result.id === conversationId && result.survey_id === surveyId ? result : null)
      .catch(() => null)
      .then(result => {
        if (!controller.signal.aborted) setEntries(previous => ({ ...previous, [conversationId]: result }));
      });
    return () => controller.abort();
  }, [conversationId, entries, surveyId]);

  const conversation = conversationId ? entries[conversationId] : undefined;
  const candidate = conversation?.candidates.find(item => item.id === voice.id);
  const usable = candidate && !['rejected', 'on_hold'].includes(candidate.status)
    && !['excluded', 'held'].includes(candidate.aggregation_status || '');
  const evidence = voice.evidence.filter(item => usable && candidate.evidence.some(current =>
    current.message_id === item.message_id && current.quote === item.quote,
  ));
  const messages = (conversation?.messages || []).flatMap(message => {
    if (message.role !== 'user') return [];
    const quotes = evidence.flatMap(item =>
      item.message_id === message.id && item.quote.trim() && message.text.includes(item.quote) ? [item.quote] : [],
    );
    return quotes.length ? [{ message, quotes }] : [];
  });
  const loading = !!conversationId && !(conversationId in entries);
  const failed = conversation === null;
  const copyText = messages.map(({ message }) => message.text).join('\n\n');
  function toggleTranscript() {
    setWholeConversation(!wholeConversation);
    heading.current?.focus({ preventScroll: true });
    heading.current?.scrollIntoView({ block: 'nearest' });
  }
  async function copy() {
    try {
      await navigator.clipboard.writeText(copyText);
      setFeedback('表示中の発言をコピーしました。');
    } catch {
      setFeedback('コピーできませんでした。発言を選択してコピーできます。');
    }
  }
  return <dialog ref={dialogRef} id="selected-opinion-source" aria-modal="false" aria-labelledby={headingId} className="opinion-source-panel"
    onCancel={event => { event.preventDefault(); onClose(); }}>
    <header className="opinion-dialog-header">
      <h2 id={headingId} ref={heading} tabIndex={-1}>{wholeConversation ? '会話の全文' : '来訪者の発言'}</h2>
      <div className="opinion-actions">
        {wholeConversation && <StaffToolButton label="引用に戻る" icon={MessagesSquare} aria-controls={transcriptId}
          aria-expanded={true} tooltipSide="bottom" onClick={toggleTranscript}/>}
        <StaffToolButton label="閉じる" icon={X} tooltipSide="left" onClick={onClose}/>
      </div>
    </header>
    {feedback && <p role="status" className="opinion-dialog-feedback">{feedback}</p>}
    {loading && <p role="status" className="opinion-loading"><LoaderCircle size={17} className="spin" aria-hidden="true"/>発言を読み込み中</p>}
    {failed && <p role="alert" className="opinion-error">発言を取得できませんでした。 <button type="button" className="opinion-text" onClick={() => {
      setEntries(current => Object.fromEntries(Object.entries(current).filter(([, conversation]) => !!conversation)));
    }}>再取得</button></p>}
    {!wholeConversation && messages.length > 0 && <div className="opinion-source-messages">
      {messages.map(({ message, quotes }) => <article className="opinion-source-entry" key={message.id}>
        <time dateTime={message.created_at}>{originalDate(message.created_at)}</time>
        <blockquote>{markEvidence(message.text, quotes)}</blockquote>
      </article>)}
    </div>}
    {!wholeConversation && !loading && !failed && !messages.length && <p className="opinion-dialog-feedback">この意見に対応する発言を表示できません。</p>}
    {conversation && conversation.messages.length > 0 && <div id={transcriptId} className="opinion-transcript" hidden={!wholeConversation}>
      {wholeConversation && conversation.messages.map((message, index, all) => <article className="opinion-source-entry" key={message.id}>
        {(!index || originalDate(all[index-1].created_at) !== originalDate(message.created_at)) &&
          <time dateTime={message.created_at}>{originalDate(message.created_at)}</time>}
        <span className="opinion-speaker">{message.role === 'user' ? '来訪者' : '案内役'}</span>
        <blockquote>{markEvidence(message.text, evidence.filter(item => item.message_id === message.id).map(item => item.quote))}</blockquote>
      </article>)}
    </div>}
    {!wholeConversation && conversation && conversation.messages.length > 0 && <footer className="opinion-source-footer">
      <StaffToolButton label="会話の全文" icon={MessagesSquare} aria-controls={transcriptId} aria-expanded={false} onClick={toggleTranscript}/>
      <StaffToolButton label="発言をコピー" icon={Copy} disabled={!copyText} onClick={() => void copy()}/>
    </footer>}
  </dialog>;
}

export function OpinionCaseDialog({ voice, onClose, onSaved }: {
  voice: OpinionVoice; onClose: () => void; onSaved: (id: string) => void;
}) {
  const initialTitle = (voice.summary.trim() || voice.category || '申告を確認する').slice(0, 160);
  const [title, setTitle] = useState(initialTitle);
  const [note, setNote] = useState('');
  const [assignee, setAssignee] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const submitting = useRef(false);
  const confirm = useUnsavedChanges(busy || title !== initialTitle || !!note || !!assignee, '対応の入力を破棄しますか？');
  async function save(event: FormEvent) {
    event.preventDefault();
    if (submitting.current || !title.trim()) return;
    submitting.current = true;
    setBusy(true);
    setError('');
    try {
      const saved = await api<{ id: string }>('/improvement-issues', 'POST', {
        title: title.trim(), candidate_ids: [voice.id], note, status: 'needs_review',
        ...(assignee ? { assignee_id: assignee } : {}),
      });
      onSaved(saved.id);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '対応を登録できませんでした。入力は保持しています。');
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }
  return <Dialog title="対応に追加" onClose={onClose} canClose={() => !busy && confirm()}>
    <form className="opinion-case-form" onSubmit={event => void save(event)}>
      {error && <p role="alert" className="opinion-error">{error}</p>}
      <fieldset disabled={busy}>
        <label>件名<textarea rows={2} value={title} onChange={event => setTitle(event.target.value)} required maxLength={160}/></label>
        <details className="opinion-case-options">
          <summary>担当・メモ<ChevronRight size={16} aria-hidden="true"/></summary>
          <StaffAssignee value={assignee} onChange={setAssignee}/>
          <label>メモ（任意）<textarea value={note} onChange={event => setNote(event.target.value)} rows={2} maxLength={4000}/></label>
        </details>
        <div className="opinion-form-actions">
          <button type="submit" className="button" disabled={!title.trim()}>{busy && <LoaderCircle size={17} className="spin" aria-hidden="true"/>}対応を登録</button>
        </div>
      </fieldset>
    </form>
  </Dialog>;
}
