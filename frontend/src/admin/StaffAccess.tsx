import { createContext, useContext, useEffect, useState, type FormEvent, type ReactNode } from 'react';
import { LoaderCircle, LockKeyhole, MessageCircle } from 'lucide-react';
import { api, setCsrfToken } from '../api';
import { confirmNavigation } from '../navigation';
import './staff-shell.css';

export type StaffRole = 'viewer' | 'editor' | 'admin';
export const staffRoleLabel: Record<StaffRole, string> = {
  viewer: '閲覧者', editor: '編集者', admin: '管理者',
};

export interface StaffAccount {
  id: string;
  username: string;
  display_name: string;
  role: StaffRole;
  facility_id: string;
  facility_name: string;
}

interface StaffSession {
  account: StaffAccount | null;
  csrf_token: string | null;
}

interface StaffAccess {
  account: StaffAccount | null;
  canEdit: boolean;
  canManage: boolean;
  staffOnly: boolean;
  logout?: () => Promise<void>;
}

const AccessContext = createContext<StaffAccess>({ account: null, canEdit: true, canManage: true, staffOnly: false });

export function useStaffAccess() {
  return useContext(AccessContext);
}

export function StaffGate({ children }: { children: ReactNode }) {
  const [ready, setReady] = useState(false);
  const [required, setRequired] = useState(false);
  const [staffOnly, setStaffOnly] = useState(false);
  const [account, setAccount] = useState<StaffAccount | null>(null);
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [facility, setFacility] = useState('');
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    const request = new AbortController();
    let current = true;
    async function check() {
      try {
        const health = await api<{ auth_required?: boolean; runtime_mode?: string }>('/health', 'GET', undefined, request.signal);
        if (!current) return;
        setRequired(health.auth_required === true);
        setStaffOnly(health.runtime_mode === 'named-staff');
        if (health.auth_required) {
          const session = await api<StaffSession>('/auth/session', 'GET', undefined, request.signal);
          if (!current) return;
          setCsrfToken(session.csrf_token);
          setAccount(session.account);
        }
        setReady(true);
      } catch (reason) {
        if (current) setError(reason instanceof Error ? reason.message : 'ログイン状態を確認できませんでした。');
      }
    }
    void check();
    return () => { current = false; request.abort(); };
  }, [revision]);

  useEffect(() => {
    function expired() {
      setCsrfToken(null);
      setAccount(null);
      setError('ログインの有効期限が切れました。もう一度ログインしてください。');
    }
    window.addEventListener('rdp:staff-session-expired', expired);
    return () => window.removeEventListener('rdp:staff-session-expired', expired);
  }, []);

  async function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting || !username.trim() || !password) return;
    setSubmitting(true);
    setError('');
    try {
      const session = await api<StaffSession>('/auth/login', 'POST', {
        username: username.trim(), password, ...(facility.trim() ? { facility_id: facility.trim() } : {}),
      });
      setCsrfToken(session.csrf_token);
      setAccount(session.account);
      if (!session.account) setError('ログインできませんでした。');
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'ログインできませんでした。');
    } finally {
      setPassword('');
      setSubmitting(false);
    }
  }

  async function logout() {
    if (!confirmNavigation()) return;
    await api<StaffSession>('/auth/logout', 'POST', {});
    setCsrfToken(null);
    setAccount(null);
    setError('');
  }

  if (!ready || required && !account) {
    return <main className="staff-signin">
      <section className="staff-signin-panel" aria-labelledby="staff-signin-title">
        <span className="staff-signin-mark"><MessageCircle size={24} aria-hidden="true" /></span>
        <h1 id="staff-signin-title">職員ログイン</h1>
        {error && <p className="staff-access-error" role="alert">{error}</p>}
        {!ready && !error && <p role="status"><LoaderCircle size={17} className="spin" aria-hidden="true" />接続を確認中</p>}
        {!ready && error && <button type="button" className="button secondary" onClick={() => {
          setError('');
          setRevision(value => value + 1);
        }}>接続を再確認</button>}
        {ready && <form onSubmit={login}>
          <label>ユーザー名<input autoComplete="username" maxLength={64} value={username} onChange={event => setUsername(event.target.value)} required /></label>
          <label>パスワード<input type="password" autoComplete="current-password" maxLength={128} value={password} onChange={event => setPassword(event.target.value)} required /></label>
          <details><summary>施設を指定</summary><label>施設ID<input value={facility} onChange={event => setFacility(event.target.value)} autoComplete="off" /></label></details>
          <button type="submit" className="button" disabled={submitting || !username.trim() || !password}>
            {submitting ? <LoaderCircle size={17} className="spin" aria-hidden="true" /> : <LockKeyhole size={17} aria-hidden="true" />}ログイン
          </button>
        </form>}
      </section>
    </main>;
  }

  return <AccessContext.Provider value={{
    account, staffOnly, canEdit: !required || account?.role !== 'viewer', canManage: !required || account?.role === 'admin',
    logout: required ? logout : undefined,
  }}>{children}</AccessContext.Provider>;
}
