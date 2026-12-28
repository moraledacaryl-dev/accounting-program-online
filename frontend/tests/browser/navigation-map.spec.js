const { test, expect } = require('@playwright/test');
const fs = require('fs');
const path = require('path');
const { default: AxeBuilder } = require('@axe-core/playwright');

async function fixture(page, permissions = ['*']) {
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url());
    let body = [];
    if (url.pathname === '/api/auth/me') body = { id: 1, username: 'navigation-review', full_name: 'Navigation Review', role: 'owner', permissions };
    if (url.pathname === '/api/payroll-periods/1') body = { id: 1, name: 'Retained period', status: 'posted', lines: [] };
    if (url.pathname === '/api/guests/1/history') body = { guest: { id: 1, name: 'Fixture Guest' }, bookings: [], stay_history: [], payment_history: [], folio_history: [] };
    if (url.pathname === '/api/room-folios/1') body = { id: 1, lines: [] };
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

// Explicit route ownership, including aliases and detail pages. Keep every route
// in this inventory so a new page cannot silently lose its sidebar location.
const routeGroups = {
  overview: ['/dashboard', '/start-of-day', '/review-inbox', '/reconciliation-center', '/approvals', '/'],
  money: ['/cashflow', '/cashflow/ledger', '/cashflow/settings', '/cashflow/money-in', '/cashflow/money-out', '/cashflow/transfers', '/cashflow/daily-cash', '/cashflow/reconciliation', '/cashflow/accounts', '/cashflow/templates', '/cashflow/1', '/treasury'],
  sales: ['/cashflow/receivables', '/bookings', '/bookings/calendar', '/bookings/1', '/guests', '/guests/1', '/room-folios', '/room-folios/1', '/channel-payouts', '/events', '/events/calendar'],
  purchases: ['/cashflow/payables', '/suppliers', '/purchase-requests', '/purchase-orders', '/receiving'],
  accounting: ['/journals', '/chart-of-accounts', '/account-mapping', '/bir', '/assets', '/reports', '/attachments'],
  integrations: ['/integrations/beds24', '/integrations/payroll', '/restaurant-ops', '/inventory-items', '/inventory-reconciliation', '/stock-movements', '/menu-items', '/menu-categories', '/recipes', '/staff-meals', '/setup-imports', '/employees', '/attendance', '/payroll-periods', '/payroll-periods/1', '/payroll'],
  administration: ['/room-types', '/rooms', '/room-setup', '/rate-plans', '/room-package-rules', '/booking-channels', '/channels', '/users', '/roles-permissions', '/master-data', '/taxonomy-admin', '/system-settings', '/staff-guide'],
};
for (const [group, routes] of Object.entries(routeGroups)) for (const route of routes) {
  test(`navigation ownership ${route}`, async ({ page }) => {
    await fixture(page);
    await page.goto(route);
    await expect(page.locator('.section-navigation')).toHaveAttribute('data-context-section', group);
    await expect(page.locator('.sidebar a[aria-current="page"]')).toHaveCount(1);
    await expect(page.getByRole('navigation', { name: 'Page location' })).toBeVisible();
    await expect(page.locator('.finance-context-nav,.people-context-nav,.operations-context-nav,.hotel-context-nav,.setup-context-nav')).toHaveCount(0);
  });
}

test('inventory includes every static and dynamic page source', () => {
  const root = path.resolve(__dirname, '../../app');
  const sourceRoutes = fs.readdirSync(root, { recursive: true }).filter(p => p.endsWith('page.js')).map(p => '/' + p.replace(/\/page\.js$|^page\.js$/g, '').replace(/\[(id|accountId)\]/g, '1'));
  // Authentication and direct-entry Reception screens intentionally have
  // no sidebar; each has explicit access/navigation coverage below.
  const reviewed = [...Object.values(routeGroups).flat(), '/login', '/change-password', '/reception-transactions', '/breakfast-planning', '/daily-cash-entry','/cash-custody', '/reception-payments','/pool-cash-proof','/pool-day-close','/account-setup','/staff-scope-setup','/historical-cash-review'];
  for (const route of sourceRoutes) {
    if (['/workspace/[module]', '/records/[module]'].includes(route)) continue;
    expect(reviewed, `Missing route audit: ${route}`).toContain(route);
  }
});

