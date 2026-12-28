import { businessDateISO } from './businessDate';

// A link selects only a business day. Each screen checks the signed-in reviewer again.
export function poolReviewDate() {
  if (typeof window === 'undefined') return null;
  const day = new URLSearchParams(window.location.search).get('pool_day');
  if (!day || !/^\d{4}-\d{2}-\d{2}$/.test(day) || day > businessDateISO()) return null;
  const parsed = new Date(day + 'T00:00:00Z');
  return Number.isFinite(parsed.getTime()) && businessDateISO(parsed) === day ? day : null;
}
