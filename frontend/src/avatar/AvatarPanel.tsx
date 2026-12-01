import { Component, lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react';
import type { ErrorInfo, ReactNode } from 'react';
import { Box } from 'lucide-react';
import { inspectLocalVRM, type LocalVRM } from './vrmFile';
import type { PlaybackRef } from './playback';
import { safePresentation, type AvatarPhase, type Presentation } from './presentation';
import type { VRMDiagnostics } from './VRMScene';
import { useDeviceSettings } from '../device/DeviceContext';
import { useUnsavedChanges } from '../navigation';
import './avatar.css';

export type { AvatarPhase } from './presentation';
const GuideScene = lazy(() => import('./GuideScene'));
const VRMScene = lazy(() => import('./VRMScene'));

class SceneBoundary extends Component<{ children: ReactNode; onError: () => void }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  componentDidCatch(_error: Error, _info: ErrorInfo) { this.props.onError(); }
  render() { return this.state.failed ? null : this.props.children; }
}

const labels: Record<AvatarPhase, string> = {
  idle: 'お話を待っています', greeting: 'こんにちは', starting: 'マイクを準備しています', listening: 'お話を聞いています',
  stopping: '音声を文字にしています', preparing_speech: '読み上げを準備しています', awaiting_speech: '再生の操作を待っています', speaking: '返答を読み上げています', paused_speech: '読み上げを一時停止しています', error: '文字でそのまま続けられます', thinking: '返答を考えています',
  completed: 'お話をお聞かせいただき、ありがとうございました',
};
const conditionLabels: Record<string, string> = { onlyAuthor: '作者のみ', onlySeparatelyLicensedPerson: '別途許可された人', everyone: 'すべての人', personalNonProfit: '個人の非営利利用', personalProfit: '個人の営利利用まで', corporation: '法人の利用まで', required: '表記が必要', unnecessary: '省略可能', prohibited: '禁止', allowModification: '改変可能', allowModificationRedistribution: '改変・再配布可能' };
const condition = (value: string, fallback: string) => conditionLabels[value] ?? (value || fallback);

