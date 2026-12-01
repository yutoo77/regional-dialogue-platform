import { useRef, useState } from 'react';
import { ArrowRight, Monitor } from 'lucide-react';
import { AvatarPanel } from '../avatar/AvatarPanel';
import type { PlaybackFrame } from '../avatar/playback';
import { VoiceControls, type VoiceState } from '../voice/VoiceControls';
import { useDeviceSettings } from './DeviceContext';
import { navigateTo } from '../navigation';
import './device.css';
import LLMDiagnostics from './LLMDiagnostics';

export default function DevicePage({ generationEnabled }: { generationEnabled: boolean }) {
  const [state, setState] = useState<VoiceState>('idle');
  const playback = useRef<PlaybackFrame>({ mode: 'none', time: 0 });
  const { settings } = useDeviceSettings();
  const surveyId = new URLSearchParams(window.location.search).get('survey_id');
  const visitorUrl = surveyId ? `/visit/${encodeURIComponent(surveyId)}` : '/visit';
  return <div className="device-page">
    <div className="device-intro"><p><Monitor size={18} aria-hidden="true"/>このタブの来訪者画面に設定を引き継ぎます。</p><button type="button" className="button" onClick={() => navigateTo(visitorUrl)}>来訪者画面を開く<ArrowRight size={18} /></button></div>
    <div className={`device-workspace ${settings.avatarEnabled ? 'has-avatar' : ''}`}>
      <div className="device-preparation">
        <section className="panel device-section"><header><h2>マイクと読み上げ</h2></header><VoiceControls variant="setup" draft="" onDraftChange={() => undefined} sessionKey="device-preview" onStateChange={setState} onPlaybackFrame={frame => { playback.current = frame; }} /></section>
        <section className="panel device-section"><header><h2>アバター</h2></header><AvatarPanel variant="setup" phase={state} playbackRef={playback} /></section>
      </div>
      <aside className="device-support" aria-label="AIの診断">
        {!generationEnabled && <p className="small-note" role="status">この起動ではAI生成を停止しています。保存済みの結果は閲覧できます。</p>}
        <LLMDiagnostics/>
      </aside>
    </div>
  </div>;
}
