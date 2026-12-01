/** Small browser boundary; replace this adapter when adopting local STT or TTS. */
export type RecognitionAlternative = { transcript: string; confidence?: number };
export type RecognitionResult = { readonly isFinal: boolean; readonly length: number; readonly [index: number]: RecognitionAlternative };
export type RecognitionResults = { readonly length: number; readonly [index: number]: RecognitionResult };
export type RecognitionEvent = { resultIndex: number; results: RecognitionResults };
export type RecognitionError = { error: string };

export interface BrowserRecognition {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  maxAlternatives: number;
  onstart: (() => void) | null;
  onresult: ((event: RecognitionEvent) => void) | null;
  onend: (() => void) | null;
  onerror: ((event: RecognitionError) => void) | null;
  start(): void;
  stop(): void;
  abort(): void;
}

type RecognitionConstructor = new () => BrowserRecognition;
type SpeechWindow = Window & { SpeechRecognition?: RecognitionConstructor; webkitSpeechRecognition?: RecognitionConstructor };

export function recognitionConstructor(): RecognitionConstructor | undefined {
  if (typeof window === 'undefined' || !window.isSecureContext) return undefined;
  const host = window as SpeechWindow;
  return host.SpeechRecognition ?? host.webkitSpeechRecognition;
}

export function supportsSpeechOutput(): boolean {
  return typeof window !== 'undefined' && typeof window.SpeechSynthesisUtterance === 'function'
    && typeof window.speechSynthesis?.speak === 'function'
    && typeof window.speechSynthesis?.cancel === 'function'
    && typeof window.speechSynthesis?.getVoices === 'function';
}

export function appendDictation(draft: string, transcript: string): string {
  const words = transcript.trim();
  if (!words) return draft;
  return draft + (draft && !draft.endsWith('\n') ? '\n' : '') + words;
}

export function recognitionErrorMessage(error: string): string {
  switch (error) {
    case 'not-allowed':
    case 'service-not-allowed':
      return 'マイクの利用が許可されていません。ブラウザの設定を確認するか、文字で入力してください。';
    case 'audio-capture':
      return 'マイクを確認できません。接続を確認するか、文字で入力してください。';
    case 'no-speech':
      return '声を聞き取れませんでした。入力済みの文字は残っています。もう一度試すか、文字で入力してください。';
    case 'network':
      return '音声認識サービスに接続できません。入力済みの文字を確認し、文字で続けてください。';
    case 'language-not-supported':
      return 'この環境では日本語の音声認識を利用できません。文字で入力してください。';
    default:
      return '音声入力を続けられませんでした。入力済みの文字は残っています。文字で続けられます。';
  }
}
