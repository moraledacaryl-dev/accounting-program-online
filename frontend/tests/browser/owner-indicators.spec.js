const { test, expect } = require('@playwright/test');

async function fixture(page, role, costIdentified, source = {}) {
  const requests=[];
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    requests.push({path, method:route.request().method()});
    let body=[];
    if(path === '/api/auth/me') body={id:99,username:'synthetic',full_name:'Synthetic user',role,permissions:role==='owner'?['*']:['dashboard.view','bookings.view','cashflow.view']};
    if(path === '/api/dashboard/summary') body={cash_on_hand:10000,bank_balance:20000,command_center:{}};
    if(path === '/api/reports/financial-statements') body={profit_and_loss:{cost_of_sales_identified:costIdentified,totals:{revenue:10000,cost_of_sales:costIdentified?3000:0,net_income:2100},revenue:[],expenses:[]}};
    if(path === '/api/reports/management') {
      if (source.denied) return route.fulfill({status:403,json:{detail:'Unavailable'}});
      const params = new URL(route.request().url()).searchParams;
      body = {
        period:{start_date:params.get('start_date'),end_date:source.stale ? '2000-01-01' : params.get('end_date')},
        fnb:{waste_movements:source.waste || {count:costIdentified?2:0,costed_count:costIdentified?2:0,cost_total:costIdentified?150:null}},
      };
    }
    return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(body)});
  });
  await page.goto('/dashboard');
  return requests;
}

test('Owner overview has six actual/caveated drill-downs on mobile; no writes', async ({page})=>{
  await page.setViewportSize({width:390,height:844});
  const requests=await fixture(page,'owner',true);
  const area=page.getByRole('region',{name:'Owner performance overview'});
  await expect(area.getByRole('link')).toHaveCount(6);
  await expect(area.getByRole('link',{name:/Posted revenue/})).toContainText('₱10,000.00');
  await expect(area.getByRole('link',{name:/Gross margin/})).toContainText('70%');
  await expect(area.getByRole('link',{name:/Net result/})).toContainText('₱2,100.00');
  await expect(area.getByRole('link',{name:/Cash and bank/})).toContainText('₱30,000.00');
  await expect(area.getByRole('link',{name:/Prime cost/})).toContainText('Needs matched food and labor costs');
  await expect(area.getByRole('link',{name:/Recorded waste/})).toContainText('₱150.00');
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
  await area.getByRole('link',{name:/Gross margin/}).click();
  await expect(page.getByRole('button',{name:'Financial Statements',exact:true})).toHaveAttribute('aria-pressed','true');
  expect(requests.every(r=>r.method==='GET')).toBe(true);
});

test('Missing COGS and waste do not pretend that costs are zero',async({page})=>{
  await fixture(page,'owner',false);
  const area=page.getByRole('region',{name:'Owner performance overview'});
  await expect(area.getByRole('link',{name:/Gross margin/})).toContainText('—');
  await expect(area.getByRole('link',{name:/Gross margin/})).toContainText('Costs not posted');
  await expect(area.getByRole('link',{name:/Net result/})).toContainText('—');
  await expect(area.getByRole('link',{name:/Recorded waste/})).toContainText('No recorded waste');
  await expect(area.getByRole('link',{name:/Recorded waste/})).not.toContainText('₱0.00');
});

test('Staff dashboard does not fetch private owner reports',async({page})=>{
  const requests=await fixture(page,'staff',true);
  await expect(page.getByRole('heading',{name:/Synthetic/})).toBeVisible();
  await expect(page.getByRole('region',{name:'Owner performance overview'})).toHaveCount(0);
  expect(requests.some(r=>r.path.startsWith('/api/reports/'))).toBe(false);
});

test('Partial costs stay blank from the owner card through the report on mobile', async ({page})=>{
  await page.setViewportSize({width:390,height:844});
  const source = {waste:{count:3,costed_count:2,cost_total:150}};
  const requests = await fixture(page,'owner',true,source);
  const card = page.getByRole('link',{name:/Recorded waste/});
  await expect(card).toContainText('Cost incomplete · 2 of 3 priced');
  await expect(card).not.toContainText('₱');
  await card.click();
  const badge = page.locator('.badge').filter({hasText:'Recorded waste'});
  await expect(badge).toBeVisible();
  await expect(badge).toContainText('2 of 3 priced');
  expect(await badge.evaluate(node=>node.getBoundingClientRect().right <= innerWidth + 1)).toBe(true);
  source.waste = {count:3,costed_count:3,cost_total:180};
  const refresh = page.getByRole('button',{name:'Refresh',exact:true});
  await refresh.click();
  await expect(badge).toContainText('₱180.00');
  source.denied = true;
  await refresh.click();
  await expect(badge).toContainText('Waste cost unavailable');
  await expect(badge).not.toContainText('₱');
  expect(requests.every(r=>r.method==='GET')).toBe(true);
});

test('Wrong dates and legacy totals without coverage do not show a cost', async ({page})=>{
  await page.setViewportSize({width:1536,height:864});
  const source = {stale:true};
  await fixture(page,'owner',true,source);
  const card = page.getByRole('link',{name:/Recorded waste/});
  await expect(card).toContainText('Refresh for selected dates');
  await expect(card).not.toContainText('₱');
  source.stale = false;
  source.waste = {count:1,cost_total:0};
  await page.reload();
  await expect(card).toContainText('Waste cost unavailable');
  await expect(card).not.toContainText('₱');
  await expect(page.getByRole('link',{name:/Gross margin/})).toContainText('70%');
});
