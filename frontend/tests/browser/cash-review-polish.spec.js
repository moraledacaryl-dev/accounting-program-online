const { test, expect } = require('@playwright/test');

const fixtureAccounts = [
  { id: 1, code: 'DEMO-BANK', name: 'Synthetic Long Name Test Main Bank Account for Statement Reconciliation', current_balance: -1234567.89, account_type: 'bank', reconciliation_mode: 'daily', is_active: true, requires_physical_count: true },
  { id: 2, code: 'DEMO-2', name: 'Synthetic Second Account', current_balance: null, account_type: 'cash_drawer', is_active: true },
];
const ledgerRow = { account_id: 1, account_name: fixtureAccounts[0].name, entry_type: 'money_transaction', entry_id: 100, date: '2026-12-27', description: 'Fictional settlement', reference_no: 'TEST-REFERENCE-LONG-FOR-DESKTOP-AND-MOBILE', debit: 2500.25, credit: 0, running_balance: -1234567.89 };
async function fixture(page, role = 'owner', permissions = ['*'], options = {}) {
  const mutations = [];
  const requests = [];
  await page.route('**/api/**', async route => {
    const request = route.request();
    const url = new URL(request.url());
    const pathname = url.pathname.replace(/\/$/, '');
    if (request.method() !== 'GET') mutations.push(request.method() + ' ' + pathname);
    requests.push(pathname);
    let body = [];
    if (pathname === '/api/auth/me') body = { id: 1, role, permissions, username: 'test-reviewer', full_name: 'Fictional Test Reviewer' };
    if (pathname === '/api/financial-accounts') body = fixtureAccounts;
    if (pathname === '/api/cashflow/summary') body = {summary_cards:{ total_cash_on_hand: 0, total_bank_balance: -1234567.89, todays_money_in: null, unreconciled_accounts: 1 }, accounts_requiring_reconciliation: [fixtureAccounts[0]] };
    if (pathname === '/api/cashflow/ledger') body = { transaction_count: 1, reconciliation_count: 0, money_in_total: 2500.25, money_out_total: null, rows: [ledgerRow] };
    if (pathname === '/api/integration-review/page') body = {items: [], page: 1, total: 0, total_pages: 0, has_next: false, has_previous: false, page_size:25};
    if (pathname === '/api/integration-review/summary') {
      if (options.reviewUnavailable) return route.fulfill({status: 503, contentType:'application/json', body:JSON.stringify({detail:'Synthetic source unavailable'})});
      body = {total:0, needs_review:0, by_status:{}, by_source:{}};
    }
    return route.fulfill({status:200, contentType:'application/json', body:JSON.stringify(body)});
  });
  return {mutations,requests};
}

for (const viewport of [{width:1920,height:1080},{width:1536,height:864},{width:820,height:1180},{width:390,height:844}]) {
  test(`cash workspace is compact, honest and usable at ${viewport.width}px`, async ({page}) => {
    const data = await fixture(page);
    await page.setViewportSize(viewport);
    await page.goto('/cashflow');
    const metrics = page.locator('.cash-overview-metrics');
    await expect(metrics.getByText('₱0.00',{exact:true})).toBeVisible();
    await expect(metrics.getByText('-₱1,234,567.89',{exact:true})).toBeVisible();
    await expect(metrics.getByText('—',{exact:true})).toBeVisible();
    const tabs = page.getByRole('group',{name:'Cash workspace views'});
    const actions = page.getByRole('group',{name:'Cash entry actions'});
    await expect(actions.getByRole('button',{name:'Money In',exact:true})).toHaveCount(1);
    await tabs.getByRole('button',{name:'Cash Ledger',exact:true}).click();
    await expect(page.getByRole('heading',{name:'Cash Ledger',exact:true})).toBeVisible();
    await expect(metrics).toHaveCount(0);
    await expect(page.getByRole('button',{name:'Money In',exact:true})).toHaveCount(1);
    await expect(page.getByRole('button',{name:'Money Out',exact:true})).toHaveCount(1);
    await expect(page.getByRole('button',{name:'Transfer',exact:true})).toHaveCount(1);
    await expect(page.getByText('Fictional settlement')).toBeVisible();
    await expect(page.locator('.ledger-summary-strip').getByText('₱2,500.25',{exact:true})).toBeVisible();
    await expect(page.locator('.ledger-summary-strip').getByText('—',{exact:true})).toBeVisible();
    await page.getByLabel('Account',{exact:true}).selectOption('1');
    await expect(page.getByText(fixtureAccounts[0].name+' running balance and reconciliation history.',{exact:true})).toBeVisible();
    await actions.getByRole('button',{name:'Money In',exact:true}).click();
    const drawer=page.locator('.workspace-drawer');
    await expect(drawer.getByRole('combobox',{name:/^Financial Account\b/})).toHaveValue('1');
    await expect(drawer.getByLabel('Amount',{exact:true})).toHaveAttribute('min','0.01');
    await expect(drawer.getByRole('button',{name:'Save Money In',exact:true})).toBeVisible();
    await drawer.getByRole('button',{name:'Close',exact:true}).click();
    await actions.getByRole('button',{name:'Money Out',exact:true}).click();
    await expect(drawer.getByRole('combobox',{name:/^Financial Account\b/})).toHaveValue('1');
    await drawer.getByRole('button',{name:'Close',exact:true}).click();
    await tabs.getByRole('button',{name:'Transfers',exact:true}).click();
    await expect(page.getByRole('button',{name:'New Transfer',exact:true})).toHaveCount(1);
    await page.getByRole('button',{name:'New Transfer',exact:true}).click();
    await expect(drawer.getByRole('combobox',{name:/^From\b/})).toBeVisible();
    await expect(drawer.getByRole('combobox',{name:/^To\b/})).toBeVisible();
    await drawer.getByRole('button',{name:'Close',exact:true}).click();
    await tabs.getByRole('button',{name:'Daily Close & Reconciliation',exact:true}).click();
    await expect(page.getByRole('heading',{name:'Daily Close',exact:true})).toBeVisible();
    await expect(metrics).toHaveCount(0);
    await expect(page.getByRole('button',{name:'Count / reconcile'})).toHaveCount(1);
    const geometry = await tabs.getByRole('button').evaluateAll(nodes => nodes.map(node => {const rect=node.getBoundingClientRect();return {left:rect.left,right:rect.right};}));
    expect(geometry.every(rect => rect.left >= 0 && rect.right <= viewport.width + 1)).toBe(true);
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
    expect(data.mutations).toEqual([]);
  });
}

