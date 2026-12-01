import { useEffect, useRef, useState } from 'react';
import { ArrowLeft, ArrowRight, Droplet, FlaskConical, LoaderCircle, Send, X } from 'lucide-react';
import { api, ApiResponseError, type Conversation, type Fixture, type Survey } from '../api';
import { VoiceControls, type VoiceState } from '../voice/VoiceControls';
import { AvatarPanel } from '../avatar/AvatarPanel';
import type { PlaybackFrame } from '../avatar/playback';
import { inspectLocalVRM, MAX_VRM_BYTES, type LocalVRM } from '../avatar/vrmFile';
import { speechStatus } from '../voice/localSpeech';
import { useDeviceSettings } from '../device/DeviceContext';
import { useUnsavedChanges } from '../navigation';
import { VisitorIconControl } from './VisitorIconControl';
import './visitor.css';
import KnowledgeReferences from '../admin/KnowledgeReferences';
import '../admin/knowledge.css';

const defaultGuideName = 'しずくちゃん';
const defaultGreeting = 'こんにちは。今日はどんな体験がありましたか？';
const farewell = 'お話を聞かせてくださって、ありがとうございます。';
const keyboardLayoutMaxWidth = 700;

type VisitorSurvey = Pick<Survey, 'id' | 'title' | 'active_schema_id' | 'character'>;
type AvatarResource = { path: string; model: LocalVRM | null };

async function visitorSurveys(secured: boolean, invitedId: string, signal?: AbortSignal): Promise<VisitorSurvey[]> {
  if (secured && invitedId) {
    try {
      const survey = await api<VisitorSurvey>('/visitor/surveys/' + encodeURIComponent(invitedId), 'GET', undefined, signal);
      return [survey];
    } catch (reason) {
      if (reason instanceof ApiResponseError && reason.status === 404) return [];
      throw reason;
    }
  }
  const surveys = await api<VisitorSurvey[]>(secured ? '/visitor/surveys' : '/surveys', 'GET', undefined, signal);
  return surveys.filter(survey => !!survey.active_schema_id);
}

function configuredAvatarPath(path: string | undefined, surveyId: string, conversationId?: string): string | undefined {
  const parts = path?.match(/^\/api\/visitor\/surveys\/([a-z0-9_-]+)\/guide-assets\/([a-z0-9][a-z0-9_-]{0,63})(?:\?conversation_id=([a-z0-9_-]+))?$/);
  if (parts?.[1] === surveyId && parts[3] === conversationId) return path;
}

