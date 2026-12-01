import { useEffect, useRef, useState, type FormEvent } from "react";
import { ExternalLink, LoaderCircle, Pencil, RotateCcw, Save, Square, Volume2, X } from "lucide-react";
import { ApiResponseError, api, dateLabel, type Survey } from "../api";
import { useUnsavedChanges } from "../navigation";
import { DEFAULT_VOICE_TUNING, speechStatus, VoicevoxQueue, type VoiceOption, type VoiceTuning } from "../voice/localSpeech";
import { StaffToolButton } from "./StaffToolButton";
import { useStaffAccess } from "./StaffAccess";
import "./facility-guide.css";

interface Character {
  id: string;
  display_name: string;
  character_description: string;
  personality: string[];
  speech_style: string;
  acknowledgements: { received: string[]; declined: string[] };
  fictional_backstory: string;
  fictional_memories: string[];
  opening_text: string | null;
}
interface Presentation {
  voice_mode: "device" | "browser" | "voicevox";
  speaker_id: number | null;
  voice_tuning?: VoiceTuning;
  background: "coastal" | "neutral";
  vrm_mode: "device" | "guide" | "asset";
  asset_id: string | null;
}
interface DialogueSettings {
  model: string;
  reasoning_effort: string;
}
type KnowledgeSearch = "hybrid" | "agentic";
interface Version {
  revision: number;
  profile: Character & { version: number };
  presentation: Presentation;
  dialogue_settings?: DialogueSettings | null;
  knowledge_search?: KnowledgeSearch | null;
  updated_at: string | null;
}
interface Guide extends Version {
  facility_name: string;
  assets: { id: string; label: string }[];
  dialogue_options?: { model: string; label: string; reasoning_efforts: string[] }[];
  knowledge_search_default?: KnowledgeSearch | null;
}
interface Draft {
  id: string;
  displayName: string;
  description: string;
  personality: string;
  speechStyle: string;
  received: string;
  declined: string;
  backstory: string;
  memories: string;
  openingText: string;
  presentation: DraftPresentation;
  dialogueSettings: DialogueSettings | null;
  knowledgeSearch: KnowledgeSearch | null;
}

type DraftPresentation = Presentation & { voice_tuning: VoiceTuning };
type EditableSection = "character" | "presentation";

const endpoint = "/staff/visitor-guide";
const pictureLabel: Record<Presentation["vrm_mode"], string> = {
  device: "端末設定に従う", guide: "標準ガイド", asset: "登録済みVRM",
};
const voiceLabel: Record<Presentation["voice_mode"], string> = {
  device: "端末設定に従う", browser: "ブラウザ読み上げ", voicevox: "VOICEVOX",
};
const backgrounds: Record<Presentation["background"], string> = { coastal: "海辺の案内所", neutral: "無地" };
const reasoningLabel: Record<string, string> = { none: "なし", low: "低", medium: "中", high: "高" };
const searchLabels: Record<KnowledgeSearch, string> = { hybrid: "Hybrid RAG", agentic: "Agentic RAG" };

function toDraft({ profile, presentation, dialogue_settings, knowledge_search }: Version): Draft {
  return {
    id: profile.id, displayName: profile.display_name, description: profile.character_description,
    personality: profile.personality.join("\n"), speechStyle: profile.speech_style,
    received: profile.acknowledgements.received.join("\n"), declined: profile.acknowledgements.declined.join("\n"),
    backstory: profile.fictional_backstory, memories: profile.fictional_memories.join("\n"),
    openingText: profile.opening_text ?? "",
    presentation: { ...presentation, voice_tuning: presentation.voice_tuning ?? DEFAULT_VOICE_TUNING },
    dialogueSettings: dialogue_settings ?? null,
    knowledgeSearch: knowledge_search ?? null,
  };
}

function lines(value: string) {
  return value.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
}

function validateLines(label: string, values: string[], maximum: number) {
  if (values.length > maximum || values.some(line => [...line].length > 100)) {
    throw new Error(label + "は" + maximum + "行まで、1行100字以内で入力してください。");
  }
  return values;
}