// This direct-entry route is not a general Accounting workspace or sidebar
// item. The API provides the separate named-user authorization decision.
const receptionSummary = {
  business_date: '2026-12-27', currency: 'PHP', opening_ledger: '100.0000',
  money_in: '25.0000', money_out: '3.0000', transfer_in: '0.0000',
  transfer_out: '0.0000', expected_cash: '122.0000', counted_cash: null,
  variance: null, reconciliation_status: 'open', source_updated_at: null,
  retrieved_at: '2026-12-27T01:00:00Z',
};

for (const role of ['owner', 'staff']) test(`Reception direct-entry drawer is read-only for a verified ${role} fixture`, async ({ page }) => {
  const calls = [];
  let status = 200;
  let summary = receptionSummary;
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url());
    calls.push([route.request().method(), url.pathname]);
    if (url.pathname === '/api/auth/me') return route.fulfill({ json: {
      id: 123, username: 'fictional-reception', role, permissions: role === 'owner' ? ['*'] : []
    } });
    if (url.pathname === '/api/reception-transactions/daily-drawer-summary') {
      return route.fulfill({ status, json: status === 200 ? summary : { detail: 'Not available' } });
    }
    return route.fulfill({ status: 404, json: { detail: 'Unexpected request' } });
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/reception-transactions');
  await expect(page.getByRole('heading', { name: 'Reception Transactions' })).toBeVisible();
  await expect(page.getByText('PHP 122.0000', { exact: true })).toBeVisible();
  await expect(page.locator('.sidebar,.section-navigation,form')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Refresh drawer' })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  // The status message is distinct from nullable reconciliation values, which
  // can also read "Unavailable" even when the projection is valid.
  const drawerStatus = page.locator('main[data-route="/reception-transactions"] p[role="status"]');
  await expect(drawerStatus).toHaveText('Current ledger summary');
  // A revoked allowlist or temporary outage must clear already displayed values.
  for (const [code, label] of [[403, 'Access restricted'], [503, 'Unavailable']]) {
    status = code;
    await page.getByRole('button', { name: 'Refresh drawer' }).click();
    await expect(drawerStatus).toHaveText(label);
    await expect(page.getByText('PHP 122.0000', { exact: true })).toHaveCount(0);
    status = 200;
    await page.getByRole('button', { name: 'Refresh drawer' }).click();
    await expect(page.getByText('PHP 122.0000', { exact: true })).toBeVisible();
  }
  summary = { ...receptionSummary, reconciliation_status: null };
  await page.getByRole('button', { name: 'Refresh drawer' }).click();
  await expect(drawerStatus).toHaveText('Unavailable');
  await expect(page.getByText('PHP 122.0000', { exact: true })).toHaveCount(0);
  expect(calls.every(([method, url]) => method === 'GET' &&
    ['/api/auth/me', '/api/reception-transactions/daily-drawer-summary'].includes(url))).toBe(true);
});

test('Reception drawer unauthenticated entry cannot request financial data', async ({ page }) => {
  const calls = [];
  await page.route('**/api/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    calls.push(pathname);
    return route.fulfill({ status: 401, json: { detail: 'Authentication required' } });
  });
  await page.goto('/reception-transactions');
  await expect(page).toHaveURL(/\/login\?next=%2Freception-transactions$/);
  expect(calls).not.toContain('/api/reception-transactions/daily-drawer-summary');
});

