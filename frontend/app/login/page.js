'use client';

import { useEffect, useState } from 'react';
import { login } from '../../lib/api';
import { passwordChangePath, safeReturnPath } from '../../lib/authReturn';

export default function LoginPage() {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [attempted, setAttempted] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  // Keep the server-rendered form inert until React owns its submit handler.
  // Fast direct-route navigation must not submit the pre-hydration form.
  const [ready, setReady] = useState(false);
  useEffect(() => setReady(true), []);

  const usernameError = attempted && !username.trim() ? 'Enter your username.' : '';
  const passwordError = attempted && !password ? 'Enter your password.' : '';

  async function submit(event) {
    event.preventDefault();
    setAttempted(true);
    setError('');
    if (!ready || busy || !username.trim() || !password) return;

    setBusy(true);
    try {
      const session = await login({ username: username.trim(), password });
      const next = new URLSearchParams(window.location.search).get('next');
      if (session?.user?.must_change_password) {
        window.location.replace(passwordChangePath(next));
        return;
      }
      window.location.href = safeReturnPath(next);
    } catch (requestError) {
      setError(requestError.message || 'Invalid username or password.');
      setBusy(false);
    }
  }

  return (
    <div className="auth-login-shell">
      <main className="auth-login-card">
        <div className="auth-login-identity">
          <div className="auth-login-mark" aria-hidden="true">HO</div>
          <div>
            <div className="ho-eyebrow">Hidden Oasis</div>
            <h1>Accounting</h1>
            <p className="muted">Sign in to continue.</p>
          </div>
        </div>

        <form onSubmit={submit} className="auth-login-form" noValidate>
          <label>
            Username
            <input
              data-drawer-autofocus
              autoFocus
              autoComplete="username"
              value={username}
              onChange={(event) => setUsername(event.target.value)}
              aria-invalid={usernameError ? 'true' : undefined}
              aria-describedby={usernameError ? 'login-username-error' : undefined}
              disabled={!ready || busy}
            />
            {usernameError ? <span id="login-username-error" className="field-error" role="alert">{usernameError}</span> : null}
          </label>
          <label>
            Password
            <span className="auth-password-field">
              <input
                autoComplete="current-password"
                type={showPassword ? 'text' : 'password'}
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                aria-invalid={passwordError ? 'true' : undefined}
                aria-describedby={passwordError ? 'login-password-error' : undefined}
                disabled={!ready || busy}
              />
              <button
                type="button"
                className="auth-password-toggle"
                onClick={() => setShowPassword((value) => !value)}
                aria-label={showPassword ? 'Hide password' : 'Show password'}
                disabled={!ready || busy}
              >
                <span className="auth-password-toggle-label" aria-hidden="true">{showPassword ? 'Hide' : 'Show'}</span>
              </button>
            </span>
            {passwordError ? <span id="login-password-error" className="field-error" role="alert">{passwordError}</span> : null}
          </label>
          {error ? <div className="ho-notice ho-notice--danger" role="alert">{error}</div> : null}
          <button type="submit" className="auth-submit" disabled={!ready || busy}>
            {busy ? 'Signing in…' : 'Sign in'}
          </button>
        </form>

        <p className="auth-login-help">Contact your system administrator if you cannot access your account.</p>
      </main>
    </div>
  );
}