/** Optional presentation only. Disabling or failing 3D never interrupts dialogue. */
export function AvatarPanel({
  phase, playbackRef, presentation, variant = 'visitor', suspended = false, immersive = false, closeUp = false, enabledOverride, modelOverride,
}: {
  phase: AvatarPhase;
  playbackRef?: PlaybackRef;
  presentation?: Presentation;
  variant?: 'visitor'|'setup';
  suspended?: boolean;
  immersive?: boolean;
  closeUp?: boolean;
  enabledOverride?: boolean;
  modelOverride?: LocalVRM | null;
}) {
  const device = useDeviceSettings();
  const { setModel, diagnostics, setDiagnostics } = device;
  const stage = immersive && variant === 'visitor';
  const model = stage && modelOverride !== undefined ? modelOverride : device.model;
  const enabled = stage ? enabledOverride ?? true : device.settings.avatarEnabled;
  const framing = device.settings.framing;
  const [unavailable, setUnavailable] = useState(false);
  const [pendingModel, setPendingModel] = useState<LocalVRM | null>(null);
  useUnsavedChanges(variant === 'setup' && !!pendingModel, '選択したVRMはまだ表示準備が完了していません。選択を取り消して移動しますか？');
  const [consented, setConsented] = useState(false);
  const [inspecting, setInspecting] = useState(false);
  const [loadingModel, setLoadingModel] = useState(false);
  const [modelError, setModelError] = useState('');
  const [modelFailed, setModelFailed] = useState(false);
  const [playbackMode, setPlaybackMode] = useState('none');
  const selectionEpoch = useRef(0);
  const mounted = useRef(true);
  const fail = useCallback(() => setUnavailable(true), []);
  const failVRM = useCallback((message: string) => { setModelError(message); setLoadingModel(false); setModelFailed(true); setDiagnostics(null); }, []);
  const readyVRM = useCallback((value: VRMDiagnostics) => { setDiagnostics(value); setLoadingModel(false); }, []);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; selectionEpoch.current += 1; };
  }, []);
  useEffect(() => {
    if (!enabled || suspended || phase !== 'speaking') { setPlaybackMode('none'); return; }
    let timer: number | undefined;
    const check = () => setPlaybackMode(document.hidden ? 'none' : playbackRef?.current.mode ?? 'none');
    const refresh = () => {
      window.clearInterval(timer);
      check();
      timer = document.hidden ? undefined : window.setInterval(check, 120);
    };
    refresh();
    document.addEventListener('visibilitychange', refresh);
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', refresh); };
  }, [playbackRef, enabled, suspended, phase]);
  useEffect(() => { setLoadingModel(enabled && !!model && !suspended && !modelFailed && !unavailable); }, [enabled, model, suspended, modelFailed, unavailable]);
  useEffect(() => { setModelFailed(false); }, [model]);
  const selectModel = async (file: File | undefined) => {
    if (!file) return;
    const epoch = ++selectionEpoch.current;
    setInspecting(true); setModelError(''); setPendingModel(null); setConsented(false);
    try {
      const selected = await inspectLocalVRM(file);
      if (mounted.current && selectionEpoch.current === epoch) setPendingModel(selected);
    } catch (error) {
      if (mounted.current && selectionEpoch.current === epoch) setModelError(error instanceof Error ? error.message : 'VRMファイルを確認できません。');
    } finally { if (mounted.current && selectionEpoch.current === epoch) setInspecting(false); }
  };
  if ((!enabled || suspended) && variant === 'visitor') return null;
  const lipMode = phase === 'speaking' ? playbackMode : 'none';
  const expression = phase === 'completed' ? 'gentle' : phase === 'greeting' ? 'warm' : lipMode !== 'none' ? safePresentation(presentation).expression : 'neutral';
  return <section className={`avatar-panel avatar-${variant} ${stage ? 'avatar-immersive' : ''} ${enabled ? 'is-enabled' : ''}`} data-avatar-phase={phase} data-lip-mode={lipMode} data-presentation={expression} aria-label="3Dガイド">
    {variant === 'setup' && <div className="avatar-toolbar">
      <span className="avatar-prototype"><Box size={14} aria-hidden="true" />対話ガイド</span>
      <button type="button" className="avatar-toggle" aria-pressed={enabled} onClick={() => {
        setUnavailable(false);
        device.update({ avatarEnabled: !enabled });
      }}>{enabled ? '3Dガイドを非表示' : '3Dガイドを表示'}</button>
    </div>}
    {enabled && <>
      {unavailable ? <p className="avatar-fallback" role="status">3Dを表示できません。このまま文字と音声で会話できます。</p>
        : <SceneBoundary onError={fail}><Suspense fallback={<p className="avatar-loading" role="status">3Dガイドを準備しています…</p>}>
          {model && !modelFailed ? <VRMScene model={model} phase={phase} framing={framing} immersive={stage} closeUp={stage && closeUp} playbackRef={playbackRef} presentation={presentation} onReady={readyVRM} onError={failVRM} />
            : <GuideScene phase={phase} immersive={stage} playbackRef={playbackRef} presentation={presentation} onUnavailable={fail} />}
        </Suspense></SceneBoundary>}
      {loadingModel && <p className="avatar-loading" role="status">VRMを読み込んでいます…</p>}
      {variant === 'setup' && !unavailable && <p className="avatar-phase" role="status">{labels[phase]}</p>}
      {variant === 'setup' && <p className="avatar-note" data-lip-mode={lipMode}>{lipMode === 'vowels' ? 'VOICEVOXの母音タイミングと実再生時間に合わせた口形です。' : lipMode === 'simple' ? 'ブラウザ読み上げでは、発話状態に合わせた簡易的な口の動きです。' : '音声の再生中だけ口が動きます。'}</p>}
      {model && !stage && <div className="vrm-current"><span>{variant === 'setup' ? '端末内VRM：' : ''}{model.metadata.name}<br /><small>作者：{model.metadata.authors.join('、')}{model.metadata.copyrightInformation ? ` / ${model.metadata.copyrightInformation}` : ''}</small></span>{variant === 'setup' && <button type="button" className="text-button" onClick={() => { setModel(null); setLoadingModel(false); setDiagnostics(null); }}>標準ガイドに戻す</button>}</div>}
      {modelError && <p className="avatar-model-error" role="alert">{variant === 'setup' ? modelError : '準備したガイドを表示できないため、標準表示へ切り替えました。'} 会話と保存はそのまま利用できます。</p>}
      {variant === 'setup' && diagnostics && (diagnostics.missingVowels.length > 0 || !diagnostics.hasBlink) && <p className="avatar-note">{diagnostics.missingVowels.length === 5 ? 'このモデルには口形がありません。' : diagnostics.missingVowels.length > 0 ? `未定義の母音（${diagnostics.missingVowels.join('・')}）は、モデルにある口形で近似します。` : ''}{!diagnostics.hasBlink ? '瞬きの表情は未定義です。' : ''}</p>}
      {variant === 'setup' && <details className="vrm-settings"><summary>VRMモデルを選ぶ</summary>
        {model && <label className="vrm-framing">表示範囲<select aria-label="アバターの表示範囲" value={framing} onChange={event => device.update({ framing: event.target.value as 'portrait'|'full' })}><option value="portrait">上半身を大きく</option><option value="full">全身</option></select></label>}
        <p>使用を許可されたVRM 1.0を選択できます。ファイルは端末内だけで読み込み、送信・保存しません。50MB以下で画像などが埋め込まれたモデルを使用してください。</p>
        <label className="vrm-file-label">端末のVRMファイル<input type="file" accept=".vrm" aria-label="端末のVRMファイル" disabled={inspecting} onChange={event => { void selectModel(event.target.files?.[0]); event.target.value = ''; }} /></label>
        {inspecting && <p role="status">モデルの形式と利用条件を確認しています…</p>}
        {pendingModel && <div className="vrm-license" aria-label="VRMの利用条件">
          <h4>{pendingModel.metadata.name}</h4><dl>
            <dt>作者・クレジット</dt><dd>{pendingModel.metadata.authors.join('、')}</dd>
            {pendingModel.metadata.copyrightInformation && <><dt>著作権表示</dt><dd>{pendingModel.metadata.copyrightInformation}</dd></>}
            <dt>ライセンスURL</dt><dd>{pendingModel.metadata.licenseUrl}</dd>
            {pendingModel.metadata.otherLicenseUrl && <><dt>追加の条件</dt><dd>{pendingModel.metadata.otherLicenseUrl}</dd></>}
            <dt>アバター利用</dt><dd>{condition(pendingModel.metadata.avatarPermission, '作者のみ（標準値）')}</dd>
            <dt>商用利用</dt><dd>{condition(pendingModel.metadata.commercialUsage, '個人の非営利利用（標準値）')}</dd>
            <dt>クレジット表記</dt><dd>{condition(pendingModel.metadata.creditNotation, '表記が必要（標準値）')}</dd>
            <dt>改変</dt><dd>{condition(pendingModel.metadata.modification, '禁止（標準値）')}</dd>
          </dl>
          {pendingModel.metadata.thirdPartyLicenses && <details><summary>第三者の利用条件</summary><p className="pre-wrap">{pendingModel.metadata.thirdPartyLicenses}</p></details>}
          <p>利用条件の自動判定はしません。表示した概要だけでなく、配布元と元ファイルの条件全文を確認してください。</p>
          <label className="vrm-consent"><input type="checkbox" checked={consented} onChange={event => setConsented(event.target.checked)} />この調査・表示環境での使用許可と必要なクレジット表記を確認しました</label>
          <div className="vrm-actions"><button type="button" className="button secondary" disabled={!consented} onClick={() => { setModel(pendingModel); setPendingModel(null); setLoadingModel(true); setModelError(''); setDiagnostics(null); setUnavailable(false); }}>このVRMを表示する</button><button type="button" className="text-button" onClick={() => { setPendingModel(null); setConsented(false); }}>選択を取り消す</button></div>
        </div>}
      </details>}
    </>}
  </section>;
}
