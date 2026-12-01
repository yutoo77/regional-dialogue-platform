import { useEffect, useRef, useState, type FormEvent } from 'react';
import { LoaderCircle, Pencil, Plus, X } from 'lucide-react';
import { api } from '../api';
import { useUnsavedChanges } from '../navigation';
import { staffRoleLabel, useStaffAccess, type StaffRole } from './StaffAccess';
import { StaffToolButton } from './StaffToolButton';

interface Member {
  id: string;
  username: string;
  display_name: string;
  role: StaffRole;
  active: boolean;
  facility_id: string;
}

const roles: StaffRole[] = ['viewer', 'editor', 'admin'];
const emptyAccount = { username: '', display_name: '', password: '', role: 'viewer' as StaffRole };

export default function StaffAccounts() {
  const { account } = useStaffAccess();
  const [members, setMembers] = useState<Member[]>([]);
  const [adding, setAdding] = useState(false);
  const [editingMember, setEditingMember] = useState('');
  const [draft, setDraft] = useState(emptyAccount);
  const [changes, setChanges] = useState<Record<string, StaffRole>>({});
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState('');
  const [loading, setLoading] = useState(true);
  const [revision, setRevision] = useState(0);
  const request = useRef(false);
  const editButton = useRef<HTMLButtonElement>(null);
  const unsavedRole = members.some(member => changes[member.id] && changes[member.id] !== member.role);
  const accountDraft = adding && (!!draft.display_name.trim() || !!draft.username.trim() || !!draft.password || draft.role !== emptyAccount.role);
  useUnsavedChanges(!!busy || unsavedRole || accountDraft,
    busy ? '保存中です。画面を移動しますか？' : '職員と権限の未保存の変更を破棄しますか？');

  useEffect(() => {
    const controller = new AbortController();
    let current = true;
    setLoading(true);
    setError('');
    void api<Member[]>('/staff/accounts', 'GET', undefined, controller.signal)
      .then(result => { if (current) setMembers(result); })
      .catch(reason => { if (current) setError(reason.message); })
      .finally(() => { if (current) setLoading(false); });
    return () => { current = false; controller.abort(); };
  }, [revision]);

  async function updateAccount(target: Member, change: { role?: StaffRole; active?: boolean }) {
    if (request.current) return;
    request.current = true;
    setBusy(target.id);
    setError('');
    setNotice('');
    try {
      const next = await api<Member>('/staff/accounts/' + encodeURIComponent(target.id), 'PATCH', change);
      setMembers(values => values.map(item => item.id === next.id ? next : item));
      setChanges(values => {
        const remaining = { ...values };
        delete remaining[next.id];
        return remaining;
      });
      setNotice(`${next.display_name}の設定を保存しました。`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '設定を保存できませんでした。');
    } finally {
      request.current = false;
      setBusy('');
    }
  }

  async function addAccount(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (request.current) return;
    request.current = true;
    setBusy('new');
    setError('');
    setNotice('');
    try {
      const next = await api<Member>('/staff/accounts', 'POST', {
        ...draft, username: draft.username.trim(), display_name: draft.display_name.trim(),
      });
      setMembers(values => [...values, next]);
      setDraft(emptyAccount);
      setAdding(false);
      setNotice(`${next.display_name}を追加しました。`);
    } catch (reason) {
      setDraft(current => ({ ...current, password: '' }));
      setError(reason instanceof Error ? reason.message : '職員を追加できませんでした。');
    } finally {
      request.current = false;
      setBusy('');
    }
  }

  return <section className="staff-accounts" aria-label="職員と権限">
    {!adding && <div className="staff-account-add"><button type="button" className="button" onClick={() => setAdding(true)}><Plus size={17} aria-hidden="true" />職員を追加</button></div>}
    {notice && <p role="status" className="staff-access-notice">{notice}</p>}
    {error && <div role="alert" className="staff-access-error">{error}
      {!adding && <button type="button" className="text-button" onClick={() => setRevision(value => value + 1)}>一覧を更新</button>}
    </div>}
    {adding && <form className="panel staff-account-form" onSubmit={addAccount}>
      <h2>新しい職員</h2>
      <fieldset disabled={!!busy}>
        <label>表示名<input required maxLength={120} value={draft.display_name} onChange={event => setDraft({ ...draft, display_name: event.target.value })} /></label>
        <label>ユーザー名<input required minLength={3} maxLength={64} pattern="[A-Za-z0-9._\-]+" title="英数字と . _ - を使い、3文字以上で入力してください" autoComplete="off" value={draft.username} onChange={event => setDraft({ ...draft, username: event.target.value })} /></label>
        <label>パスワード<input required minLength={12} maxLength={128} type="password" autoComplete="new-password" value={draft.password} onChange={event => setDraft({ ...draft, password: event.target.value })} /><small>12文字以上</small></label>
        <label>権限<select value={draft.role} onChange={event => setDraft({ ...draft, role: event.target.value as StaffRole })}>{roles.map(role => <option key={role} value={role}>{staffRoleLabel[role]}</option>)}</select></label>
        <div className="staff-account-actions">
          <button type="submit" className="button">職員を追加</button>
          <button type="button" className="button secondary" onClick={() => { setAdding(false); setDraft(emptyAccount); }}>取消</button>
        </div>
      </fieldset>
    </form>}
    {loading ? <p role="status"><LoaderCircle className="spin" size={17} aria-hidden="true" />職員を読み込み中</p> : <ul className="panel staff-account-list">
      {members.map(member => {
        const selectedRole = changes[member.id] ?? member.role;
        const own = account?.id === member.id;
        const editing = editingMember === member.id;
        const panelId = `staff-account-edit-${member.id}`;
        return <li key={member.id} onKeyDown={event => {
          if (event.key === 'Escape' && editing && !busy) {
            event.stopPropagation();
            setEditingMember('');
            editButton.current?.focus();
          }
        }}>
          <div className="staff-account-line">
            <div className="staff-account-name">
              <strong>{member.display_name}{own && '（自分）'}</strong>
              <span>{member.username}
                {!member.active && <span className="staff-account-status"> · 停止中</span>}
                {selectedRole !== member.role && <span className="staff-account-status"> · 未保存</span>}
              </span>
            </div>
            <div className="staff-account-role">
              <span>{staffRoleLabel[member.role]}</span>
              {!own && <StaffToolButton ref={editing ? editButton : undefined} label={editing ? '閉じる' : '編集'} icon={editing ? X : Pencil}
                aria-label={`${member.display_name}${editing ? 'の編集を閉じる' : 'の権限を編集'}`}
                aria-expanded={editing} aria-controls={editing ? panelId : undefined} disabled={!!busy}
                onClick={() => setEditingMember(editing ? '' : member.id)} />}
            </div>
          </div>
          {editing && <div className="staff-account-actions staff-account-editor" id={panelId}>
            <label><span className="sr-only">{member.display_name}の権限</span><select value={selectedRole} disabled={!!busy} onChange={event => setChanges(values => ({ ...values, [member.id]: event.target.value as StaffRole }))}>
              {roles.map(role => <option key={role} value={role}>{staffRoleLabel[role]}</option>)}
            </select></label>
            <button type="button" className="button secondary" disabled={!!busy || selectedRole === member.role} onClick={() => void updateAccount(member, { role: selectedRole })}>権限を保存</button>
            <button type="button" className="text-button" disabled={!!busy} onClick={() => {
              if (!member.active || window.confirm(`${member.display_name}の利用を停止しますか？`)) void updateAccount(member, { active: !member.active });
            }}>{member.active ? '利用を停止' : '利用を再開'}</button>
          </div>}
        </li>;
      })}
    </ul>}
  </section>;
}
