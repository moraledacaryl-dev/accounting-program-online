const {test,expect}=require('@playwright/test');
for(const [label,width,height] of [['desktop',1536,864],['tablet',768,1024]]){
 test.describe(label,()=>{
  test.use({viewport:{width,height}});
  test('owner stages evidence without posting and reviews source',async({page},testInfo)=>{
   let actor=1,rows=[],requests=[];
   await page.route('**/api/**',async route=>{
    const req=route.request(),path=new URL(req.url()).pathname;
    if(path==='/api/auth/me')return route.fulfill({json:{id:actor,role:'owner',username:'fixture-owner',permissions:['*']}});
    if(path==='/api/auth/csrf')return route.fulfill({json:{csrf_token:'fixture'}});
    if(!path.startsWith('/api/historical-cash-evidence/'))return route.fulfill({status:404,json:{}});
    if(req.headers()['x-historical-cash-operator']!==String(actor))return route.fulfill({status:409,json:{}});
    if(path.endsWith('/stage')){
     const p=req.postDataJSON();requests.push(p);
     rows=p.rows.map((source,i)=>({id:i+1,source,content_hash:'a'.repeat(64),created_at:'2026-12-28T10:00:00Z',created_by:'fixture-owner',ledger_state:'not_posted'}));
     return route.fulfill({json:{created:rows.length,already_staged:0,ledger_state:'not_posted'}});
    }
    if(path.endsWith('/review')){
     const p=req.postDataJSON();requests.push(p);rows[0].review_decision=p.decision;rows[0].review_reason=p.reason;rows[0].reviewed_by='fixture-owner';rows[0].reviewed_at='2026-12-28T10:05:00Z';
     return route.fulfill({json:rows[0]});
    }
    return route.fulfill({json:{rows,total:rows.length,ledger_state:'not_posted'}});
   });
   await page.goto('/historical-cash-review');
   await expect(page.getByRole('heading',{name:'Historical cash review'})).toBeVisible();
   await expect(page.getByRole('button',{name:'Stage evidence only'})).toBeDisabled();
   await page.getByLabel('Historical source rows').fill(['BATCH','FICT-ROW-1','2025-01-01','Expense OUT','Historical cash','Unknown','Supplies','125.00','Fictional grocery','MISSING','Unmapped account','https://docs.google.com/spreadsheets/d/FICT/edit',''].join('\t'));
   await page.getByRole('button',{name:'Preview rows'}).click();await expect(page.getByText('1 source rows ready to stage')).toBeVisible();
   await page.getByRole('button',{name:'Stage evidence only'}).click();
   await expect(page.getByText('Staged evidence (1)')).toBeVisible();await expect(page.getByText('Awaiting evidence review · Not posted')).toBeVisible();
   await page.getByRole('button',{name:'Review source FICT-ROW-1'}).click();
   await page.getByLabel('Review reason').fill('Fictional source reviewed, account unmapped');
   await page.getByRole('button',{name:'Save evidence review'}).click();
   await expect(page.getByText(/held · Fictional source reviewed/)).toBeVisible();
   expect(requests[0].rows[0]).toMatchObject({source_ref:'FICT-ROW-1',kind:'expense_candidate',amount:'125.00'});
   expect(requests[0].rows[0].financial_account_id).toBeUndefined();
   expect(requests[1]).toMatchObject({decision:'held'});
   expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
   await page.screenshot({path:testInfo.outputPath('historical-cash-review-'+label+'.png'),fullPage:true});
   actor=2;await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
   await expect(page.getByText('Account changed. Reopen historical cash review.')).toBeVisible();await expect(page.getByRole('button',{name:'Stage evidence only'})).toHaveCount(0);
  });
 });
}
test('staff cannot see or call historical owner evidence',async({page})=>{
 let calls=[];
 await page.route('**/api/**',route=>{const p=new URL(route.request().url()).pathname;calls.push(p);return route.fulfill({json:p==='/api/auth/me'?{id:2,role:'staff',username:'fixture-staff',permissions:[]}:{}})});
 await page.goto('/historical-cash-review');await expect(page.getByText('Owner access only.')).toBeVisible();
 expect(calls.some(p=>p.startsWith('/api/historical-cash-evidence/'))).toBe(false);
});

test('preview keeps advances, refunds and noncash apart from ordinary expenses',async({page})=>{
 await page.route('**/api/**',route=>{
  const p=new URL(route.request().url()).pathname;
  if(p==='/api/auth/me')return route.fulfill({json:{id:1,role:'owner',username:'fixture-owner',permissions:['*']}});
  return route.fulfill({json:{rows:[],total:0,ledger_state:'not_posted'}});
 });
 await page.goto('/historical-cash-review');
 const one=(ref,movement,category,note)=>['BATCH',ref,'2025-01-01',movement,'Historical cash','Unknown',category,'125.00',note,'MISSING','Held; no posting','https://docs.google.com/spreadsheets/d/FICT/edit',''].join('\t');
 await page.getByLabel('Historical source rows').fill([one('FICT-A','Expense OUT','Cash Advance','Salary advance'),one('FICT-B','Expense OUT','Refunds','Cancelled booking'),one('FICT-C','NONCASH — EXCLUDE','Discount','Already net'),one('FICT-D','Expense OUT','Sales (Pool)','Incorrect legacy type')].join('\n'));
 await page.getByRole('button',{name:'Preview rows'}).click();
 for(const kind of ['cash advance candidate','refund candidate','noncash discount','other hold'])await expect(page.getByText(kind+' · Historical cash')).toBeVisible();
});