test('existing accountant permissions expose the permitted actions; read-only and denied roles do not acquire cash rights', async ({page}) => {
  const permissions=['dashboard.view','cashflow.view','cashflow.money_in'];
  const data=await fixture(page,'accounting_admin',permissions);
  await page.goto('/cashflow/ledger');
  await expect(page.getByRole('button',{name:'Money In',exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'Money Out',exact:true})).toHaveCount(0);
  await expect(page.getByRole('button',{name:'Transfer',exact:true})).toHaveCount(0);
  await page.goto('/cashflow/money-out');
  await expect(page.getByText('This cash entry action is not available for your role.',{exact:false})).toBeVisible();
  await expect(page.locator('.workspace-drawer')).toHaveCount(0);
  expect(data.mutations).toEqual([]);
});

test('cashflow read-only role keeps overview and ledger without write entry drawers',async ({page}) => {
  const data=await fixture(page,'auditor',['cashflow.view']);
  await page.goto('/cashflow');
  await expect(page.getByRole('heading',{name:'Cash & Treasury',exact:true})).toBeVisible();
  await expect(page.getByRole('group',{name:'Cash entry actions'})).toHaveCount(0);
  await page.goto('/cashflow/daily-cash');
  await expect(page.getByText('Read only',{exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'Count / reconcile'})).toHaveCount(0);
  await page.goto('/cashflow?tab=settings');
  await expect(page.getByRole('checkbox').first()).toBeDisabled();
  expect(data.mutations).toEqual([]);
});

test('staff lacking cashflow.view cannot reach the workspace',async ({page}) => {
  const data=await fixture(page,'staff',['dashboard.view']);
  await page.goto('/cashflow');
  await expect(page).toHaveURL(/\/dashboard$/);
  await expect(page.locator('.cash-workspace')).toHaveCount(0);
  expect(data.requests.filter(path=>path.startsWith('/api/cashflow/'))).toEqual([]);
});

test('mobile review status cards use two columns and show true zero counts', async ({page}) => {
  await fixture(page);
  await page.setViewportSize({width:390,height:844});
  await page.goto('/review-inbox');
  const grid=page.getByRole('region',{name:'Review event counts'});
  await expect(grid.getByText('0',{exact:true})).toHaveCount(4);
  const boxes=await grid.locator('.metric-card').evaluateAll(nodes=>nodes.map(n=>{const r=n.getBoundingClientRect();return {top:r.top,left:r.left,right:r.right};}));
  expect(Math.abs(boxes[0].top-boxes[1].top)).toBeLessThan(2);
  expect(boxes[1].left).toBeGreaterThan(boxes[0].left);
  expect(boxes.every(r=>r.right<=391)).toBe(true);
  await expect(page.getByRole('heading',{name:'Financial intake queue'})).toBeVisible();
});

