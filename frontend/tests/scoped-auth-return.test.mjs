import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {passwordChangePath, receptionReturnPath, safeReturnPath} from '../lib/authReturn.js';
globalThis.window = {location:{origin:'https://fictional.invalid'}};

for (const path of ['/breakfast-planning', '/reception-transactions', '/daily-cash-entry','/cash-custody', '/reception-payments']) {
  test('first sign-in keeps the exact local task ' + path, () => {
    const change = new URL(passwordChangePath(path),window.location.origin);
    assert.equal(change.pathname,'/change-password');
    assert.equal(receptionReturnPath(change.searchParams.get('next')), path);
    assert.equal(safeReturnPath(path),path);
  });
}
test('Unrelated routes and non-local destinations cannot be carried through setup',()=>{
  for (const next of [undefined,'','/reception-payments?booking=123','/reception-payments#review','/daily-cash-entry?account=1','/daily-cash-entry#owner','/bookings','/login','/change-password',
    '//unrelated.invalid','https://unrelated.invalid','/breakfast-planning?room=201','/reception-transactions#drawer','/breakfast-planning-old','/breakfast-planning/extra']) {
    assert.equal(passwordChangePath(next),'/change-password');
    assert.equal(receptionReturnPath(next),null);
  }
});
test('ordinary login keeps the existing dashboard and recognized direct paths',()=>{
  assert.equal(safeReturnPath(null),'/dashboard');
  assert.equal(safeReturnPath('/bookings?view=calendar'),'/bookings?view=calendar');
});
test('login, guard, required form, and API still use the same return mechanism',()=>{
  const read = path => readFileSync(new URL('../'+path,import.meta.url),'utf8');
  assert.match(read('app/login/page.js'),/passwordChangePath\(next\)/);
  assert.match(read('components/RouteGuard.js'),/target \|\| defaultRouteForUser\(can\)/);
  assert.match(read('lib/api.js'),/window.location.replace\(passwordChangePath/);
  assert.match(read('app/change-password/page.js'),/target \|\| '\/dashboard'/);
});