function profileFor(draft: Draft): Character {
  const personality = validateLines("性格", lines(draft.personality), 5);
  if (!personality.length) throw new Error("性格を1行以上入力してください。");
  const id = draft.id.trim();
  if (!/^[a-z0-9][a-z0-9_-]{0,63}$/.test(id)) throw new Error("案内役の識別子は半角英小文字・数字・ハイフン・下線で入力してください。");
  const displayName = draft.displayName.trim();
  const description = draft.description.trim();
  const speechStyle = draft.speechStyle.trim();
  if (!displayName || !description || !speechStyle) throw new Error("名前、紹介、話し方を入力してください。");
  return {
    id,
    display_name: displayName,
    character_description: description,
    personality,
    speech_style: speechStyle,
    acknowledgements: {
      received: validateLines("聞き取ったときの相づち", lines(draft.received), 4),
      declined: validateLines("回答を断られたときの相づち", lines(draft.declined), 4),
    },
    fictional_backstory: draft.backstory.trim(),
    fictional_memories: validateLines("架空の思い出", lines(draft.memories), 5),
    opening_text: draft.openingText.trim() || null,
  };
}

function noticeFor(reason: unknown, fallback: string) {
  return reason instanceof Error ? reason.message : fallback;
}

const tuningFields: { field: keyof VoiceTuning; label: string; min: number; max: number; step: number }[] = [
  { field: "speed", label: "速さ", min: 0.8, max: 1.2, step: 0.05 },
  { field: "pitch", label: "高さ", min: -0.1, max: 0.1, step: 0.01 },
  { field: "intonation", label: "抑揚", min: 0.5, max: 1.5, step: 0.05 },
];

type PreviewState = "idle" | "preparing_speech" | "awaiting_speech" | "speaking" | "paused_speech";

function VoiceTuningControls({ speaker, available, tuning, onChange }: {
  speaker: number | null;
  available: boolean;
  tuning: VoiceTuning;
  onChange: (next: VoiceTuning) => void;
}) {
  const [preview, setPreview] = useState<PreviewState>("idle");
  const [error, setError] = useState("");
  const [queue] = useState(() => new VoicevoxQueue({ state: setPreview, playback: () => undefined }));
  useEffect(() => () => queue.stop(), [queue]);

  const canResume = preview === "awaiting_speech" || preview === "paused_speech";
  const playing = preview === "preparing_speech" || preview === "speaking";
  const isDefault = tuningFields.every(({ field }) => tuning[field] === DEFAULT_VOICE_TUNING[field]);

  function stopPreview() {
    queue.stop();
    setPreview("idle");
  }

  function updateTuning(next: VoiceTuning) {
    stopPreview();
    setError("");
    onChange(next);
  }

  async function playPreview() {
    if (playing) {
      stopPreview();
      return;
    }
    if (speaker === null || !available) return;
    setError("");
    if (canResume) {
      queue.resume();
      return;
    }
    try {
      await queue.speak("こんにちは、今日はあなたのお話を聞かせてください。", speaker, tuning);
    } catch (reason) {
      setError(noticeFor(reason, "試聴できませんでした。もう一度試してください。"));
    }
  }

  return <details className="facility-guide-details facility-guide-voice-tuning"
    onToggle={event => { if (!event.currentTarget.open) stopPreview(); }}>
    <summary>声の調整</summary>
    <div className="facility-guide-tuning-controls">
      {tuningFields.map(({ field, label, min, max, step }) => {
        const value = tuning[field];
        const amount = value.toFixed(2);
        const text = field === "pitch" ? (value > 0 ? "+" : "") + amount : "×" + amount;
        const spokenText = field === "pitch" ? text : amount + "倍";
        return <label key={field} className="facility-guide-tuning-slider">
          <span>{label}</span>
          <input type="range" min={min} max={max} step={step} value={value} aria-valuetext={spokenText}
            onChange={event => updateTuning({ ...tuning, [field]: event.currentTarget.valueAsNumber })} />
          <span className="facility-guide-tuning-value" aria-hidden="true">{text}</span>
        </label>;
      })}
      <div className="facility-guide-tuning-actions">
        <StaffToolButton label={playing ? "試聴を止める" : canResume ? "試聴を再開" : "試聴"}
          icon={playing ? Square : Volume2} data-active={playing}
          disabled={!playing && (speaker === null || !available)} onClick={() => void playPreview()} />
        <StaffToolButton label="リセット" icon={RotateCcw} disabled={isDefault}
          onClick={() => updateTuning(DEFAULT_VOICE_TUNING)} />
      </div>
      {error && <p className="staff-access-error" role="alert">{error}</p>}
    </div>
  </details>;
}

