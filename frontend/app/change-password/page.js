'use client';

import { useState } from 'react';
import { changePassword, logout } from '../../lib/api';
import { receptionReturnPath } from '../../lib/authReturn';

export default function ChangePasswordPage() {
  const [current, setCurrent] = useState('');
  const [next, setNext] = useState('');
  const [confirm, setConfirm] = useState('');
  const [visible, setVisible] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function submit(event) {
    event.preventDefault();
    if (busy) return;
    setError('');
    if (next.length < 12 || new TextEncoder().encode(next).length > 72) {
      setError('Use at least 12 characters, up to 72 UTF-8 bytes.');
      return;
    }
    if (next === current) { setError('Choose a different password.'); return; }
    if (next !== confirm) { setError('Your new passwords do not match.'); return; }
    setBusy(true);
    try {
      await changePassword({ current_password: current, new_password: next });
      const target = receptionReturnPath(new URLSearchParams(window.location.search).get('next'));
      window.location.replace(target || '/dashboard');
    } catch (err) {
      setError(err.message || 'Could not change your password. Please try again.');
      setBusy(false);
    }
  }

  return <div className="auth-login-shell">
    <main className="auth-login-card">
      <div className="auth-login-identity">
        <div className="auth-login-mark" aria-hidden="true">HO</div>
        <div><div className="ho-eyebrow">Hidden Oasis Accounting</div><h1>Choose your password</h1>
          <p className="muted">Change the temporary password before your first shift.</p>
        </div>
      </div>
      <form className="auth-login-form" onSubmit={submit}>
        <label>Temporary password<input type={visible ? 'text' : 'password'} autoComplete="current-password" required value={current} onChange={e => setCurrent(e.target.value)} disabled={busy}/></label>
        <label>New password<input type={visible ? 'text' : 'password'} autoComplete="new-password" required minLength={12} value={next} onChange={e => setNext(e.target.value)} disabled={busy}/><span className="muted">Use at least 12 characters. Choose something only you know.</span></label>
        <label>Confirm new password<input type={visible ? 'text' : 'password'} autoComplete="new-password" required value={confirm} onChange={e => setConfirm(e.target.value)} disabled={busy}/></label>
        <button type="button" className="secondary" onClick={() => setVisible(v => !v)} disabled={busy}>{visible ? 'Hide passwords' : 'Show passwords'}</button>
        {error && <div className="ho-notice ho-notice--danger" role="alert">{error}</div>}
        <button type="submit" className="auth-submit" disabled={busy}>{busy ? 'Saving…' : 'Save password & continue'}</button>
        <button type="button" className="secondary" disabled={busy} onClick={async () => {setBusy(true); try {await logout(); window.location.replace('/login');} catch(err){setError(err.message);setBusy(false);}}}>Sign out</button>
      </form>
      <p className="auth-login-help">Forgot the temporary password? Ask your owner or administrator for a reset.</p>
    </main>
  </div>;
}
