// All redirects are same-origin path-only. Preserve direct Reception intent
// across mandatory password change without changing ordinary role defaults.
export function safeReturnPath(candidate, fallback = '/dashboard') {
  if (typeof candidate !== 'string' || !candidate.startsWith('/') || candidate.startsWith('//') || candidate.includes('\\')) return fallback;
  try {
    const target = new URL(candidate, window.location.origin);
    const decoded = decodeURIComponent(target.pathname).toLowerCase().replace(/\/+$/, '');
    if (target.origin !== window.location.origin || decoded === '/login' || decoded.startsWith('/login/') ||
        decoded === '/change-password' || decoded.startsWith('/change-password/')) return fallback;
    return `${target.pathname}${target.search}${target.hash}`;
  } catch {
    return fallback;
  }
}
export function receptionReturnPath(candidate) {
  const target = safeReturnPath(candidate, null);
  if (!target) return null;
  // No account, booking or payment parameters travel through first-login setup.
  return ['/breakfast-planning', '/reception-transactions', '/daily-cash-entry','/cash-custody', '/reception-payments'].includes(target) ? target : null;
}
export function passwordChangePath(candidate) {
  const next = receptionReturnPath(candidate);
  return next ? `/change-password?next=${encodeURIComponent(next)}` : '/change-password';
}