export default function FacilityGuide({ surveys, selectedSurveyId }: { surveys: Survey[]; selectedSurveyId: string }) {
  const { staffOnly } = useStaffAccess();
  const [guide, setGuide] = useState<Guide | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [editing, setEditing] = useState<EditableSection[]>([]);
  const [versions, setVersions] = useState<Version[]>([]);
  const [selectedVersion, setSelectedVersion] = useState<number | null>(null);
  const [voices, setVoices] = useState<VoiceOption[]>([]);
  const [voiceState, setVoiceState] = useState<"idle" | "loading" | "ready" | "unavailable">("idle");
  const [voiceReload, setVoiceReload] = useState(0);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useState("");
  const [historyReload, setHistoryReload] = useState(0);
  const [loading, setLoading] = useState(true);
  const [refresh, setRefresh] = useState(0);
  const [saving, setSaving] = useState(false);
  const savingRef = useRef(false);
  const savedNotice = useRef<HTMLParagraphElement>(null);
  const [conflict, setConflict] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const activeSurveys = surveys.filter(survey => survey.active_schema_id);
  const previewSurvey = activeSurveys.find(survey => survey.id === selectedSurveyId) ?? activeSurveys[0];
  const dirty = !!guide && !!draft && JSON.stringify(toDraft(guide)) !== JSON.stringify(draft);
  const confirmDiscard = useUnsavedChanges(dirty || saving, saving ? "設定を保存中です。移動しますか？" : "未保存の案内役設定を破棄しますか？");
  const draftVoice = draft?.presentation.voice_mode;
  const editingCharacter = editing.includes("character");
  const editingPresentation = editing.includes("presentation");

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    void api<Guide>(endpoint, "GET", undefined, controller.signal).then(result => {
      if (controller.signal.aborted) return;
      setGuide(result);
      setDraft(toDraft(result));
      setEditing([]);
      setConflict(false);
    }).catch(reason => {
      if (!controller.signal.aborted) setError(noticeFor(reason, "案内役の設定を読み込めませんでした。"));
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [refresh]);

  useEffect(() => {
    if (draftVoice !== "voicevox") return;
    const controller = new AbortController();
    setVoiceState("loading");
    void speechStatus(controller.signal).then(result => {
      if (controller.signal.aborted) return;
      setVoices(result.voicevox.voices);
      setVoiceState(result.voicevox.available ? "ready" : "unavailable");
    }).catch(() => {
      if (!controller.signal.aborted) setVoiceState("unavailable");
    });
    return () => controller.abort();
  }, [draftVoice, voiceReload]);

  useEffect(() => {
    if (!historyOpen) return;
    const controller = new AbortController();
    setHistoryLoading(true);
    setHistoryError("");
    void api<{ versions: Version[] }>(endpoint + "/versions", "GET", undefined, controller.signal).then(result => {
      if (!controller.signal.aborted) setVersions(result.versions);
    }).catch(reason => {
      if (!controller.signal.aborted) setHistoryError(noticeFor(reason, "保存した版を読み込めませんでした。"));
    }).finally(() => {
      if (!controller.signal.aborted) setHistoryLoading(false);
    });
    return () => controller.abort();
  }, [guide?.revision, historyOpen, historyReload]);

  const previous = versions.find(version => version.revision === selectedVersion);
  const setField = (field: Exclude<keyof Draft, "presentation" | "dialogueSettings" | "knowledgeSearch">, value: string) => {
    setDraft(current => current && { ...current, [field]: value });
    setNotice("");
  };
  const setPresentation = (value: Partial<DraftPresentation>) => {
    setDraft(current => current && { ...current, presentation: { ...current.presentation, ...value } });
    setNotice("");
  };
  function setDialogueSettings(dialogueSettings: DialogueSettings | null) {
    setDraft(current => current && { ...current, dialogueSettings });
    setNotice("");
  }
  function selectDialogueModel(model: string) {
    const option = guide?.dialogue_options?.find(item => item.model === model);
    const previous = draft?.dialogueSettings?.reasoning_effort;
    setDialogueSettings(option ? { model, reasoning_effort: previous && option.reasoning_efforts.includes(previous)
      ? previous : "low" } : null);
  }
  function toggleEditing(section: EditableSection) {
    setEditing(sections => sections.includes(section)
      ? sections.filter(current => current !== section)
      : [...sections, section]);
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!guide || !draft || !dirty || savingRef.current || conflict) return;
    setError("");
    setNotice("");
    try {
      const profile = profileFor(draft);
      const supportedVoice = draft.presentation.voice_mode !== "voicevox"
        || draft.presentation.speaker_id !== null && (voiceState !== "ready" || voices.some(voice => voice.id === draft.presentation.speaker_id));
      if (!supportedVoice) throw new Error("利用するVOICEVOXの声を選んでください。");
      if (draft.presentation.vrm_mode === "asset" && !guide.assets.some(asset => asset.id === draft.presentation.asset_id)) {
        throw new Error("登録済みのVRMを選んでください。");
      }
      savingRef.current = true;
      setSaving(true);
      const saved = await api<Guide>(endpoint, "PUT", {
        expected_revision: guide.revision, profile, presentation: draft.presentation,
        ...(guide.dialogue_options?.length || (guide.dialogue_settings && !draft.dialogueSettings)
          ? { dialogue_settings: draft.dialogueSettings } : {}),
        ...(guide.knowledge_search_default || (guide.knowledge_search && !draft.knowledgeSearch)
          ? { knowledge_search: draft.knowledgeSearch } : {}),
      });
      setGuide(saved);
      setDraft(toDraft(saved));
      setEditing([]);
      setNotice(saved.revision === guide.revision
        ? "保存済みの設定と同じ内容です。"
        : "版 " + saved.revision + " を保存しました。次に始まる会話から反映されます。");
      requestAnimationFrame(() => savedNotice.current?.focus());
    } catch (reason) {
      if (reason instanceof ApiResponseError && reason.status === 409) {
        setConflict(true);
        setError("別の管理者が先に設定を保存しました。入力は画面に残しています。");
      } else {
        setError(noticeFor(reason, "設定を保存できませんでした。"));
      }
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  }

  function reloadLatest() {
    if (!confirmDiscard()) return;
    setNotice("");
    setSelectedVersion(null);
    setRefresh(value => value + 1);
  }

  if (loading) return <p className="facility-guide-status" role="status"><LoaderCircle size={17} className="spin" aria-hidden="true" />案内役の設定を読み込み中</p>;
  if (!guide || !draft) return <div className="facility-guide-status">
    <p role="alert" className="staff-access-error">{error || "案内役の設定が見つかりませんでした。"}</p>
    <button type="button" className="button secondary" onClick={reloadLatest}>再読み込み</button>
  </div>;
  const presentation = draft.presentation;
  const dialogueSettings = draft.dialogueSettings;
  const dialogueOptions = guide.dialogue_options ?? [];
  const dialogueModel = dialogueOptions.find(option => option.model === dialogueSettings?.model);
  const searchDefault = guide.knowledge_search_default;
  const selectedVoice = voices.find(voice => voice.id === presentation.speaker_id);
  const selectedAsset = guide.assets.find(asset => asset.id === presentation.asset_id);

  return <section className="facility-guide" aria-label="施設の案内役">
    <header className="facility-guide-head">
      <p className="facility-guide-revision">{guide.revision ? "版 " + guide.revision : "標準設定"}</p>
      {!staffOnly && previewSurvey && <a className="button secondary" href={"/visit/" + encodeURIComponent(previewSurvey.id)}
        target="_blank" rel="noopener noreferrer"><ExternalLink size={17} aria-hidden="true" />来訪者画面で確認</a>}
    </header>

    <form onSubmit={event => void save(event)}>
      <fieldset disabled={saving}>
        <div className="facility-guide-main">
          <section className="facility-guide-section" aria-labelledby="guide-character-heading">
            <div className="facility-guide-section-heading">
              <h2 id="guide-character-heading">案内役の基本設定</h2>
              <StaffToolButton label={editingCharacter ? "閉じる" : "編集"} icon={editingCharacter ? X : Pencil}
                aria-label={editingCharacter ? "基本設定の編集欄を閉じる" : "基本設定を編集"}
                aria-expanded={editingCharacter} aria-controls="facility-guide-character"
                onClick={() => toggleEditing("character")} />
            </div>
            <div id="facility-guide-character">
              {editingCharacter ? <div className="facility-guide-fields">
                <label>案内役の名前
                  <input required maxLength={60} value={draft.displayName} onChange={e => setField("displayName", e.target.value)} />
                </label>
                <label>最初のあいさつ <span className="facility-guide-muted">任意</span>
                  <textarea maxLength={500} rows={2} value={draft.openingText} placeholder="空欄なら調査のあいさつを使う" onChange={e => setField("openingText", e.target.value)} />
                </label>
                <label>案内役の紹介
                  <textarea required maxLength={150} rows={2} value={draft.description} onChange={e => setField("description", e.target.value)} />
                </label>
                <label>性格 <span className="facility-guide-muted">1行に1項目・5行まで</span>
                  <textarea required maxLength={504} rows={3} value={draft.personality} onChange={e => setField("personality", e.target.value)} />
                </label>
                <label>話し方
                  <textarea required maxLength={300} rows={3} value={draft.speechStyle} onChange={e => setField("speechStyle", e.target.value)} />
                </label>
              </div> : <dl className="facility-guide-values">
                <div><dt>案内役の名前</dt><dd>{draft.displayName || "未入力"}</dd></div>
                <div><dt>最初のあいさつ</dt><dd>{draft.openingText.trim() || "調査の設定に従う"}</dd></div>
                <div><dt>案内役の紹介</dt><dd>{draft.description || "未入力"}</dd></div>
                <div><dt>性格</dt><dd>{lines(draft.personality).join("・") || "未入力"}</dd></div>
                <div><dt>話し方</dt><dd>{draft.speechStyle || "未入力"}</dd></div>
              </dl>}
            </div>
          </section>

          <section className="facility-guide-section" aria-labelledby="guide-presentation-heading">
            <div className="facility-guide-section-heading">
              <h2 id="guide-presentation-heading">声と見た目</h2>
              <StaffToolButton label={editingPresentation ? "閉じる" : "編集"} icon={editingPresentation ? X : Pencil}
                aria-label={editingPresentation ? "声と見た目の編集欄を閉じる" : "声と見た目を編集"}
                aria-expanded={editingPresentation} aria-controls="facility-guide-presentation"
                onClick={() => toggleEditing("presentation")} />
            </div>
            <div id="facility-guide-presentation">
              {editingPresentation ? <div className="facility-guide-fields">
                <label>読み上げ
                  <select value={presentation.voice_mode} onChange={e => setPresentation({ voice_mode: e.target.value as Presentation["voice_mode"], speaker_id: null })}>
                    {Object.entries(voiceLabel).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
                  </select>
                </label>
                {presentation.voice_mode === "voicevox" && <div className="facility-guide-control">
                  <label>VOICEVOXの声
                    <select required value={presentation.speaker_id ?? ""} onChange={e => setPresentation({ speaker_id: e.target.value === "" ? null : Number(e.target.value) })}>
                      <option value="">声を選ぶ</option>
                      {presentation.speaker_id !== null && !selectedVoice && <option value={presentation.speaker_id}>登録済みの声 ({presentation.speaker_id})</option>}
                      {voices.map(voice => <option key={voice.id} value={voice.id}>{voice.name}／{voice.style}</option>)}
                    </select>
                  </label>
                  {voiceState === "loading" && <p role="status">利用できる声を読み込み中</p>}
                  {voiceState === "unavailable" && <p>VOICEVOXに接続できません。<button type="button" className="text-button" onClick={() => setVoiceReload(value => value + 1)}>再確認</button></p>}
                  <VoiceTuningControls key={presentation.speaker_id} speaker={presentation.speaker_id}
                    available={voiceState === "ready" && !!selectedVoice} tuning={presentation.voice_tuning}
                    onChange={voice_tuning => setPresentation({ voice_tuning })} />
                </div>}
                <label>背景
                  <select value={presentation.background} onChange={e => setPresentation({ background: e.target.value as Presentation["background"] })}>
                    {Object.entries(backgrounds).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
                  </select>
                </label>
                <label>案内役の表示
                  <select value={presentation.vrm_mode} onChange={e => setPresentation({ vrm_mode: e.target.value as Presentation["vrm_mode"], asset_id: null })}>
                    {Object.entries(pictureLabel).map(([key, label]) => <option key={key} value={key} disabled={key === "asset" && !guide.assets.length}>{label}</option>)}
                  </select>
                </label>
                {presentation.vrm_mode === "asset" && <label>VRMモデル
                  <select required value={presentation.asset_id ?? ""} onChange={e => setPresentation({ asset_id: e.target.value || null })}>
                    <option value="">モデルを選ぶ</option>
                    {presentation.asset_id && !selectedAsset && <option value={presentation.asset_id}>現在利用できないモデル</option>}
                    {guide.assets.map(asset => <option key={asset.id} value={asset.id}>{asset.label}</option>)}
                  </select>
                </label>}
                {!guide.assets.length && <p className="facility-guide-muted">この施設で使える登録済みVRMはありません。</p>}
              </div> : <dl className="facility-guide-values">
                <div><dt>読み上げ</dt><dd>{voiceLabel[presentation.voice_mode]}</dd></div>
                {presentation.voice_mode === "voicevox" && <div><dt>VOICEVOXの声</dt><dd>{selectedVoice
                  ? selectedVoice.name + "／" + selectedVoice.style
                  : presentation.speaker_id === null ? "未選択" : "登録済みの声 (" + presentation.speaker_id + ")"}</dd></div>}
                <div><dt>背景</dt><dd>{backgrounds[presentation.background]}</dd></div>
                <div><dt>案内役の表示</dt><dd>{pictureLabel[presentation.vrm_mode]}</dd></div>
                {presentation.vrm_mode === "asset" && <div><dt>VRMモデル</dt><dd>{selectedAsset?.label
                  ?? (presentation.asset_id ? "現在利用できないモデル" : "未選択")}</dd></div>}
              </dl>}
            </div>
          </section>
        </div>

        <section className="facility-guide-advanced" aria-labelledby="guide-advanced-heading">
          <h2 id="guide-advanced-heading">詳細設定</h2>
          {(dialogueOptions.length > 0 || guide.dialogue_settings != null || searchDefault || guide.knowledge_search != null)
          && <details className="facility-guide-details">
            <summary>対話AI</summary>
            <div className="facility-guide-columns">
              {(dialogueOptions.length > 0 || guide.dialogue_settings != null) && <label>対話モデル
                <select value={dialogueSettings?.model ?? ""} onChange={e => selectDialogueModel(e.target.value)}>
                  <option value="">起動設定に従う</option>
                  {dialogueOptions.map(option => <option key={option.model} value={option.model}>{option.label}</option>)}
                  {dialogueSettings && !dialogueModel && <option value={dialogueSettings.model} disabled>以前の設定</option>}
                </select>
              </label>}
              {dialogueModel && dialogueSettings && <label>推論強度
                <select value={dialogueSettings.reasoning_effort}
                  onChange={e => setDialogueSettings({ ...dialogueSettings, reasoning_effort: e.target.value })}>
                  {dialogueModel.reasoning_efforts.map(effort => <option key={effort} value={effort}>{reasoningLabel[effort]}</option>)}
                </select>
              </label>}
              {(searchDefault || guide.knowledge_search != null) && <label>検索方式
                <select aria-label="検索方式" value={draft.knowledgeSearch ?? ""} onChange={event => {
                  const value = (event.target.value || null) as KnowledgeSearch | null;
                  setDraft(current => current && { ...current, knowledgeSearch: value });
                  setNotice("");
                }}>
                  <option value="">{searchDefault ? `起動設定に従う（${searchLabels[searchDefault]}）` : "起動設定に従う"}</option>
                  {searchDefault ? Object.entries(searchLabels).map(([value, label]) =>
                    <option key={value} value={value}>{label}</option>)
                    : draft.knowledgeSearch && <option value={draft.knowledgeSearch} disabled>以前の設定</option>}
                </select>
              </label>}
            </div>
            <p className="facility-guide-muted">{dialogueOptions.length || searchDefault
              ? "次に始まる会話から反映されます。" : "この起動ではサーバーの設定が使われます。"}</p>
          </details>}
          <details className="facility-guide-details">
            <summary>相づちと架空の設定</summary>
            <p>架空の来歴と思い出は会話用です。施設の事実は「資料」で管理します。</p>
            <div className="facility-guide-columns">
              <label>聞き取ったときの相づち <span className="facility-guide-muted">1行に1項目・4行まで</span>
                <textarea maxLength={403} rows={3} value={draft.received} onChange={e => setField("received", e.target.value)} />
              </label>
              <label>回答を断られたときの相づち <span className="facility-guide-muted">1行に1項目・4行まで</span>
                <textarea maxLength={403} rows={3} value={draft.declined} onChange={e => setField("declined", e.target.value)} />
              </label>
              <label>架空の来歴
                <textarea maxLength={240} rows={3} value={draft.backstory} onChange={e => setField("backstory", e.target.value)} />
              </label>
              <label>架空の思い出 <span className="facility-guide-muted">1行に1項目・5行まで</span>
                <textarea maxLength={504} rows={3} value={draft.memories} onChange={e => setField("memories", e.target.value)} />
              </label>
            </div>
          </details>
          <details className="facility-guide-details">
            <summary>案内役の識別子</summary>
            <label>識別子 <span className="facility-guide-muted">半角英小文字・数字・ハイフン・下線</span>
              <input maxLength={64} spellCheck={false} autoComplete="off"
                value={draft.id} onChange={e => setField("id", e.target.value)} />
            </label>
          </details>
          <details className="facility-guide-details" onToggle={event => setHistoryOpen(event.currentTarget.open)}>
            <summary>保存した版</summary>
            {historyLoading && <p role="status">保存した版を読み込み中</p>}
            {historyError && <div><p role="alert">{historyError}</p><button type="button" className="text-button" onClick={() => setHistoryReload(value => value + 1)}>再読み込み</button></div>}
            {!historyLoading && !historyError && !versions.length && <p>保存した版はまだありません。</p>}
            {versions.length > 0 && <div className="facility-guide-version">
              <label>表示する版
                <select value={selectedVersion ?? ""} onChange={e => setSelectedVersion(e.target.value ? Number(e.target.value) : null)}>
                  <option value="">版を選ぶ</option>
                  {versions.map(version => <option key={version.revision} value={version.revision}>
                    {version.revision} · {version.profile.display_name}{version.updated_at ? " · " + dateLabel(version.updated_at) : ""}
                  </option>)}
                </select>
              </label>
              {previous && <div>
                <p>{previous.profile.display_name} · {voiceLabel[previous.presentation.voice_mode]} · {backgrounds[previous.presentation.background]}</p>
                <button type="button" className="button secondary" disabled={saving || conflict || previous.revision === guide.revision} onClick={() => {
                  if (confirmDiscard()) {
                    setDraft(toDraft(previous));
                    setEditing([]);
                    setError("");
                    setNotice("版 " + previous.revision + " の内容を読み込みました。設定を保存すると新しい版になります。");
                  }
                }}>この版で編集</button>
              </div>}
            </div>}
          </details>
        </section>
      </fieldset>
      {(dirty || saving || editing.length > 0 || error) && <footer className="facility-guide-actions">
        {error && <p className="staff-access-error" role="alert">{error}</p>}
        {dirty && <p className="facility-guide-muted">未保存の変更があります。来訪者画面では保存済みの設定を表示します。</p>}
        <button type="submit" className="button" disabled={!dirty || conflict || saving}>
          {saving ? <LoaderCircle size={17} className="spin" aria-hidden="true" /> : <Save size={17} aria-hidden="true" />}設定を保存
        </button>
        {conflict ? <button type="button" className="button secondary" onClick={reloadLatest}>最新の設定を開く</button>
          : dirty && <button type="button" className="text-button" disabled={saving} onClick={() => {
            if (confirmDiscard()) { setDraft(toDraft(guide)); setEditing([]); setError(""); setNotice(""); }
          }}>変更を取り消す</button>}
      </footer>}
      {notice && <p className="staff-access-notice" role="status" tabIndex={-1} ref={savedNotice}>{notice}</p>}
    </form>
  </section>;
}
