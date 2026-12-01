import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { Keyboard, Mic, MicOff, Pause, Play, Square, Volume2, VolumeX } from 'lucide-react';
import { appendDictation, recognitionConstructor, recognitionErrorMessage, supportsSpeechOutput } from './browserSpeech';
import type { BrowserRecognition } from './browserSpeech';
import type { PlaybackFrame } from '../avatar/playback';
import type { VisitorPresentation } from '../api';
import { speechStatus, VoicevoxQueue } from './localSpeech';
import type { RecognitionLanguage } from './localSpeech';
import { LocalRecorder } from './LocalRecorder';
import { ACOUSTIC_PLAYBACK_RATE } from './acousticPacing';
import { useDeviceSettings } from '../device/DeviceContext';
import { VisitorIconControl } from '../visitor/VisitorIconControl';
import './voice.css';

export type VoiceState = 'idle' | 'starting' | 'listening' | 'stopping' | 'preparing_speech' | 'awaiting_speech' | 'speaking' | 'paused_speech' | 'error';
const draftLimit = 6000;
const recognitionLocales = { ja: 'ja-JP', en: 'en-US', zh: 'zh-CN', ko: 'ko-KR' } as const;
type Dictation = { text: string; measuredPace: boolean };

function isCapturing(state: VoiceState): boolean {
  return state === 'starting' || state === 'listening' || state === 'stopping';
}

export interface VoiceControlsProps {
  draft: string;
  draftSource?: 'voice' | 'text';
  onDraftChange: (text: string, measuredPace: boolean) => void;
  onRecordingStart?: () => void;
  assistantMessage?: { id: string; text: string; measuredPace?: boolean };
  disabled?: boolean;
  sessionKey: string;
  composing?: boolean;
  onStateChange?: (state: VoiceState, inputPending: boolean) => void;
  onTextInput?: () => void;
  renderEditor?: (recordingActions: ReactNode) => ReactNode;
  onPlaybackFrame?: (frame: PlaybackFrame) => void;
  variant?: 'visitor' | 'setup';
  activity?: string;
  voiceOverride?: Pick<VisitorPresentation, 'voice_mode' | 'speaker_id' | 'voice_tuning'>;
  serverAudioOnly?: boolean;
}

