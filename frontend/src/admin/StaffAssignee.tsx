import { useEffect, useState } from 'react';
import { api } from '../api';
import { useStaffAccess } from './StaffAccess';

interface Assignee { id: string; display_name: string }

export default function StaffAssignee({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  const { account, canEdit } = useStaffAccess();
  const [people, setPeople] = useState<Assignee[] | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!account || !canEdit) return;
    const controller = new AbortController();
    let current = true;
    void api<Assignee[]>('/staff/directory', 'GET', undefined, controller.signal)
      .then(items => { if (current) setPeople(items); })
      .catch(() => { if (current) setFailed(true); });
    return () => { current = false; controller.abort(); };
  }, [account?.id, account?.facility_id, canEdit]);

  if (!account || !canEdit) return null;
  return <label>担当職員<select value={value} disabled={!people} onChange={event => onChange(event.target.value)}>
    <option value="">{failed ? '候補を読み込めませんでした' : '担当者を選ぶ'}</option>
    {value && !people?.some(person => person.id === value) && <option value={value}>現在の担当を維持</option>}
    {people?.map(person => <option key={person.id} value={person.id}>{person.display_name}</option>)}
  </select></label>;
}