export default function VisitorPage() {
  const localPreview = new URLSearchParams(window.location.search).get('preview') === 'local';
  const initialSurvey = window.location.pathname.split('/')[2] || new URLSearchParams(window.location.search).get('survey_id') || '';
  const [surveys, setSurveys] = useState<VisitorSurvey[]>([]);
  const [surveyId, setSurveyId] = useState(initialSurvey);
  const [conversation, setConversation] = useState<Conversation | null>(null);
  const [text, setText] = useState('');
  const [draftSource, setDraftSource] = useState<'voice' | 'text'>('text');
  const [pacedTurn, setPacedTurn] = useState<{ conversationId: string; clientMessageId: string } | null>(null);
  const [greetingTurn, setGreetingTurn] = useState(false);
  const [avatarResource, setAvatarResource] = useState<AvatarResource>();
  const [previewSpeechReady, setPreviewSpeechReady] = useState(false);
  const [typingOpen, setTypingOpen] = useState(false);
  const [composing, setComposing] = useState(false);
  const [voiceState, setVoiceState] = useState<VoiceState>('idle');
  const [audioBusy, setAudioBusy] = useState(false);
  const [mode, setMode] = useState('');
  const [serverAudioOnly, setServerAudioOnly] = useState(false);
  const [consentRequired, setConsentRequired] = useState(false);
  const [consentAccepted, setConsentAccepted] = useState(false);
  const [generationEnabled, setGenerationEnabled] = useState(true);
  const [secured, setSecured] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<'start'|'reply'|'finish'|'leave'|''>('');
  const [error, setError] = useState('');
  const [fixtures, setFixtures] = useState<Fixture[]>([]);
  const [fixtureId, setFixtureId] = useState('');
  const [keyboardOpen, setKeyboardOpen] = useState(false);
  const shell = useRef<HTMLDivElement>(null), input = useRef<HTMLTextAreaElement>(null);
  const caption = useRef<HTMLElement>(null);
  const captionLine = useRef<HTMLParagraphElement>(null);
  const startButton = useRef<HTMLButtonElement>(null), nextVisitorButton = useRef<HTMLButtonElement>(null);
  const focusText = useRef(false);
  const examplesPanel = useRef<HTMLDetailsElement>(null);
  const pending = useRef(false);
  const audioPending = useRef(false);
  const pollRequest = useRef<AbortController | null>(null);
  const submission = useRef<{text:string;id:string}|null>(null);
  const draftMeasuredPace = useRef(false);
  const playbackRef = useRef<PlaybackFrame>({ mode: 'none', time: 0 });
  const device = useDeviceSettings();
  const { settings } = device;
  const microphoneOnServer = serverAudioOnly || settings.inputMethod === 'local';
  const selectedSurvey = surveys.find(s => s.id === surveyId);
  const character = conversation ? conversation.character : selectedSurvey?.character;
  const presentation = character?.presentation;
  const legacyPreview = localPreview && mode === 'demo' && (!presentation || presentation.vrm_mode === 'device');
  const assetPath = presentation?.vrm_mode === 'asset'
    ? configuredAvatarPath(presentation.asset_url, surveyId, conversation?.id)
    : legacyPreview ? '/api/visitor-preview/avatar' : undefined;
  // A catalog ID represents immutable bytes. Starting a conversation adds
  // an access-check query, so keep the same already-loaded model in that case.
  const sameAsset = !!assetPath && !!avatarResource?.model && avatarResource.path.split('?')[0] === assetPath.split('?')[0];
  const loadedAsset = sameAsset || avatarResource?.path === assetPath ? avatarResource?.model : undefined;
  const assetPending = !!assetPath && loadedAsset === undefined;
  const model = presentation?.vrm_mode === 'asset' || presentation?.vrm_mode === 'guide' ? loadedAsset ?? null : device.model ?? loadedAsset;
  const missingAsset = presentation?.vrm_mode === 'asset' && (!assetPath || loadedAsset === null)
    || legacyPreview && loadedAsset === null && !device.model;
  const guideName = character?.display_name ?? defaultGuideName;
  const greeting = character?.opening_text ?? defaultGreeting;
  const active = conversation?.status === 'active', finished = conversation?.status === 'closed' || conversation?.status === 'completed';
  const hasAnswers = !!conversation?.messages.some(m => m.role === 'user');
  const latestUser = conversation?.messages.filter(message => message.role === 'user').at(-1);
  const latestAssistant = conversation?.messages.filter(m => m.role === 'assistant').at(-1);
  const measuredPace = !!pacedTurn && pacedTurn.conversationId === conversation?.id
    && latestUser?.client_message_id === pacedTurn.clientMessageId && latestUser.reply_state === 'succeeded'
    && latestAssistant?.in_reply_to === latestUser.id;
  const replyPresentation = latestAssistant?.presentation;
  const avatarPresentation = measuredPace && replyPresentation ? { ...replyPresentation, gesture: 'none' as const } : replyPresentation;
  const responsePending = !!conversation?.messages.some(message=>message.reply_state==='running');
  const working = !!busy || responsePending;
  const canSubmit = !working && !audioBusy && !composing && generationEnabled;
  const shouldPoll = active && responsePending;
  const conversationPath = secured ? '/visitor/conversations' : '/conversations';
  const storageKey = `rdp-active-visitor:${surveyId}`;
  const avatarPhase = finished ? 'completed' : working ? 'thinking'
    : active ? (greetingTurn && voiceState === 'idle' ? 'greeting' : voiceState) : 'idle';
  const activity = busy === 'reply' || responsePending ? '返答を準備中' : busy === 'finish' ? 'お話を保存中' : busy === 'leave' ? '最初の画面へ戻っています' : undefined;
  const showEditor = (typingOpen || !!text) && busy !== 'reply';
  useUnsavedChanges(!!text.trim() || composing || audioBusy, '入力中の内容や音声処理を破棄して移動しますか？送信済みの会話は保存されています。');

  useEffect(() => {
    let mounted = true;
    void api<{ai_mode:string;generation_enabled:boolean;auth_required?:boolean;server_audio_only?:boolean;visitor_consent_required?:boolean}>('/health')
      .then(async health => {
        const [all, examples] = await Promise.all([
          visitorSurveys(!!health.auth_required, initialSurvey),
          health.ai_mode === 'demo' ? api<Fixture[]>(health.auth_required ? '/visitor/fixtures' : '/demo/fixtures') : [],
        ]);
        if (!mounted) return;
        setSecured(!!health.auth_required);
        setSurveys(all); setMode(health.ai_mode); setGenerationEnabled(health.generation_enabled !== false); setFixtures(examples);
        setServerAudioOnly(health.server_audio_only === true);
        setConsentRequired(health.visitor_consent_required === true);
        if (!initialSurvey && all.length === 1) setSurveyId(all[0].id);
      }).catch(e => mounted && setError(e.message)).finally(() => mounted && setLoading(false));
    return () => { mounted = false; };
  }, []);
  useEffect(() => {
    // A shared terminal must never show a previous visitor's conversation on entry.
    // Keep the saved conversation in the database and discard legacy automatic-resume IDs.
    try {
      const keys=Array.from({length:sessionStorage.length},(_,index)=>sessionStorage.key(index));
      keys.filter((key): key is string=>!!key&&key.startsWith('rdp-active-visitor:')).forEach(key=>sessionStorage.removeItem(key));
    } catch { /* Optional browser storage. */ }
  }, []);
  useEffect(() => {
    if (!greetingTurn) return;
    const timer = window.setTimeout(() => setGreetingTurn(false), 1600);
    return () => window.clearTimeout(timer);
  }, [greetingTurn]);
  useEffect(() => {
    if (!assetPath || loadedAsset !== undefined) return;
    const controller = new AbortController();
    const timeout = window.setTimeout(() => {
      controller.abort();
      setAvatarResource({ path: assetPath, model: null });
    }, 12000);
    void (async () => {
      try {
        const response = await fetch(assetPath, { signal: controller.signal, redirect: 'error' });
        if (!response.ok || response.headers.get('content-type')?.split(';')[0] !== 'model/gltf-binary'
          || Number(response.headers.get('content-length')) > MAX_VRM_BYTES) throw new Error('guide asset unavailable');
        const model = await inspectLocalVRM(new File([await response.blob()], 'preview.vrm'));
        if (controller.signal.aborted) return;
        setAvatarResource({ path: assetPath, model });
      } catch {
        if (!controller.signal.aborted) setAvatarResource({ path: assetPath, model: null });
      } finally {
        window.clearTimeout(timeout);
      }
    })();
    return () => { controller.abort(); window.clearTimeout(timeout); };
  }, [assetPath, loadedAsset]);
  useEffect(() => {
    const preparePreview = legacyPreview && !!loadedAsset;
    if (!preparePreview && !serverAudioOnly && settings.inputMethod !== 'local' && presentation?.voice_mode !== 'voicevox') return;
    const controller = new AbortController();
    let mounted = true;
    const timeout = window.setTimeout(() => controller.abort(), 5000);
    void (async () => {
      try {
        const services = await speechStatus(controller.signal);
        if (controller.signal.aborted) return;
        device.setServices(services);
        if (preparePreview) {
          const voice = services.voicevox.voices.find(item => item.name === '四国めたん' && item.style === 'ノーマル');
          device.update({
            ...(services.local_stt.available ? { inputMethod: 'local' } : {}),
            ...(services.voicevox.available && voice ? { outputMethod: 'voicevox', speakerId: String(voice.id), readByDefault: true } : {}),
          });
        }
      } catch { /* Browser input and text remain available. */ }
      finally {
        window.clearTimeout(timeout);
        if (preparePreview && mounted) setPreviewSpeechReady(true);
      }
    })();
    return () => {
      mounted = false;
      controller.abort();
      window.clearTimeout(timeout);
    };
  }, [legacyPreview, loadedAsset, presentation?.voice_mode, serverAudioOnly, settings.inputMethod]);
  useEffect(() => {
    if (active) caption.current?.focus({ preventScroll: true });
  }, [active]);
  useEffect(() => {
    if (finished) nextVisitorButton.current?.focus({ preventScroll: true });
  }, [finished]);
  useEffect(() => {
    if (showEditor && focusText.current && input.current) {
      focusText.current = false;
      input.current.focus({ preventScroll: window.innerWidth <= keyboardLayoutMaxWidth });
    }
  }, [showEditor]);
  useEffect(() => {
    if (!conversation || !shouldPoll || busy) return;
    const id = conversation.id;
    const controller = new AbortController();
    pollRequest.current = controller;
    let timer: number;
    const refresh = async () => {
      try {
        const saved = await api<Conversation>(`${conversationPath}/${id}`, 'GET', undefined, controller.signal);
        if (!controller.signal.aborted && !pending.current) setConversation(saved);
      } catch { /* Receipt is durable; staff can inspect pending work. */ }
      if (!controller.signal.aborted) timer = window.setTimeout(() => void refresh(), 1200);
    };
    timer = window.setTimeout(() => void refresh(), 1200);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      if (pollRequest.current === controller) pollRequest.current = null;
    };
  }, [conversation?.id, shouldPoll, busy, conversationPath]);
  useEffect(() => {
    const viewport = window.visualViewport;
    let baseline = viewport?.height ?? window.innerHeight;
    let layoutWidth = window.innerWidth;
    let keyboardDetected = false;
    const adjust = () => {
      const height = viewport?.height ?? window.innerHeight;
      const enteringText = !!input.current && document.activeElement === input.current;
      if (layoutWidth !== window.innerWidth) {
        layoutWidth = window.innerWidth;
        baseline = height;
        keyboardDetected = false;
      }
      if (!enteringText) baseline = Math.max(baseline, height);
      shell.current?.style.setProperty('--visitor-viewport', `${height}px`);
      // Safari can move the visible window without resizing the layout viewport.
      shell.current?.style.setProperty('--visitor-viewport-top', `${Math.max(0, viewport?.offsetTop ?? 0)}px`);
      // Tapping Send can blur the field before the keyboard has moved away.
      keyboardDetected = layoutWidth <= keyboardLayoutMaxWidth && (enteringText || keyboardDetected)
        && (viewport?.scale ?? 1) <= 1.02 && height < baseline * .76;
      setKeyboardOpen(keyboardDetected);
    };
    adjust(); viewport?.addEventListener('resize', adjust); viewport?.addEventListener('scroll', adjust); window.addEventListener('resize', adjust);
    document.addEventListener('focusin', adjust); document.addEventListener('focusout', adjust);
    return () => { viewport?.removeEventListener('resize', adjust); viewport?.removeEventListener('scroll', adjust); window.removeEventListener('resize', adjust); document.removeEventListener('focusin', adjust); document.removeEventListener('focusout', adjust); };
  }, []);
  const persist = (c: Conversation) => {
    setConversation(c);
    if (c.status !== 'active') {
      draftMeasuredPace.current = false;
      setPacedTurn(null);
      audioPending.current = false;
      setAudioBusy(false);
      setVoiceState('idle');
      playbackRef.current = { mode: 'none', time: 0 };
    }
  };
  const run = async (stage: 'start'|'reply'|'finish'|'leave', work: () => Promise<void>) => {
    if (pending.current) return; pending.current = true; setBusy(stage); setError('');
    pollRequest.current?.abort();
    try { await work(); } catch(e) { setError(e instanceof Error ? e.message : '処理できませんでした。入力内容は残しています。'); }
    finally { pending.current = false; setBusy(''); }
  };
  const start = () => run('start', async () => {
    if (!selectedSurvey || (consentRequired && !consentAccepted)) return;
    persist(await api<Conversation>(conversationPath, 'POST', {
      survey_id: surveyId,
      ...(consentRequired ? { consent_accepted: consentAccepted } : {}),
    }));
    setGreetingTurn(true);
  });
  const openTextInput = () => {
    if (input.current) input.current.focus({ preventScroll: window.innerWidth <= keyboardLayoutMaxWidth });
    else { focusText.current = true; setDraftSource('text'); setTypingOpen(true); }
  };
  const send = () => {
    if (!conversation || !active || !text.trim() || !canSubmit || audioPending.current) return;
    return run('reply', async () => {
      setGreetingTurn(false);
      const content = text.trim();
      if (submission.current?.text !== content) submission.current = { text: content, id: crypto.randomUUID() };
      const clientMessageId = submission.current.id;
      const useMeasuredPace = draftMeasuredPace.current;
      const saved = await api<Conversation>(`${conversationPath}/${conversation.id}/messages`, 'POST', { text: content, client_message_id: clientMessageId });
      setPacedTurn(useMeasuredPace ? { conversationId: conversation.id, clientMessageId } : null);
      persist(saved);
      submission.current = null;
      draftMeasuredPace.current = false;
      setText('');
      setTypingOpen(false);
    });
  };
  const finish = () => {
    if (!conversation || !active || !hasAnswers || text.trim() || !canSubmit || audioPending.current) return;
    return run('finish', async () => persist(await api<Conversation>(`${conversationPath}/${conversation.id}/close`, 'POST')));
  };
  const retryReply = (messageId: string) => {
    if (!conversation || !active || messageId !== latestUser?.id || !canSubmit || audioPending.current) return;
    return run('reply', async () => {
      setPacedTurn(null);
      persist(await api<Conversation>(`${conversationPath}/${conversation.id}/messages/${messageId}/retry`, 'POST'));
    });
  };
  const reset = () => {
    pollRequest.current?.abort();
    audioPending.current = false;
    draftMeasuredPace.current = false;
    setPacedTurn(null);
    focusText.current = false;
    setAudioBusy(false);
    setTypingOpen(false);
    setGreetingTurn(false);
    setConsentAccepted(false);
    setDraftSource('text');
    try { sessionStorage.removeItem(storageKey); } catch { /* Optional browser storage. */ }
    submission.current=null;setConversation(null); setText(''); setComposing(false); setFixtureId(''); setError(''); setVoiceState('idle'); playbackRef.current={mode:'none',time:0};
    requestAnimationFrame(() => startButton.current?.focus({ preventScroll: true }));
  };
  const leaveSession = async () => {
    if (secured) await api('/visitor/session', 'POST');
    reset();
    try {
      const latest = await visitorSurveys(secured, initialSurvey, AbortSignal.timeout(4000));
      setSurveys(latest);
      if (!initialSurvey) setSurveyId(previous => latest.some(s => s.id === previous) ? previous : latest.length === 1 ? latest[0].id : '');
    } catch { /* The next conversation still receives its current version from the server. */ }
  };
  const backToStart = () => {
    if(pending.current)return;
    const question = text.trim() || composing ? '入力中の内容を破棄して最初に戻りますか？送信済みの会話は途中の記録として残ります。' : audioBusy ? '聞き取りを停止して最初に戻りますか？' : hasAnswers ? '送信済みの会話は途中の記録として残ります。最初に戻りますか？' : '';
    if(question && !window.confirm(question))return;
    void run('leave', async () => {
      if (conversation && !hasAnswers) await api(`${conversationPath}/${conversation.id}/abandon`, 'POST');
      await leaveSession();
    });
  };
  const useExample = () => {
    if (!canSubmit || audioPending.current) return;
    const example = fixtures.find(f=>f.id===fixtureId); if(!conversation || !active || !example)return;
    if(text.trim() && !window.confirm('入力中の内容を架空の会話例で置き換えますか？'))return;
    return run('reply', async () => {
      draftMeasuredPace.current = false;
      setPacedTurn(null);
      let c=conversation; for(const message of example.messages){c=await api<Conversation>(`${conversationPath}/${c.id}/messages`,'POST',{text:message}); persist(c);}
      setText(''); setTypingOpen(false);
      if (examplesPanel.current) examplesPanel.current.open = false;
    });
  };
  const failedReply = active && latestUser?.reply_state === 'failed' ? latestUser : undefined;
  const previewLoading = localPreview && (loading || legacyPreview && (assetPending || !!loadedAsset && !previewSpeechReady));
  const canStart = !loading && !busy && generationEnabled && !!selectedSurvey && !previewLoading && (!consentRequired || consentAccepted);
  const currentLine = finished ? farewell : !conversation ? greeting : failedReply
    ? failedReply.reply_error ?? 'お話は保存されました。返答を準備できませんでした。'
    : latestAssistant?.text ?? greeting;
  useEffect(() => {
    const line = captionLine.current;
    if (!line) return;
    line.scrollTop = 0;
    const updateTabStop = () => { line.tabIndex = line.scrollHeight > line.clientHeight ? 0 : -1; };
    updateTabStop();
    const observer = new ResizeObserver(updateTabStop);
    observer.observe(line);
    return () => observer.disconnect();
  }, [currentLine]);

  return <div ref={shell} className={`visitor-shell ${active ? 'is-conversing' : ''} ${showEditor ? 'has-draft' : ''} ${keyboardOpen ? 'is-keyboard-open' : ''}`}>
    <header className="visitor-topbar">
      <div className="visitor-wordmark">
        <span className="visitor-brand-icon"><Droplet size={20} aria-hidden="true" /></span>
        <h1>{selectedSurvey?.title ?? '地域の案内所'}</h1>
      </div>
      <div className="visitor-top-actions">
        {mode === 'demo' && active && <VisitorIconControl label="会話例で試す" align="end" className="visitor-example-control">
          <details ref={examplesPanel} className="visitor-examples" onKeyDown={event => {
            if (event.key !== 'Escape' || !examplesPanel.current?.open) return;
            examplesPanel.current.open = false;
            examplesPanel.current.querySelector('summary')?.focus();
          }}>
            <summary className="visitor-icon-button" aria-label="開発用の架空会話で試す"><FlaskConical size={19} aria-hidden="true" /></summary>
            <div className="visitor-example-panel">
              <label>架空会話を選択<select aria-label="架空会話を選択" value={fixtureId} onChange={event => setFixtureId(event.target.value)}>
                <option value="">会話例を選択</option>{fixtures.map(fixture => <option key={fixture.id} value={fixture.id}>{fixture.title}</option>)}
              </select></label>
              <button className="button secondary" disabled={!canSubmit || !fixtureId || hasAnswers} onClick={() => void useExample()}>この会話例を入力</button>
            </div>
          </details>
        </VisitorIconControl>}
        {active && <>
          <VisitorIconControl label="最初に戻る" align="end">
            <button type="button" className="visitor-back visitor-icon-button" aria-label="最初に戻る" disabled={!!busy} onClick={backToStart}><ArrowLeft size={19} aria-hidden="true" /></button>
          </VisitorIconControl>
          <button type="button" className="visitor-end" disabled={!canSubmit || !!text.trim() || !hasAnswers} onClick={() => void finish()}>終了</button>
        </>}
      </div>
    </header>
    <main className="visitor-main visitor-scene" aria-label="来訪者の対話">
      <div className="visitor-room" data-background={presentation?.background ?? 'coastal'} aria-hidden="true" />
      <div className="visitor-stage">
        <AvatarPanel immersive closeUp={keyboardOpen} enabledOverride={settings.avatarEnabled || !device.avatarConfigured}
          modelOverride={model} phase={avatarPhase} playbackRef={playbackRef}
          suspended={previewLoading && !model} presentation={avatarPresentation}/>
        {(previewLoading || assetPending) && <span className="visitor-stage-notice" role="status">案内役を準備しています</span>}
        {missingAsset && <span className="visitor-stage-notice" role="status">標準ガイドでご案内します</span>}
      </div>
      <div className="visitor-dock">
        <section className="visitor-caption" ref={caption} tabIndex={-1} aria-label="現在の台詞">
          <span className="visitor-speaker">{guideName}</span>
          <p className="visitor-line" ref={captionLine} aria-live="polite" aria-atomic="true" data-message-id={!failedReply && active ? latestAssistant?.id : undefined}>{currentLine}</p>
          {active && !failedReply && !!latestAssistant?.knowledge_references?.length && <KnowledgeReferences sources={latestAssistant.knowledge_references} visitor/>}
          {active && !failedReply && !!latestAssistant?.knowledge_notices?.length && <details className="visitor-source-notices">
            <summary>案内の確認範囲</summary>{latestAssistant.knowledge_notices.map((notice, index) => <p key={index}>{notice}</p>)}
          </details>}
          {failedReply && (failedReply.reply_attempts ?? 1) < 2 && <button type="button" className="visitor-secondary" disabled={!canSubmit} onClick={() => void retryReply(failedReply.id)}>返答をもう一度準備</button>}
        </section>
        {error && <div className="visitor-alert" role="alert"><span>{error}</span><button type="button" onClick={() => setError('')} aria-label="エラーを閉じる"><X size={18} /></button></div>}
        {!generationEnabled && <p className="visitor-alert">現在、対話の受付を停止しています。担当者へお声がけください。</p>}
        {!conversation && <div className="visitor-welcome">
          {loading ? <p className="visitor-loading" role="status"><LoaderCircle className="spin" size={18} />受付を準備しています</p> : <>
            {!initialSurvey && !!surveys.length && <label className="visitor-survey">参加するヒアリング
              <select aria-label="ヒアリングする調査" value={surveyId} onChange={event => { setSurveyId(event.target.value); setConsentAccepted(false); }}>
                <option value="">選択してください</option>{surveys.map(survey => <option key={survey.id} value={survey.id}>{survey.title}</option>)}
              </select>
            </label>}
            {!initialSurvey && !surveys.length && !error && <p>現在、公開中のヒアリングはありません。案内されたURLから参加できます。</p>}
            {initialSurvey && !selectedSurvey && !error && <p>このヒアリングは準備中、または見つかりません。招待URLをご確認ください。</p>}
            {selectedSurvey && generationEnabled && <div id="visitor-save-notice" className="visitor-save-notice">
              <p>施設の改善のため、送った発言を保存し、職員が読みます。
                {mode === 'llm' && '返答と整理のため、発言を外部AIに送ります。'}</p>
              {!microphoneOnServer && <p>マイクを使うと、音声がブラウザの提供元に送られる場合があります。</p>}
            </div>}
            {selectedSurvey && generationEnabled && consentRequired && <label className="visitor-consent">
              <input type="checkbox" checked={consentAccepted} onChange={event => setConsentAccepted(event.target.checked)}
                aria-describedby="visitor-save-notice" />会話の利用について確認し、同意します
            </label>}
            <div className="visitor-welcome-actions">
              <button ref={startButton} type="button" className="button visitor-start" aria-describedby={selectedSurvey && generationEnabled ? 'visitor-save-notice' : undefined} disabled={!canStart} onClick={() => void start()}>
                {busy ? <LoaderCircle className="spin" size={19} /> : null}はじめる<ArrowRight size={19} aria-hidden="true" />
              </button>
              <details className="visitor-about"><summary>会話と保存について</summary>
                <div className="visitor-about-body">
                  <p>{microphoneOnServer
                    ? 'マイクの音声は施設のサーバーで文字にし、録音は残しません。'
                    : 'アプリに録音は残りません。'}</p>
                  <p>聞き取った文字は送る前に直せます。氏名や連絡先は入力しないでください。</p>
                  {model && <p>モデル {model.metadata.name} · {model.metadata.authors.join('、')}{model.metadata.copyrightInformation ? ` / ${model.metadata.copyrightInformation}` : ''}</p>}
                </div>
              </details>
            </div>
          </>}
        </div>}
        {active && <div className="visitor-composer">
          <VoiceControls draft={text} draftSource={draftSource} onDraftChange={(value, paced) => {
            draftMeasuredPace.current = paced;
            setDraftSource('voice'); setTypingOpen(true); setText(value);
          }} onRecordingStart={() => { draftMeasuredPace.current = false; }}
            assistantMessage={failedReply || !latestAssistant ? undefined : { ...latestAssistant, measuredPace }}
            voiceOverride={presentation}
            serverAudioOnly={serverAudioOnly}
            disabled={working || !generationEnabled} sessionKey={conversation.id} composing={composing} activity={activity}
            onTextInput={openTextInput}
            onStateChange={(state, inputPending) => {
              audioPending.current = inputPending;
              setAudioBusy(inputPending);
              setVoiceState(state);
              if (state !== 'idle') setGreetingTurn(false);
            }}
            onPlaybackFrame={frame => { playbackRef.current = frame; }}
            renderEditor={showEditor ? recordingActions => (
              <div className="visitor-draft">
                <label htmlFor="visitor-input">{draftSource === 'voice' ? '聞き取った内容' : '体験や感想'}</label>
                <textarea id="visitor-input" ref={input} aria-label="体験や感想" value={text} rows={2} maxLength={6000}
                  disabled={working || !generationEnabled} onChange={event => { draftMeasuredPace.current = false; setText(event.target.value); }}
                  onCompositionStart={() => setComposing(true)} onCompositionEnd={() => setComposing(false)}
                  placeholder="良かったことや気になったこと"
                  onKeyDown={event => {
                    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.nativeEvent.isComposing) {
                      event.preventDefault();
                      void send();
                    }
                  }}/>
                <div className="visitor-draft-footer">
                  <div className="voice-toolbar visitor-draft-recording">{recordingActions}</div>
                  <div className="visitor-compose-actions">
                    <VisitorIconControl label={text.trim() ? '下書きを破棄' : '入力欄を閉じる'} align="end" className="visitor-draft-control">
                      <button type="button" className="visitor-text-close visitor-icon-button" disabled={working || audioBusy || composing}
                        aria-label={text.trim() ? '下書きを破棄' : '入力欄を閉じる'} onClick={() => {
                          if (!text.trim() || window.confirm('下書きを破棄しますか？')) {
                            draftMeasuredPace.current = false;
                            setText(''); setTypingOpen(false);
                          }
                        }}><X size={19} aria-hidden="true" /></button>
                    </VisitorIconControl>
                    <VisitorIconControl label="送る" align="end" className="visitor-send-control">
                      <button type="button" className="button visitor-send visitor-icon-button" aria-label="送る"
                        disabled={!canSubmit || !text.trim()} onClick={() => void send()}>
                        <Send size={19} aria-hidden="true" />
                      </button>
                    </VisitorIconControl>
                  </div>
                </div>
              </div>
            ) : undefined}
          />
        </div>}
        {finished && <div className="visitor-complete">
          <button ref={nextVisitorButton} type="button" className="button" disabled={!!busy} onClick={() => void run('leave', leaveSession)}>次の方へ<ArrowRight size={18} aria-hidden="true" /></button>
        </div>}
      </div>
    </main>
  </div>;
}
