import { useEffect, useState } from 'react';
import { api, ApiResponseError } from '../api';
import { useStaffAccess } from './StaffAccess';

interface Publication {
  survey_id: string;
  listed: boolean;
  revision: number;
}

export default function VisitorPublication({ surveyId }: { surveyId: string }) {
  const { account, canManage } = useStaffAccess();
  if (!account || !canManage) return null;
  return <PublicationForm key={surveyId} surveyId={surveyId} />;
}

function PublicationForm({ surveyId }: { surveyId: string }) {
  const endpoint = '/staff/visitor-discovery/' + encodeURIComponent(surveyId);
  const [publication, setPublication] = useState<Publication>();
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const [loadAttempt, setLoadAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    void api<Publication>(endpoint, 'GET', undefined, controller.signal)
      .then(value => { if (!controller.signal.aborted) setPublication(value); })
      .catch(reason => { if (!controller.signal.aborted) setError(reason.message); });
    return () => controller.abort();
  }, [endpoint, loadAttempt]);

  async function togglePublication() {
    if (!publication || saving) return;
    setSaving(true);
    setError('');
    try {
      const value = await api<Publication>(endpoint, 'PUT', {
        listed: !publication.listed,
        expected_revision: publication.revision,
      });
      setPublication(value);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '掲載設定を変更できませんでした。');
      if (reason instanceof ApiResponseError && reason.status === 409) setPublication(undefined);
    } finally {
      setSaving(false);
    }
  }

  return <details className="survey-publication" id="visitor-publication"
    open={window.location.hash === '#visitor-publication' || undefined}>
    <summary>来訪者向け一覧
      <span className="survey-publication-state" role="status">{publication ? (publication.listed ? '掲載中' : '非掲載') : error ? '確認できません' : '読み込み中'}</span>
    </summary>
    <div className="survey-publication-body">
      <p>一覧には調査名と案内役が表示されます。掲載を外したあとも、来訪者用URLから参加できます。</p>
      {error && <p className="staff-access-error" role="alert">{error}</p>}
      {publication
        ? <button type="button" className="button secondary" disabled={saving} onClick={() => void togglePublication()}>
          {saving ? '保存中' : publication.listed ? '掲載を外す' : '一覧に掲載する'}
        </button>
        : error && <button type="button" className="button secondary" onClick={() => {
          setError('');
          setLoadAttempt(previous => previous + 1);
        }}>掲載設定を読み直す</button>}
    </div>
  </details>;
}