/** Dictation only fills the shared text draft. Sending always remains an explicit action. */
export function VoiceControls({ draft, draftSource, onDraftChange, onRecordingStart, assistantMessage, disabled = false, sessionKey, composing = false, onStateChange, onTextInput, renderEditor, onPlaybackFrame, variant = 'visitor', activity, voiceOverride, serverAudioOnly = false }: VoiceControlsProps) {
  const device = useDeviceSettings();
  const { services, setServices, performance: recognitionPerformance, setPerformance: setRecognitionPerformance } = device;
  const { silenceStop, recognitionLanguage } = device.settings;
  const inputMethod = serverAudioOnly ? 'local' : device.settings.inputMethod;
  const browserLanguage = recognitionLanguage && recognitionLanguage !== 'auto' ? recognitionLanguage : 'ja';
  const canAdaptPacing = variant === 'visitor' && inputMethod === 'local' && services?.acoustic_pacing === true && typeof AudioContext !== 'undefined';
  const voiceMode = variant === 'visitor' ? voiceOverride?.voice_mode : undefined;
  const outputMethod = serverAudioOnly ? 'voicevox' : voiceMode === 'voicevox' || voiceMode === 'browser' ? voiceMode : device.settings.outputMethod;
  const configuredSpeaker = typeof voiceOverride?.speaker_id === 'number' ? String(voiceOverride.speaker_id) : '';
  const remoteSpeaker = services?.voicevox.voices.find(voice => String(voice.id) === configuredSpeaker) ?? services?.voicevox.voices[0];
  const speakerId = serverAudioOnly ? String(remoteSpeaker?.id ?? '') : voiceMode === 'voicevox' ? configuredSpeaker : device.settings.speakerId;
  const voiceTuning = voiceMode === 'voicevox' ? voiceOverride?.voice_tuning : undefined;
  const setInputMethod = (value: 'browser'|'local') => device.update({ inputMethod: value });
  const setOutputMethod = (value: 'browser'|'voicevox') => device.update({ outputMethod: value });
  const setSpeakerId = (value: string) => device.update({ speakerId: value });
  const [state, setState] = useState<VoiceState>('idle');
  const currentState = useRef<VoiceState>('idle');
  const [adaptPacing, setAdaptPacing] = useState(false);
  const [autoRead, setAutoRead] = useState(device.settings.readByDefault);
  const [interim, setInterim] = useState('');
  const [error, setError] = useState('');
  const [dictation, setDictation] = useState('');
  const [pendingComposition, setPendingComposition] = useState(false);
  const [serviceBusy, setServiceBusy] = useState(false);
  const [voiceTerms, setVoiceTerms] = useState('');
  const [deviceInfo, setDeviceInfo] = useState('');
  const mounted = useRef(true);
  const draftRef = useRef(draft);
  const onDraftRef = useRef(onDraftChange);
  const disabledRef = useRef(disabled);
  const composingRef = useRef(composing);
  const stateCallbackRef = useRef(onStateChange);
  const playbackCallbackRef = useRef(onPlaybackFrame);
  const queueRef = useRef<VoicevoxQueue | null>(null);
  const recorderRef = useRef<LocalRecorder | null>(null);
  const settingsRequest = useRef<AbortController | null>(null);
  const termsRequest = useRef<AbortController | null>(null);
  const holdRef = useRef(false);
  const primaryMic = useRef<HTMLButtonElement>(null);
  const audioOptions = useRef<HTMLDetailsElement>(null);
  const audioTrigger = useRef<HTMLElement>(null);
  const playbackStop = useRef<HTMLButtonElement>(null);
  const recognitionRef = useRef<BrowserRecognition | null>(null);
  const recognitionEpoch = useRef(0);
  const speechEpoch = useRef(0);
  const speechRef = useRef<SpeechSynthesisUtterance | null>(null);
  const capturedText = useRef<string[]>([]);
  const deferredDictation = useRef<Dictation | null>(null);
  const dictationRef = useRef<Dictation | null>(null);
  const captureTimer = useRef<number | null>(null);
  const stopTimer = useRef<number | null>(null);
  const speechStartTimer = useRef<number | null>(null);
  const lastSeenMessage = useRef(assistantMessage?.id);
  const speakerIdRef = useRef(speakerId);
  const recognitionSupported = !!recognitionConstructor();
  const outputSupported = supportsSpeechOutput();

  draftRef.current = draft;
  onDraftRef.current = onDraftChange;
  disabledRef.current = disabled;
  composingRef.current = composing;
  stateCallbackRef.current = onStateChange;
  playbackCallbackRef.current = onPlaybackFrame;
  speakerIdRef.current = speakerId;
  const canRecognize = inputMethod === 'local'
    ? !!services?.local_stt.available && typeof MediaRecorder !== 'undefined' && !!navigator.mediaDevices?.getUserMedia
    : recognitionSupported;
  const canSpeak = serverAudioOnly ? !!services?.voicevox.available && !!speakerId
    : outputMethod === 'voicevox' ? !!services?.voicevox.available || outputSupported : outputSupported;

  const changeState = useCallback((next: VoiceState) => {
    currentState.current = next;
    if (!mounted.current) return;
    if (next === 'idle' && document.activeElement?.closest('.voice-playback')) {
      window.requestAnimationFrame(() => {
        if (currentState.current === 'idle' && document.activeElement === document.body) audioTrigger.current?.focus({ preventScroll: true });
      });
    }
    setState(next);
    stateCallbackRef.current?.(next, isCapturing(next) || !!deferredDictation.current || !!dictationRef.current);
  }, []);

  const clearSpeechStartTimer = useCallback(() => {
    if (speechStartTimer.current !== null) window.clearTimeout(speechStartTimer.current);
    speechStartTimer.current = null;
  }, []);

  const cancelSpeech = useCallback(() => {
    speechEpoch.current += 1;
    clearSpeechStartTimer();
    queueRef.current?.stop();
    playbackCallbackRef.current?.({ mode: 'none', time: 0 });
    if (speechRef.current) {
      speechRef.current.onstart = null;
      speechRef.current.onend = null;
      speechRef.current.onerror = null;
      speechRef.current.onpause = null;
      speechRef.current.onresume = null;
      speechRef.current = null;
      const synthesis = window.speechSynthesis;
      synthesis?.cancel();
      // cancel() empties the queue but does not clear the browser's pause state.
      if (synthesis?.paused) synthesis.resume();
    }
    changeState('idle');
  }, [changeState, clearSpeechStartTimer]);

  const cancelRecognition = useCallback(() => {
    recognitionEpoch.current += 1;
    recorderRef.current?.cancel();
    holdRef.current = false;
    if (captureTimer.current !== null) window.clearTimeout(captureTimer.current);
    captureTimer.current = null;
    if (stopTimer.current !== null) window.clearTimeout(stopTimer.current);
    stopTimer.current = null;
    const recognition = recognitionRef.current;
    recognitionRef.current = null;
    capturedText.current = [];
    deferredDictation.current = null;
    dictationRef.current = null;
    if (recognition) {
      recognition.onstart = null;
      recognition.onresult = null;
      recognition.onend = null;
      recognition.onerror = null;
      try { recognition.abort(); } catch { /* Already ended; no automatic restart. */ }
    }
    if (mounted.current) {
      setInterim('');
      setDictation('');
      setPendingComposition(false);
    }
    changeState('idle');
  }, [changeState]);

  const deliverDictation = useCallback((text: string, measuredPace = false) => {
    const final = text.trim();
    if (!final) return;
    const captured = { text: final, measuredPace };
    if (composingRef.current) {
      deferredDictation.current = captured;
      if (mounted.current) setPendingComposition(true);
    } else if (draftRef.current.trim() || final.length > draftLimit) {
      dictationRef.current = captured;
      setDictation(final);
    } else {
      draftRef.current = final;
      onDraftRef.current(final, captured.measuredPace);
    }
    changeState(currentState.current);
  }, [changeState]);

  const chooseDictation = (choice: 'append' | 'replace' | 'discard') => {
    if (composingRef.current || !dictationRef.current) return;
    const captured = dictationRef.current;
    if (choice !== 'discard') {
      const next = choice === 'replace' ? captured.text : appendDictation(draftRef.current, captured.text);
      if (next.length > draftLimit) return;
      draftRef.current = next;
      onDraftRef.current(next, choice === 'replace' && captured.measuredPace);
    }
    dictationRef.current = null;
    setDictation('');
    changeState(currentState.current);
    window.requestAnimationFrame(() => primaryMic.current?.focus());
  };

  if (!queueRef.current) queueRef.current = new VoicevoxQueue({ state: changeState, playback: frame => playbackCallbackRef.current?.(frame) });
  if (!recorderRef.current) recorderRef.current = new LocalRecorder({ state: changeState, final: deliverDictation,
    error: message => { if (mounted.current) setError(message); }, performance: value => { if (mounted.current) setRecognitionPerformance(value); } });

  const refreshServices = async () => {
    settingsRequest.current?.abort();
    const controller = settingsRequest.current = new AbortController();
    setServiceBusy(true);
    try {
      const next = await speechStatus(controller.signal);
      if (!mounted.current || controller.signal.aborted) return;
      setServices(next);
      setSpeakerId(next.voicevox.voices.some(voice => String(voice.id) === speakerIdRef.current) ? speakerIdRef.current : String(next.voicevox.voices[0]?.id ?? ''));
    } catch {
      if (!controller.signal.aborted && mounted.current) setError('ローカル音声サービスの状態を取得できません。ブラウザ音声と文字で続けられます。');
    } finally { if (!controller.signal.aborted && mounted.current) setServiceBusy(false); }
  };
  const loadVoiceTerms = async () => {
    termsRequest.current?.abort();
    const controller = termsRequest.current = new AbortController();
    setVoiceTerms('選択した声の利用条件を取得しています…');
    try {
      const response = await fetch(`/api/speech/voices/${encodeURIComponent(speakerId)}/terms`, { signal: controller.signal });
      const data = await response.json();
      if (!mounted.current || controller.signal.aborted) return;
      setVoiceTerms(response.ok ? `${data.credit}\n${data.policy_text}\n${data.note}` : '個別の規約を取得できません。音声ライブラリの配布元で最新条件を確認してください。');
    } catch { if (!controller.signal.aborted && mounted.current) setVoiceTerms('個別の規約を取得できません。配布元の利用条件を確認してください。'); }
  };

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      settingsRequest.current?.abort();
      termsRequest.current?.abort();
      cancelRecognition();
      cancelSpeech();
    };
  }, [cancelRecognition, cancelSpeech]);

  useEffect(() => {
    cancelRecognition();
    cancelSpeech();
    setPendingComposition(false);
    setError('');
    setAdaptPacing(false);
    setAutoRead(device.settings.readByDefault);
    settingsRequest.current?.abort(); setServiceBusy(false);
    termsRequest.current?.abort(); setVoiceTerms('');
    lastSeenMessage.current = assistantMessage?.id;
    // Session identity is the boundary: never carry a late result into another visitor.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionKey, cancelRecognition, cancelSpeech]);

  useEffect(() => {
    if (variant === 'setup' && !services) void refreshServices();
    // Only preparing the terminal probes local engines. Other admin work stays independent.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [variant]);

  useEffect(() => {
    if (disabled) {
      cancelRecognition();
      cancelSpeech();
    }
  }, [disabled, cancelRecognition, cancelSpeech]);

  useEffect(() => {
    if (!composing && deferredDictation.current && !disabled) {
      // compositionend can precede the final input event. Wait one browser task.
      const timer = window.setTimeout(() => {
        if (!mounted.current || disabledRef.current || composingRef.current || !deferredDictation.current) return;
        const captured = deferredDictation.current;
        deferredDictation.current = null;
        setPendingComposition(false);
        deliverDictation(captured.text, captured.measuredPace);
      }, 0);
      return () => window.clearTimeout(timer);
    }
  }, [composing, disabled, deliverDictation]);

  const speakNative = useCallback((text: string, rate = 1) => {
    if (!supportsSpeechOutput() || !text.trim() || disabledRef.current) return;
    cancelRecognition();
    cancelSpeech();
    setError('');
    const epoch = ++speechEpoch.current;
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = 'ja-JP';
    utterance.rate = rate;
    const japanese = window.speechSynthesis.getVoices().filter(voice => voice.lang.toLowerCase().startsWith('ja'));
    utterance.voice = japanese.find(voice => voice.localService) ?? japanese[0] ?? null;
    const current = () => mounted.current && speechEpoch.current === epoch && speechRef.current === utterance && !disabledRef.current;
    utterance.onstart = () => { if (current()) { clearSpeechStartTimer(); changeState('speaking'); playbackCallbackRef.current?.({mode:'simple',time:0,weight:.65}); } };
    utterance.onpause = () => { if (current()) { changeState('paused_speech'); playbackCallbackRef.current?.({mode:'none',time:0}); } };
    utterance.onresume = () => { if (current()) { changeState('speaking'); playbackCallbackRef.current?.({mode:'simple',time:0,weight:.65}); } };
    utterance.onend = () => { if (current()) { clearSpeechStartTimer(); speechRef.current = null; playbackCallbackRef.current?.({mode:'none',time:0}); changeState('idle'); } };
    utterance.onerror = event => {
      if (!current()) return;
      clearSpeechStartTimer();
      speechRef.current = null;
      playbackCallbackRef.current?.({mode:'none',time:0});
      changeState('idle');
      if (event.error !== 'canceled' && event.error !== 'interrupted') setError('読み上げを開始できませんでした。返答は画面の文字で確認できます。');
    };
    speechRef.current = utterance;
    changeState('preparing_speech');
    speechStartTimer.current = window.setTimeout(() => {
      if (!current()) return;
      cancelSpeech();
      setError('読み上げを開始できませんでした。返答は画面の文字で確認できます。');
    }, 10_000);
    try {
      if (window.speechSynthesis.paused) window.speechSynthesis.resume();
      window.speechSynthesis.speak(utterance);
    }
    catch {
      cancelSpeech();
      setError('この環境では読み上げを開始できません。返答は画面の文字で確認できます。');
    }
  }, [cancelRecognition, cancelSpeech, changeState, clearSpeechStartTimer]);

  const speak = useCallback((text: string, measuredPace = false) => {
    if (!text.trim() || disabledRef.current) return;
    if (serverAudioOnly && (!services?.voicevox.available || !speakerId)) return;
    const rate = measuredPace ? ACOUSTIC_PLAYBACK_RATE : 1;
    if (outputMethod !== 'voicevox' || !speakerId) { speakNative(text, rate); return; }
    cancelRecognition(); cancelSpeech(); setError('');
    const epoch = speechEpoch.current;
    void queueRef.current?.speak(text, Number(speakerId), voiceTuning, rate).catch((error: Error & { remainingText?: string }) => {
      if (!mounted.current || epoch !== speechEpoch.current || disabledRef.current) return;
      const browserFallback = !serverAudioOnly && supportsSpeechOutput();
      if (browserFallback) speakNative(error.remainingText ?? text, rate);
      setError(browserFallback ? '音声サービスに接続できなかったため、残りをブラウザで読み上げます。' : '読み上げを利用できません。返答は文字で確認できます。');
    });
  }, [outputMethod, speakerId, voiceTuning, speakNative, cancelRecognition, cancelSpeech, serverAudioOnly, services?.voicevox.available]);

  const togglePause = () => {
    try {
      if (speechRef.current) {
        if (state === 'paused_speech') { window.speechSynthesis.resume(); changeState('speaking'); playbackCallbackRef.current?.({ mode: 'simple', time: 0 }); }
        else { window.speechSynthesis.pause(); changeState('paused_speech'); playbackCallbackRef.current?.({ mode: 'none', time: 0 }); }
      } else {
        if (state === 'paused_speech' || state === 'awaiting_speech') queueRef.current?.resume(); else queueRef.current?.pause();
      }
    } catch { cancelSpeech(); setError('読み上げを再開できませんでした。返答は文字で確認できます。'); }
  };

  const inspectDevices = async () => {
    // Enumerating does not open a microphone or request permission.
    if (!navigator.mediaDevices?.enumerateDevices) { setDeviceInfo('このブラウザでは機器一覧を取得できません。端末のサウンド設定を確認してください。'); return; }
    try {
      const devices = await navigator.mediaDevices.enumerateDevices();
      if (!mounted.current) return;
      const inputs = devices.filter(device => device.kind === 'audioinput');
      const outputs = devices.filter(device => device.kind === 'audiooutput');
      setDeviceInfo(`マイク入力 ${inputs.length}件・音声出力 ${outputs.length}件を検出しました。権限により一覧が制限される場合があります。出力先と音量は端末のサウンド設定で確認してください。`);
    } catch { if (mounted.current) setDeviceInfo('機器一覧を取得できませんでした。端末のサウンド設定を確認してください。'); }
  };

  useEffect(() => {
    if (!assistantMessage || assistantMessage.id === lastSeenMessage.current || disabled) return;
    lastSeenMessage.current = assistantMessage.id;
    if (autoRead) speak(assistantMessage.text, assistantMessage.measuredPace);
  }, [assistantMessage?.id, assistantMessage?.text, assistantMessage?.measuredPace, autoRead, disabled, speak]);

  const startRecognition = (held = false) => {
    if (disabled || recognitionRef.current) return;
    const Constructor = recognitionConstructor();
    if (!Constructor) return;
    cancelSpeech();
    cancelRecognition();
    holdRef.current = held;
    setError('');
    const epoch = ++recognitionEpoch.current;
    const recognition = new Constructor();
    const seenFinalIndices = new Set<number>();
    recognitionRef.current = recognition;
    recognition.lang = recognitionLocales[browserLanguage];
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.maxAlternatives = 1;
    const current = () => mounted.current && recognitionEpoch.current === epoch && !disabledRef.current;
    recognition.onstart = () => {
      if (!current() || currentState.current === 'stopping') return;
      if (held && !holdRef.current) { stopRecognition(); return; }
      if (captureTimer.current !== null) window.clearTimeout(captureTimer.current);
      changeState('listening');
      captureTimer.current = window.setTimeout(stopRecognition, 30_000);
    };
    recognition.onresult = event => {
      if (!current()) return;
      const finals: string[] = [];
      const previews: string[] = [];
      for (let index = 0; index < event.results.length; index += 1) {
        const result = event.results[index];
        const text = result?.[0]?.transcript?.trim();
        if (!text) continue;
        if (result.isFinal && !seenFinalIndices.has(index)) {
          seenFinalIndices.add(index);
          finals.push(text);
        } else if (!result.isFinal) previews.push(text);
      }
      if (finals.length) capturedText.current.push(finals.join(''));
      setInterim(previews.join(''));
    };
    recognition.onerror = event => {
      if (!current()) return;
      const final = capturedText.current.join('');
      cancelRecognition();
      if (event.error !== 'aborted') {
        deliverDictation(final);
        setError(recognitionErrorMessage(event.error));
        changeState('error');
      }
    };
    recognition.onend = () => {
      if (!current()) return;
      if (captureTimer.current !== null) window.clearTimeout(captureTimer.current);
      captureTimer.current = null;
      if (stopTimer.current !== null) window.clearTimeout(stopTimer.current);
      stopTimer.current = null;
      recognitionRef.current = null;
      setInterim('');
      if (!seenFinalIndices.size) setError(recognitionErrorMessage('no-speech'));
      const final = capturedText.current.join('');
      capturedText.current = [];
      deliverDictation(final);
      changeState('idle');
    };
    changeState('starting');
    captureTimer.current = window.setTimeout(() => {
      if (!current() || currentState.current !== 'starting') return;
      cancelRecognition();
      setError('マイクの準備が完了しませんでした。文字で入力するか、もう一度お試しください。');
    }, 10_000);
    try { recognition.start(); }
    catch {
      cancelRecognition();
      setError('音声入力を開始できませんでした。マイクの権限を確認するか、文字で入力してください。');
      changeState('error');
    }
  };

  const stopRecognition = () => {
    holdRef.current = false;
    if (currentState.current === 'stopping') return;
    if (captureTimer.current !== null) window.clearTimeout(captureTimer.current);
    captureTimer.current = null;
    if (inputMethod === 'local') { recorderRef.current?.stop(); return; }
    const recognition = recognitionRef.current;
    if (!recognition) return;
    changeState('stopping');
    try {
      stopTimer.current = window.setTimeout(() => {
        if (recognitionRef.current === recognition) {
          const final = capturedText.current.join('');
          cancelRecognition();
          deliverDictation(final);
          setError('聞き取りを終了しました。確定して入力欄に入った文字を確認してください。');
        }
      }, 4000);
      recognition.stop();
    } catch {
      cancelRecognition();
      setError('聞き取りを終了できませんでした。入力済みの文字は残っています。');
    }
  };

  const startInput = (held = false) => {
    if (disabledRef.current || !canRecognize || isCapturing(currentState.current) || deferredDictation.current || dictationRef.current) return;
    onRecordingStart?.();
    if (inputMethod === 'browser') { startRecognition(held); return; }
    cancelSpeech(); cancelRecognition(); setError('');
    holdRef.current = held;
    void recorderRef.current?.start(silenceStop && !held, canAdaptPacing && adaptPacing, recognitionLanguage);
  };
  const stopHold = () => { if (holdRef.current) stopRecognition(); };

  const listening = isCapturing(state);
  const stateLabel: Record<VoiceState, string> = {
    idle: '音声入力は停止中', starting: 'マイクを準備しています', listening: '聞き取り中',
    stopping: inputMethod === 'local' ? '音声を文字にしています' : '聞き取りを終了しています', preparing_speech: '読み上げを準備しています', awaiting_speech: '再生ボタンを押すと読み上げます', speaking: '返答を読み上げています', paused_speech: '読み上げを一時停止しています', error: '文字入力で続けられます',
  };

  const awaitingPlayback = state === 'awaiting_speech';
  const playing = state === 'speaking' || state === 'preparing_speech' || state === 'paused_speech' || awaitingPlayback;
  const hold = device.settings.activation === 'hold';
  const choosingDraft = !!dictation || pendingComposition;
  const appendTooLong = !!dictation && appendDictation(draft, dictation).length > draftLimit;
  const credit = outputMethod === 'voicevox' ? services?.voicevox.voices.find(voice => String(voice.id) === speakerId)?.credit : undefined;
  const voiceDraft = draftSource === 'voice' && !!draft.trim();
  const inputStatus = hold && state === 'listening' ? '聞き取り中。離すと終了します' : stateLabel[state];
  const status = activity || (dictation ? '聞き取った内容を確認してください' : state === 'idle' || state === 'error' ? '' : inputStatus);
  const paused = state === 'paused_speech';
  const pauseAction = awaitingPlayback ? '再生' : paused ? '再開' : '一時停止';
  const pauseLabel = `読み上げを${pauseAction}`;
  const pauseIcon = paused || awaitingPlayback ? <Play size={18} aria-hidden="true" /> : <Pause size={18} aria-hidden="true" />;
  const playbackActions = <>
    {(state === 'speaking' || paused || awaitingPlayback) && (variant === 'visitor'
      ? <VisitorIconControl label={pauseAction} align="end">
        <button type="button" className="voice-quiet visitor-icon-button" aria-label={pauseLabel} onClick={togglePause}>{pauseIcon}</button>
      </VisitorIconControl>
      : <button type="button" className="voice-quiet" aria-label={pauseLabel} onClick={togglePause}>{pauseIcon}{pauseLabel}</button>)}
    {playing && (variant === 'visitor'
      ? <VisitorIconControl label="読み上げ停止" align="end">
        <button ref={playbackStop} type="button" className="voice-quiet visitor-icon-button" aria-label="読み上げ停止" onClick={cancelSpeech}><VolumeX size={19} aria-hidden="true" /></button>
      </VisitorIconControl>
      : <button type="button" className="voice-quiet" aria-label="読み上げ停止" onClick={cancelSpeech}><VolumeX size={17} aria-hidden="true" />読み上げ停止</button>)}
  </>;
  const showInputActions = !choosingDraft;
  const holdLabel = state === 'listening' ? '離して終了' : voiceDraft ? '押して録り直す' : '押して話す';
  const micLabel = state === 'listening' ? '聞き取りを終了' : 'マイクで入力';
  const recordingActions = showInputActions && <>
    {hold ? <VisitorIconControl label={holdLabel}><button ref={primaryMic} type="button" className={`${renderEditor && !listening ? 'voice-quiet' : 'voice-mic'} visitor-icon-button voice-ptt ${listening ? 'is-listening' : ''}`} aria-label="押している間話す" aria-pressed={holdRef.current}
      disabled={disabled || !canRecognize || state === 'stopping'}
      onPointerDown={event => { if (!event.isPrimary || event.button !== 0) return; event.preventDefault(); event.currentTarget.setPointerCapture(event.pointerId); startInput(true); }}
      onPointerUp={event => { if (event.isPrimary) stopHold(); }} onPointerCancel={event => { if (event.isPrimary && holdRef.current) cancelRecognition(); }} onLostPointerCapture={event => { if (event.isPrimary) stopHold(); }}
      onKeyDown={event => { if ((event.key === ' ' || event.key === 'Enter') && !event.repeat) { event.preventDefault(); startInput(true); } }}
      onKeyUp={event => { if (event.key === ' ' || event.key === 'Enter') { event.preventDefault(); stopHold(); } }}
      onBlur={stopHold}><Mic size={20} aria-hidden="true" /></button></VisitorIconControl>
    : <VisitorIconControl label={state === 'listening' ? micLabel : voiceDraft ? '録り直す' : '話す'}>
      <button ref={primaryMic} type="button" className={`${renderEditor && !listening ? 'voice-quiet' : 'voice-mic'} visitor-icon-button ${listening ? 'is-listening' : ''}`}
        aria-label={micLabel} disabled={disabled || !canRecognize || state === 'starting' || state === 'stopping'}
        onClick={() => state === 'listening' ? stopRecognition() : startInput()}>
        {listening ? <Square size={18} aria-hidden="true" /> : <Mic size={20} aria-hidden="true" />}
      </button>
    </VisitorIconControl>}
    {listening && <VisitorIconControl label="キャンセル">
      <button type="button" className="voice-quiet visitor-icon-button" aria-label="キャンセル" onClick={() => { cancelRecognition(); window.requestAnimationFrame(() => primaryMic.current?.focus()); }}><MicOff size={18} aria-hidden="true" /></button>
    </VisitorIconControl>}
  </>;

  return <section className={`voice-controls voice-${variant}`} data-voice-state={variant === 'visitor' ? state : undefined} aria-label={variant === 'setup' ? '端末の音声設定' : '音声入力と読み上げ'}>
    {variant === 'visitor' ? <>
      <div className={`voice-status ${status ? '' : 'is-empty'}`} role="status" aria-live="polite">
        {status && <><span className={`voice-indicator ${listening || state === 'speaking' ? 'is-active' : ''}`} />{status}</>}
      </div>
      {showInputActions && (!renderEditor || playing) && <div className="voice-visitor-actions">
        {!renderEditor && <div className="voice-toolbar voice-input-actions">
          {recordingActions}
          {!listening && <VisitorIconControl label="文字で入力">
            <button type="button" className="voice-quiet voice-text-input visitor-icon-button" aria-label="文字で入力" onClick={onTextInput} disabled={disabled}><Keyboard size={20} aria-hidden="true" /></button>
          </VisitorIconControl>}
        </div>}
        {playing ? <div className="voice-toolbar voice-playback" role="group" aria-label="読み上げの操作">
          {playbackActions}
          {credit && <small className="voice-credit">{credit}</small>}
        </div> : canSpeak && !listening && !disabled && <VisitorIconControl label="返答の音声" align="end" className="voice-options-control"><details className="voice-options" ref={audioOptions} onKeyDown={event => {
          if (event.key === 'Escape' && audioOptions.current?.open) {
            audioOptions.current.open = false;
            audioTrigger.current?.focus();
          }
        }}>
          <summary ref={audioTrigger} className="visitor-icon-button" aria-label="返答の音声"><Volume2 size={20} aria-hidden="true" /></summary>
          <div className="voice-options-panel">
            {assistantMessage && <button type="button" className="voice-quiet" aria-label="直近の返答を読み上げる" onClick={() => {
              speak(assistantMessage.text, assistantMessage.measuredPace);
              window.requestAnimationFrame(() => playbackStop.current?.focus({ preventScroll: true }));
            }}><Play size={17} aria-hidden="true" />いまの返答を聞く</button>}
            <label className="voice-read-toggle"><input type="checkbox" aria-label="返答を読み上げる" checked={autoRead} onChange={event => {
              lastSeenMessage.current = assistantMessage?.id;
              setAutoRead(event.target.checked);
            }} />次の返答から自動再生</label>
            {canAdaptPacing && <details className="voice-optional-settings">
              <summary>読み上げの調整</summary>
              <label className="voice-read-toggle"><input type="checkbox" checked={adaptPacing} onChange={event => setAdaptPacing(event.target.checked)} />話す間に合わせて返答の読み上げを調整する（任意）</label>
              <p>話すときの間をこの端末で測り、返答の速さと案内役の動きに使います。</p>
            </details>}
            {credit && <small className="voice-credit">{credit}</small>}
          </div>
        </details></VisitorIconControl>}
      </div>}
      {interim && <p className="voice-interim">聞き取り中の文字：{interim}</p>}
      {pendingComposition && <p className="voice-hint">文字の変換を確定すると、聞き取った内容を確認できます。</p>}
      {dictation && <div className="voice-dictation" role="group" aria-label="聞き取った内容">
        <strong>聞き取った内容</strong><p>{dictation}</p>
        {appendTooLong && <p className="voice-hint">入力欄には6,000文字まで入ります。下書きを短くするか、必要な部分をコピーして使えます。</p>}
        <div>
          <button type="button" className="voice-mic" disabled={composing || disabled || appendTooLong} onClick={() => chooseDictation('append')}>下書きに追加</button>
          <button type="button" className="voice-quiet" disabled={composing || disabled || dictation.length > draftLimit} onClick={() => chooseDictation('replace')}>下書きと置き換え</button>
          <button type="button" className="voice-quiet" disabled={composing || disabled} onClick={() => chooseDictation('discard')}>聞き取った内容を破棄</button>
        </div>
      </div>}
      {error && <p className="voice-error" role="alert">{error}</p>}
      {!canRecognize && <p className="voice-hint">{inputMethod === 'local' ? '音声入力に接続できません。文字で続けられます。' : 'このブラウザでは音声入力を利用できません。文字でそのまま会話できます。'}</p>}
      {!canSpeak && assistantMessage && <p className="voice-hint">読み上げは利用できません。返答は文字で確認できます。</p>}
      {renderEditor?.(recordingActions)}
    </> : <>
      <div className="device-form-grid">
        <label>音声入力の方式<select aria-label="音声入力の方式" value={inputMethod} onChange={event => { cancelRecognition(); setInputMethod(event.target.value as 'browser'|'local'); }}><option value="browser">ブラウザ音声認識</option><option value="local" disabled={!services?.local_stt.available}>ローカルSTT</option></select></label>
        <label>音声入力の言語
          <select aria-label="音声入力の言語" value={inputMethod === 'local' ? recognitionLanguage : browserLanguage} onChange={event => {
            cancelRecognition();
            device.update({ recognitionLanguage: event.target.value as RecognitionLanguage | '' });
          }}>
            {inputMethod === 'local' && <option value="">サーバー設定に従う</option>}
            <option value="ja">日本語</option>
            <option value="en">英語</option>
            <option value="zh">中国語</option>
            <option value="ko">韓国語</option>
            {inputMethod === 'local' && <option value="auto">自動検出</option>}
          </select>
        </label>
        <label>マイクの操作<select aria-label="マイクの操作" value={device.settings.activation} onChange={event => device.update({ activation: event.target.value as 'toggle'|'hold' })}><option value="toggle">クリックで開始・終了</option><option value="hold">押している間だけ話す</option></select></label>
        <label>読み上げの方式<select aria-label="読み上げの方式" value={outputMethod} onChange={event => { cancelSpeech(); setOutputMethod(event.target.value as 'browser'|'voicevox'); }}><option value="browser">ブラウザ音声合成</option><option value="voicevox" disabled={!services?.voicevox.available}>VOICEVOX</option></select></label>
        {outputMethod === 'voicevox' && <label>VOICEVOXの声<select aria-label="VOICEVOXの声" value={speakerId} onChange={event => { cancelSpeech(); termsRequest.current?.abort(); setVoiceTerms(''); setSpeakerId(event.target.value); }}>{services?.voicevox.voices.map(voice => <option key={voice.id} value={voice.id}>{voice.name}／{voice.style}</option>)}</select></label>}
      </div>
      <label className="voice-read-toggle"><input type="checkbox" checked={device.settings.readByDefault} onChange={event => device.update({ readByDefault: event.target.checked })} />次の来訪者も最初から返答を読み上げる</label>
      {inputMethod === 'local' && <label className="voice-read-toggle"><input type="checkbox" checked={silenceStop} onChange={event => device.update({ silenceStop: event.target.checked })} />無音が続いたら録音を終了（最長30秒）</label>}
      <div className="device-actions"><button type="button" className="voice-quiet" disabled={!canSpeak || playing} onClick={() => speak('音声の確認です。聞こえ方と音量を確認してください。')}><Volume2 size={17} />試しに声を聞く</button>{playbackActions}<button type="button" className="voice-quiet" onClick={() => void inspectDevices()}>端末の音声を確認</button></div>
      {playing && <p className="voice-status" role="status">{stateLabel[state]}</p>}
      {deviceInfo && <p className="voice-hint" role="status">{deviceInfo}</p>}
      {error && <p className="voice-error" role="alert">{error}</p>}
      {outputMethod === 'voicevox' && <div className="device-voice-license"><strong>{services?.voicevox.voices.find(voice => String(voice.id) === speakerId)?.credit}</strong><div className="device-actions"><a href="https://voicevox.hiroshiba.jp/term/" target="_blank" rel="noreferrer">ソフトウェアの利用条件</a><button type="button" className="voice-quiet" onClick={() => void loadVoiceTerms()}>選択した声の利用条件</button></div>{voiceTerms && <p className="voice-policy">{voiceTerms}</p>}</div>}
      <details className="device-details"><summary>接続方法と診断</summary>
        <div className="device-connection" role="status"><p>{serviceBusy ? '接続を確認しています…' : services?.local_stt.message ?? '接続状態を確認してください。'}</p><p>{services?.voicevox.message}</p></div>
        <button type="button" className="voice-quiet" onClick={() => void refreshServices()} disabled={serviceBusy}>接続状態を更新</button>
        <p>{services?.setup.voicevox ?? 'VOICEVOX Engineを127.0.0.1:50021で起動します。'}</p><p>{services?.setup.local_stt ?? '取得済みモデルのSTT_MODEL_PATHと、必要ならSTT_PYTHON_PATHを設定します。モデルは自動取得しません。'}</p>
        {services?.local_stt.worker && <p>接続確認時のSTT：{services.local_stt.worker.state}。未使用時は自動でモデルを解放します。</p>}
        {services?.local_stt.configured_engine && <p>認識の実行設定 {services.local_stt.configured_engine.device.toUpperCase()} / {services.local_stt.configured_engine.compute_type}{services.local_stt.worker?.engine ? '（モデルを確認済み）' : '（モデル未確認）'}</p>}
        {recognitionPerformance && <p aria-label="直近のローカル認識時間">直近の認識 {recognitionPerformance.elapsed_seconds.toFixed(2)}秒・{recognitionPerformance.worker_reused ? '準備済みモデルを再利用' : 'モデルを初回準備'}{recognitionPerformance.engine && `・${recognitionPerformance.engine.device.toUpperCase()} / ${recognitionPerformance.engine.compute_type}`}</p>}
        <p>端末設定はこのタブで引き継ぎ、再読み込みすると戻ります。</p>
        {inputMethod === 'browser' && <p>ブラウザ音声認識では、提供元に音声が送られる場合があります。</p>}
      </details>
    </>}
  </section>;
}