test('unavailable review summary does not pretend all queues are empty',async ({page}) => {
  await fixture(page,'owner',['*'],{reviewUnavailable:true});
  await page.goto('/review-inbox');
  const grid=page.getByRole('region',{name:'Review event counts'});
  await expect(grid.getByText('—',{exact:true})).toHaveCount(4);
  await expect(page.getByRole('alert').filter({hasText:'Synthetic source unavailable'})).toContainText('Synthetic source unavailable');
});

test('late ledger responses cannot replace the newly selected account', async ({page}) => {
  await fixture(page);
  let releaseFirst;
  const firstDelayed = new Promise(resolve=>{releaseFirst=resolve;});
  await page.route('**/api/cashflow/ledger?*', async route => {
    const id = new URL(route.request().url()).searchParams.get('account_id');
    if (id === '1') await firstDelayed;
    const row={...ledgerRow,description:id==='1'?'Old selected-account row':id==='2'?'Current selected-account row':'All accounts row',account_id:id==='2'?2:1};
    return route.fulfill({status:200, contentType:'application/json', body:JSON.stringify({rows:[row],transaction_count:1,reconciliation_count:0,money_in_total:25,money_out_total:0})});
  });
  await page.goto('/cashflow/ledger');
  await expect(page.getByText('All accounts row',{exact:true})).toBeVisible();
  const firstRequest = page.waitForRequest(request=>new URL(request.url()).searchParams.get('account_id')==='1');
  await page.getByLabel('Account',{exact:true}).selectOption('1');
  await firstRequest;
  await page.getByLabel('Account',{exact:true}).selectOption('2');
  await expect(page.getByText('Current selected-account row',{exact:true})).toBeVisible();
  const oldResponse=page.waitForResponse(response=>new URL(response.url()).searchParams.get('account_id')==='1');
  releaseFirst();
  await oldResponse;
  await expect(page.getByText('Current selected-account row',{exact:true})).toBeVisible();
  await expect(page.getByText('Old selected-account row',{exact:true})).toHaveCount(0);
});

test('the owner can retire the unused Main Safe, retain historical access and restore it', async ({page}) => {
  let active = true;
  const changed=[];
  const safe={id:9001,name:'Main Safe',code:'SAFE-MAIN',current_balance:0,opening_balance:0,account_type:'safe',requires_physical_count:true,reconciliation_mode:'daily'};
  const drawer={id:9002,name:'Reception Drawer',code:'DEMO-DRAWER',is_active:true,current_balance:0,account_type:'cash_drawer'};
  await page.route('**/api/**', async route=>{
    const request=route.request();
    const url=new URL(request.url());
    const path=url.pathname.replace(/\/$/,'');
    if(path==='/api/auth/me')return route.fulfill({json:{id:1,role:'owner',permissions:['*'],username:'owner-fixture'}});
    if(path==='/api/financial-accounts/9001' && request.method()==='PUT'){
      changed.push(request.postDataJSON()); active=changed.at(-1).is_active;
      return route.fulfill({json:{...safe,is_active:active}});
    }
    if(path==='/api/financial-accounts')return route.fulfill({json:[{...safe,is_active:active},drawer].filter(a=>url.searchParams.get('only_active')!=='true'||a.is_active)});
    if(path==='/api/cashflow/summary')return route.fulfill({json:{summary_cards:{},accounts_requiring_reconciliation:[]}});
    if(path==='/api/cashflow/ledger')return route.fulfill({json:{rows:[],transaction_count:0}});
    return route.fulfill({json:[]});
  });
  await page.goto('/cashflow?tab=settings');
  await page.getByRole('button',{name:'Retire Main Safe'}).click();
  await page.getByRole('button',{name:'Confirm retirement'}).click();
  await expect(page.getByRole('button',{name:'Restore Main Safe'})).toBeVisible();
  expect(changed).toEqual([{is_active:false}]);
  await page.getByRole('button',{name:'Cash Ledger',exact:true}).click();
  await expect(page.getByRole('combobox',{name:'Account',exact:true}).getByRole('option',{name:/Main Safe.*Inactive/})).toHaveCount(1);
  await page.getByRole('button',{name:'Money In',exact:true}).click();
  const entry=page.locator('.workspace-drawer').getByRole('combobox',{name:/^Financial Account\b/});
  await expect(entry.getByRole('option',{name:/Main Safe/})).toHaveCount(0);
  await page.locator('.workspace-drawer').getByRole('button',{name:'Close',exact:true}).click();
  await page.getByRole('button',{name:'Cash Settings',exact:true}).click();
  await page.getByRole('button',{name:'Restore Main Safe'}).click();
  await expect(page.getByRole('button',{name:'Retire Main Safe'})).toBeVisible();
  expect(changed).toEqual([{is_active:false},{is_active:true}]);
});
