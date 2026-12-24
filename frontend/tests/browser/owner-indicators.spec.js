const { test, expect } = require('@playwright/test');

async function fixture(page, role, costIdentified) {
  const requests=[];
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    requests.push({path, method:route.request().method()});
    let body=[];
    if(path === '/api/auth/me') body={id:99,username:'synthetic',full_name:'Synthetic user',role,permissions:role==='owner'?['*']:['dashboard.view','bookings.view','cashflow.view']};
    if(path === '/api/dashboard/summary') body={cash_on_hand:10000,bank_balance:20000,command_center:{}};
    if(path === '/api/reports/financial-statements') body={profit_and_loss:{cost_of_sales_identified:costIdentified,totals:{revenue:10000,cost_of_sales:costIdentified?3000:0,net_income:2100},revenue:[],expenses:[]}};
    if(path === '/api/reports/management') body={fnb:{waste_movements:{count:costIdentified?2:0,cost_total:costIdentified?150:0}}};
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
