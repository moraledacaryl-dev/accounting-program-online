const { test, expect } = require('@playwright/test');

const day = () => {
  const parts = Object.fromEntries(new Intl.DateTimeFormat('en-US',{timeZone:'Asia/Manila',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date()).map(p=>[p.type,p.value]));
  return parts.year+'-'+parts.month+'-'+parts.day;
};

async function fixture(page, role='owner') {
  let unavailable = false;
  const calls = [];
  await page.route('**/api/**', route => {
    const req=route.request(), url=new URL(req.url()), p=url.pathname;
    calls.push([req.method(),p]);
    if (p==='/api/auth/me') return route.fulfill({json:{id:17,username:'fictional',role,permissions:['*']}});
    if (p==='/api/daily-cash-entry/today') {
      expect(req.headers()['x-daily-cash-operator']).toBe('17');
      if(unavailable)return route.fulfill({status:404,json:{detail:'Unavailable'}});
      return route.fulfill({json:{mode:'owner',business_date:day(),entries:[{status:'pending_approval'}]}});
    }
    if(p==='/api/cash-custody/today') {
      expect(req.headers()['x-cash-custody-operator']).toBe('17');
      return route.fulfill({json:{mode:'owner',business_date:day(),entries:[{status:'Open'},{status:'Awaiting owner review'},{status:'Needs review'}]}});
    }
    if(p==='/api/reception-payment-observations/owner') {
      expect(req.headers()['x-payment-operator']).toBe('17');
      expect(url.searchParams.get('limit')).toBe('1');
      return route.fulfill({json:url.searchParams.get('status')==='discrepancy'?[{status:'discrepancy'}]:[]});
    }
    if(p==='/api/pool-complete-day/owner/'+day()) {
      expect(req.headers()['x-pool-register-operator']).toBe('17');
      return route.fulfill({json:{business_date:day(),complete:false,candidate:null}});
    }
    return route.fulfill({status:404,json:{detail:'Unverified fixture'}});
  });
  return { calls, failCash:()=>{unavailable=true;} };
}

for(const width of [390,1536]) test('owner daily exceptions use real source links and fail closed at '+width,async({page})=>{
  const f=await fixture(page);
  await page.setViewportSize({width,height:864});await page.goto('/reconciliation-center');
  const box=page.getByRole('region',{name:'Daily exceptions'});
  await expect(box.getByText('1 awaiting independent confirmation.')).toBeVisible();
  await expect(box.getByText('Discrepancies',{exact:true})).toBeVisible();
  await expect(box.getByText('1 open · 1 awaiting review · 1 held')).toBeVisible();
  await expect(box.getByRole('link',{name:'Review complete Pool register'})).toHaveAttribute('href','/pool-day-close?pool_day='+day());
  await expect(box.getByRole('link',{name:'Review original cash receipts'})).toHaveAttribute('href','/daily-cash-entry');
  f.failCash();await page.getByRole('button',{name:'Refresh checks'}).click();
  await expect(box.getByText('1 awaiting independent confirmation.')).toHaveCount(0);
  await expect(box.getByText('Source not enabled, access not verified or unavailable.')).toBeVisible();
  await expect(box.getByRole('link',{name:'Review original cash receipts'})).toHaveCount(0);
  expect(f.calls.filter(([,p])=>p.includes('/today')||p.includes('reception-payment-observations')||p.includes('pool-complete-day')).every(([m])=>m==='GET')).toBe(true);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
});
test('non-owner never requests named owner daily evidence',async({page})=>{
  const f=await fixture(page,'manager');await page.goto('/reconciliation-center');
  await expect(page.getByRole('heading',{name:'Reconciliation Control Center'})).toBeVisible();
  await expect(page.getByRole('heading',{name:'Daily exceptions'})).toHaveCount(0);
  expect(f.calls.some(([,p])=>p.includes('/today')||p.includes('reception-payment-observations')||p.includes('pool-complete-day'))).toBe(false);
});
