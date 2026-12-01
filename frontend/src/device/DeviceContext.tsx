import { createContext, useContext, useState, type ReactNode } from 'react';
import type { LocalVRM } from '../avatar/vrmFile';
import type { VRMDiagnostics } from '../avatar/VRMScene';
import type { RecognitionLanguage, SpeechStatus, STTPerformance } from '../voice/localSpeech';

export interface DeviceSettings {
  inputMethod: 'browser' | 'local';
  recognitionLanguage: RecognitionLanguage | '';
  outputMethod: 'browser' | 'voicevox';
  speakerId: string;
  silenceStop: boolean;
  activation: 'toggle' | 'hold';
  readByDefault: boolean;
  avatarEnabled: boolean;
  framing: 'portrait' | 'full';
}
const defaults: DeviceSettings = { inputMethod: 'browser', recognitionLanguage: '', outputMethod: 'browser', speakerId: '', silenceStop: false, activation: 'toggle', readByDefault: false, avatarEnabled: false, framing: 'portrait' };
interface DeviceContextValue {
  settings: DeviceSettings;
  update: (change: Partial<DeviceSettings>) => void;
  avatarConfigured: boolean;
  model: LocalVRM | null;
  setModel: (model: LocalVRM | null) => void;
  diagnostics: VRMDiagnostics | null;
  setDiagnostics: (value: VRMDiagnostics | null) => void;
  services: SpeechStatus | null;
  setServices: (value: SpeechStatus | null) => void;
  performance: STTPerformance | null;
  setPerformance: (value: STTPerformance | null) => void;
}
const Context = createContext<DeviceContextValue | null>(null);

/** Device preparation lives only in this page's memory, separate from visitor sessions. */
export function DeviceProvider({ children }: { children: ReactNode }) {
  const [avatarConfigured, setAvatarConfigured] = useState(false);
  const [settings, setSettings] = useState<DeviceSettings>(defaults);
  const [model, setModel] = useState<LocalVRM | null>(null);
  const [diagnostics, setDiagnostics] = useState<VRMDiagnostics | null>(null);
  const [services, setServices] = useState<SpeechStatus | null>(null);
  const [performance, setPerformance] = useState<STTPerformance | null>(null);
  return <Context.Provider value={{ settings, avatarConfigured, update: change => {
    if (change.avatarEnabled !== undefined) setAvatarConfigured(true);
    setSettings(current => ({ ...current, ...change }));
  }, model, setModel, diagnostics, setDiagnostics, services, setServices, performance, setPerformance }}>{children}</Context.Provider>;
}
export function useDeviceSettings() {
  const value = useContext(Context);
  if (!value) throw new Error('DeviceProvider is required');
  return value;
}