test('temporary password screen is an authentication route, not a workspace destination', async ({ page }) => {
  let required = true;
  const submitted = [];
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url());
    let body = [];
    if (url.pathname === '/api/auth/me') body = { id: 1, username: 'synthetic-staff', role: 'staff', must_change_password: required, permissions: required ? [] : ['dashboard.view'] };
    if (url.pathname === '/api/auth/csrf') body = { csrf_token: 'synthetic-browser-fixture' };
    if (url.pathname === '/api/auth/change-password') {
      submitted.push(route.request().postDataJSON());
      required = false;
      body = { ok: true };
    }
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
  await page.setViewportSize({ width: 820, height: 1180 });
  await page.goto('/dashboard');
  await expect(page).toHaveURL(/\/change-password$/);
  await expect(page.getByRole('heading', { name: 'Choose your password' })).toBeVisible();
  await expect(page.locator('.sidebar,.section-navigation')).toHaveCount(0);
  await page.locator('input[autocomplete="current-password"]').fill('fixture-temporary-password');
  await page.locator('input[autocomplete="new-password"]').nth(0).fill('fixture-personal-password');
  await page.locator('input[autocomplete="new-password"]').nth(1).fill('fixture-personal-password');
  await page.getByRole('button', { name: 'Save password & continue' }).click();
  await expect(page).toHaveURL(/\/dashboard$/);
  await expect(page.locator('.app-shell .sidebar')).toHaveCount(1);
  await expect(page.getByRole('button', { name: 'Open navigation' })).toBeVisible();
  expect(submitted).toEqual([{ current_password: 'fixture-temporary-password', new_password: 'fixture-personal-password' }]);
  await page.goto('/change-password');
  await expect(page).toHaveURL(/\/dashboard$/);
});

for (const [module, group] of [['rooms', 'sales'], ['events', 'sales'], ['restaurant', 'integrations'], ['breakfast', 'integrations'], ['cafe', 'integrations'], ['bar', 'integrations'], ['inventory', 'integrations'], ['payroll', 'integrations'], ['finance', 'money'], ['settings', 'administration']]) {
  test(`legacy workspace ${module} resolves to the correct group`, async ({ page }) => {
    await fixture(page); await page.goto(`/records/${module}`);
    await expect(page.locator('.section-navigation')).toHaveAttribute('data-context-section', group);
    await expect(page.locator('.sidebar a[aria-current="page"]')).toHaveCount(1);
  });
}

