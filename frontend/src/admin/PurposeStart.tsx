import { useRef, useState, type FormEvent } from 'react';
import { ArrowRight, LoaderCircle, MessageCircle } from 'lucide-react';
import { api, type Survey } from '../api';
import { navigateTo, useUnsavedChanges } from '../navigation';
import { useStaffAccess } from './StaffAccess';
import './purpose.css';

type ReadySurvey = Survey & { setup?: { origin?: string; message?: string; warning?: string; notice?: string; activated_by?: string } };

export default function PurposeStart({ onCreated, generationEnabled, demoMode, surveys = [] }: { onCreated: (survey: Survey) => void; generationEnabled: boolean; demoMode: boolean; surveys?: Survey[] }) {
  const { account, staffOnly } = useStaffAccess();
  const [title, setTitle] = useState(''), [purpose, setPurpose] = useState(''), [reference, setReference] = useState('');
  const [facilityId, setFacilityId] = useState('');
  const [review, setReview] = useState(false), [parkThemes, setParkThemes] = useState(false);
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [ready, setReady] = useState<ReadySurvey | null>(null);
  const submission=useRef<{input:string;id:string}|null>(null);
  const facilities = new Map<string, string>();
  for (const survey of surveys) {
    const id = survey.facility_id || survey.id;
    if (!facilities.has(id)) facilities.set(id, survey.title);
  }
  useUnsavedChanges(!ready && (!!title.trim() || !!purpose.trim() || !!reference.trim() || !!facilityId || review || parkThemes || busy), busy ? '収集の準備中です。移動しても設定が保存される場合があります。移動しますか？' : '入力した目的は未保存です。破棄して移動しますか？');
  const start = async (event: FormEvent) => {
    event.preventDefault(); if (busy || !title.trim() || !purpose.trim()) return;
    setBusy(true); setError('');
    try {
      const input = {
        title: title.trim(), purpose: purpose.trim(), collection_targets: '', reference_material: reference.trim(),
        ...(facilityId ? { facility_id: facilityId } : {}),
        ...(review ? { review_before_activation: true } : {}),
        ...(parkThemes ? { theme_profile: 'legacy_park' } : {}),
      };
      const serialized=JSON.stringify(input);
      if(submission.current?.input!==serialized)submission.current={input:serialized,id:crypto.randomUUID()};
      const survey = await api<ReadySurvey>('/projects/start', 'POST', {...input,client_request_id:submission.current.id});
      setReady(survey); onCreated(survey);
    } catch (reason) { setError(reason instanceof Error ? reason.message : '準備できませんでした。入力は残しています。'); }
    finally { setBusy(false); }
  };
  if (ready && !ready.active_schema_id) return <section className="panel purpose-workspace purpose-ready" aria-label="収集設定の確認">
    <p className="purpose-status" role="status">収集設定の案を保存しました。</p>
    <h2>{ready.title}</h2><p>{ready.purpose}</p>
    {ready.setup?.notice && <p>{ready.setup.notice}</p>}
    <a className="button" href={`/admin/surveys?survey_id=${ready.id}`}>案を確認する<ArrowRight size={18}/></a>
  </section>;
  if (ready) return <section className="panel purpose-workspace purpose-ready" aria-label="収集の準備完了">
    <p className="purpose-status" role="status">{ready.setup?.origin === 'builtin_fallback' ? '汎用の聞き取り設定で収集できます。' : '収集の準備ができました。'}</p>
    <h2>{ready.title}</h2><p>{ready.purpose}</p>
    <div className="results-actions">{!staffOnly && <button className="button" onClick={() => navigateTo(`/visit/${ready.id}`)}><MessageCircle size={18}/>来訪者画面を開く<ArrowRight size={18}/></button>}<button className="button secondary" onClick={() => navigateTo(`/admin/results?survey_id=${ready.id}`)}>声のまとめを見る</button></div>
    <details><summary>収集設定</summary>{ready.setup?.origin === 'builtin_fallback' && <p>{ready.setup.notice || ready.setup.message || ready.setup.warning}</p>}<p>設定はシステムが有効にしました。</p><a className="text-button" href={`/admin/surveys?survey_id=${ready.id}`}>上級設定で調整する</a>
      {account?.role === 'admin' && <a className="text-button" href={`/admin/topic-display?survey_id=${ready.id}`}>分類とアイコンを見る</a>}
    </details>
  </section>;
  return <section className="panel purpose-workspace purpose-start" aria-label="新しい調査の準備">
    <form onSubmit={start}>
      <fieldset disabled={busy || !generationEnabled}>
        <label>声を集める場所<input aria-label="声を集める場所・調査名" value={title} onChange={e => setTitle(e.target.value)} maxLength={160} required placeholder="例　岬の観光施設" /></label>
        <label>知りたいこと<textarea aria-label="知りたいこと・調査目的" value={purpose} onChange={e => setPurpose(e.target.value)} maxLength={4000} required rows={4} placeholder="例　案内表示や休憩場所で、不便だった点を知りたい。" /></label>
        <details className="purpose-options"><summary>質問票・施設資料を引き継ぐ（任意）</summary>
          <label>参考にする質問・分類<textarea aria-label="参考質問票" value={reference} onChange={e => setReference(e.target.value)} maxLength={12000} rows={4} placeholder="質問文を貼り付けてください。" /></label>
          <p>質問票は聞き取りの参考として使い、回答には集計しません。</p>
          <div className="purpose-checks">
            <label><input type="checkbox" checked={review} onChange={e => setReview(e.target.checked)}/>設定案を確認してから収集を始める</label>
            <label><input type="checkbox" checked={parkThemes} onChange={e => setParkThemes(e.target.checked)}/>公園向けの既存の話題分類を使う</label>
          </div>
          {!account && facilities.size > 0 && <label>施設案内を共有する調査<select aria-label="施設案内を共有する調査" value={facilityId} onChange={e => setFacilityId(e.target.value)}><option value="">新しい施設として始める</option>{[...facilities].map(([id, name]) => <option key={id} value={id}>{name}</option>)}</select></label>}
        </details>
        <div className="purpose-submit">
          {generationEnabled && <p>{demoMode ? '架空の内容を入力してください。' : '目的と参考資料はAIの接続先へ送られます。個人情報や機密資料は入力しないでください。'}</p>}
          <button className="button" disabled={!title.trim() || !purpose.trim()}>{busy ? <LoaderCircle className="spin" size={18}/> : <ArrowRight size={18}/>}{review ? '設定案を作る' : 'この目的で収集を始める'}</button>
        </div>
      </fieldset>
    </form>
    {!generationEnabled && <p className="knowledge-caution" role="status">生成が停止中です。新しい調査を準備するには、端末設定で接続状況を確認してください。</p>}
    {busy && <p role="status">聞き取りと整理の準備をしています…</p>}{error && <p className="results-error" role="alert">{error}</p>}
  </section>;
}