test('cash view tabs follow sidebar navigation and browser history', async ({ page }) => {
  await fixture(page); await page.goto('/cashflow');
  const views = page.getByRole('group', { name: 'Cash workspace views' });
  for (const [label, heading] of [['Cash Ledger', 'Cash Ledger'], ['Transfers', 'Transfers'], ['Daily Close & Reconciliation', 'Daily Close'], ['Cash Settings', 'Money account settings'], ['Cash Overview', 'Account position']]) {
    await views.getByRole('button', { name: label, exact: true }).click();
    await expect(page.locator('.sidebar a[aria-current="page"]')).toHaveText(label);
    await expect(page.getByRole('heading', { name: heading, exact: true })).toBeVisible();
    await expect(views.getByRole('button', { name: label, exact: true })).toHaveAttribute('aria-pressed', 'true');
  }
  await page.goBack(); await expect(views.getByRole('button', { name: 'Cash Settings', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await page.goForward(); await expect(views.getByRole('button', { name: 'Cash Overview', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await page.goto('/cashflow/transfers'); await expect(page.getByRole('heading', { name: 'Transfers', exact: true })).toBeVisible();
  await expect(page.locator('.workspace-drawer')).toHaveCount(0);
});

test('closing a money action removes stale sidebar selection', async ({ page }) => {
  await fixture(page); await page.goto('/cashflow/money-in');
  await page.locator('.workspace-drawer').getByRole('button', { name: 'Close', exact: true }).click();
  await expect(page.locator('.sidebar a[aria-current="page"]')).toHaveText('Cash Overview');
});

for (const [route, label, names] of [
  ['/reports', 'Report views', ['Overview', 'Financial Statements', 'Rooms, F&B & Inventory', 'AR, AP & Settlements', 'Payroll & BIR']],
  ['/bir', 'Tax and period close views', ['Review', 'Missing Documents', 'Candidate Records', 'Tax Books', 'Period Locks']],
  ['/approvals', 'Approval queues', ['Records', 'Procurement', 'Money Transactions', 'Payroll', 'Journal Entries', 'Reconciliations']],
  ['/integrations/payroll', 'Payroll review status', ['For Review', 'Ready to Post', 'Posted', 'Rejected', 'Errors', 'Already Applied']],
  ['/payroll-periods/1', 'Payroll period views', ['Summary', 'Reports']],
]) test(`every local view switches at ${route}`, async ({ page }) => {
  await fixture(page); await page.goto(route); const views = page.getByRole('group', { name: label, exact: true });
  for (const name of names) {
    const button = views.getByRole('button', { name: new RegExp(`^${name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}( \\(\\d+\\))?$`) });
    await button.click(); await expect(button).toHaveAttribute('aria-pressed', 'true');
    await expect(views.locator('[aria-pressed="true"]')).toHaveCount(1);
    await expect(page.locator('.sidebar a[aria-current="page"]')).toHaveCount(1);
  }
});

test('limited roles only receive accessible sidebar and child links', async ({ page }) => {
  await fixture(page, ['users.manage', 'payroll_periods.view']); await page.goto('/users');
  const sidebar = page.getByRole('complementary', { name: 'Accounting navigation' });
  await expect(sidebar.getByRole('link', { name: 'Users', exact: true })).toHaveAttribute('href', '/users');
  await expect(sidebar.getByRole('link', { name: 'Roles & Permissions', exact: true })).toHaveCount(0);
  await sidebar.getByRole('button', { name: 'Operations Integration', exact: true }).click();
  await expect(sidebar.getByRole('link', { name: 'Payroll History', exact: true })).toHaveAttribute('href', '/payroll-periods');
  await expect(sidebar.locator('a[href="/integrations/payroll"]')).toHaveCount(0);
  await sidebar.getByRole('link', { name: 'Payroll History', exact: true }).click();
  await expect(page.locator('.sidebar a[aria-current="page"]')).toHaveCount(1);
  await expect(page.locator('.section-navigation__links')).toHaveCount(0);
  await expect(page.getByRole('navigation', { name: 'Page location' })).toContainText('Payroll Period History');
  const privateRequests = [];
  page.on('request', request => {
    if (new URL(request.url()).pathname.startsWith('/api/integrations/payroll/receipts')) privateRequests.push(request.url());
  });
  await page.goto('/integrations/payroll');
  await expect(page).not.toHaveURL(/\/integrations\/payroll$/);
  await expect(page.getByRole('heading', { name: 'Payroll Receipt History', exact: true })).toHaveCount(0);
  expect(privateRequests).toEqual([]);
});

for (const width of [390, 768, 1440]) test(`navigation geometry and accessibility at ${width}`, async ({ page }) => {
  await fixture(page); await page.setViewportSize({ width, height: 900 }); await page.goto('/reports');
  await page.waitForLoadState('networkidle');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  const title = await page.getByRole('heading', { name: 'Reports & Reconciliation' }).boundingBox();
  const trail = await page.locator('.section-navigation').boundingBox(); expect(title.y).toBeGreaterThanOrEqual(trail.y + trail.height);
  if (width === 1440) {
    const sidebar = page.getByRole('complementary', { name: 'Accounting navigation' });
    const position = await sidebar.getByRole('link', { name: 'Reports', exact: true }).locator('.nav-text').boundingBox(); expect(position.x).toBeLessThanOrEqual(45);
  }
  const result = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21aa']).analyze(); expect(result.violations).toEqual([]);
});


test('retired catalog editing tabs remain hidden on the read-only POS page', async ({ page }) => {
  await fixture(page); await page.goto('/restaurant-ops');
  await expect(page.getByRole('heading', { name: 'POS Cloud owns this operational workflow' })).toBeVisible();
  await expect(page.locator('[aria-label="Retained catalog views"]')).toBeHidden();
});

test('dashboard movement filters expose the current view', async ({ page }) => {
  await fixture(page); await page.goto('/dashboard');
  const views = page.getByRole('group', { name: 'Guest movement' });
  for (const label of ['Arrivals', 'Departures', 'In-house']) {
    const button = views.getByRole('button', { name: new RegExp('^' + label) });
    await button.click(); await expect(button).toHaveAttribute('aria-pressed', 'true');
    await expect(views.locator('[aria-pressed="true"]')).toHaveCount(1);
  }
});

test('sidebar search finds child pages and keeps their location', async ({ page }) => {
  await fixture(page); await page.goto('/dashboard');
  await page.getByRole('textbox', { name: 'Filter navigation' }).fill('Staff Meals');
  await page.getByRole('navigation', { name: 'Matching pages' }).getByRole('link', { name: /Staff Meals/ }).click();
  await expect(page.locator('.sidebar a[aria-current="page"]')).toHaveText('Inventory');
  await expect(page.getByRole('navigation', { name: 'Page location' })).toContainText('Staff Meals');
});


for (const route of ['/room-types', '/inventory-items', '/integrations/payroll']) test(`every child link stays inside the phone viewport at ${route}`, async ({ page }) => {
  await fixture(page); await page.setViewportSize({ width: 390, height: 900 }); await page.goto(route);
  const links = page.locator('.section-navigation__links a'); await expect(links.first()).toBeVisible();
  const geometry = await links.evaluateAll(items => items.map(item => { const r = item.getBoundingClientRect(); return { left: r.left, right: r.right, height: r.height }; }));
  for (const rect of geometry) { expect(rect.left).toBeGreaterThanOrEqual(0); expect(rect.right).toBeLessThanOrEqual(390); expect(rect.height).toBeGreaterThanOrEqual(40); }
});


test('named breakfast planning direct entry is isolated and denies revoked access', async ({ page }) => {
  let denied=false;
  let current=[];
  const mutations=[];
  await page.route('**/api/**',route=>{
    const url=new URL(route.request().url());
    const method=route.request().method();
    if(url.pathname==='/api/auth/me') return route.fulfill({json:{id:101,username:'fictional-security',role:'staff',permissions:[]}});
    const prefix='/api/breakfast/staff-planning/';
    if(!url.pathname.startsWith(prefix))return route.fulfill({status:404,json:{detail:'Unexpected request'}});
    if(denied)return route.fulfill({status:403,json:{detail:'Access restricted'}});
    const parts=url.pathname.slice(prefix.length).split('/');
    const day=parts[parts.length-1];
    if(parts.length===1)return route.fulfill({json:{service_date:day,rooms:[{booking_id:201,room_name:'Fixture room',service_date:day,confirmed:true,included_count:1,included_remaining:1,used_slots:[],available_included_slots:[1]}]}});
    if(method==='PUT'){
      const payload=route.request().postDataJSON();
      mutations.push(payload);
      current=[{id:1,guest_slot:1,catalog_item_id:1,meal_name:'Fixture toast',drink_choice:payload.drink_choice,note:payload.note,revision:mutations.length,status:'planned'}];
      return route.fulfill({json:current[0]});
    }
    return route.fulfill({json:{plans:current,catalog:{meals:[{catalog_item_id:1,name:'Fixture toast'}],drinks:{brewed_coffee:'Brewed coffee',sikwate:'Sikwate'}}}});
  });
  await page.setViewportSize({width:390,height:844});
  await page.goto('/breakfast-planning');
  await expect(page.getByRole('heading',{name:'Breakfast choices',exact:true})).toBeVisible();
  await expect(page.locator('.sidebar,.section-navigation')).toHaveCount(0);
  await page.getByLabel('Room',{exact:true}).selectOption('201');
  await page.getByLabel('Meal for guest 1').selectOption('1');
  await page.getByLabel('Drink for guest 1').selectOption('brewed_coffee');
  await page.getByRole('button',{name:'Save choice'}).click();
  await expect(page.getByText('Guest 1 · Included · Saved',{exact:true})).toBeVisible();
  await page.getByLabel('Drink for guest 1').selectOption('sikwate');
  await page.getByRole('button',{name:'Save choice'}).click();
  await expect.poll(()=>mutations.length).toBe(2);
  expect(mutations.map(x=>x.expected_revision)).toEqual([0,1]);
  expect(mutations.every(x=>!('price' in x)&&!('actor_id' in x))).toBe(true);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
  denied=true;
  await page.getByRole('button',{name:'Refresh rooms'}).click();
  await expect(page.locator('main[data-route="/breakfast-planning"] p[role="status"]')).toHaveText('Access restricted');
  await expect(page.getByRole('button',{name:'Save choice'})).toHaveCount(0);
});
