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
   await expect(page.getByText('No historical evidence staged yet.')).toBeVisible();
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

test('owner can open evidence on a later page and recover the same page after an outage',async({page})=>{
 await page.setViewportSize({width:820,height:1024});
 const writes=[];
 let unavailable=false;
 await page.route('**/api/**',route=>{
  const req=route.request(),url=new URL(req.url());
  if(req.method()!=='GET'){writes.push(req.method());return route.abort();}
  if(url.pathname==='/api/auth/me')return route.fulfill({json:{id:1,role:'owner',username:'fixture-owner',permissions:['*']}});
  if(url.pathname==='/api/account-setup/review')return route.fulfill({json:{accounts:[],identities:[]}});
  if(url.pathname!=='/api/historical-cash-evidence/')return route.fulfill({status:404,json:{}});
  if(unavailable)return route.fulfill({status:503,json:{detail:'Practice outage'}});
  const offset=Number(url.searchParams.get('offset'));
  const rows=Array.from({length:50},(_,index)=>{
   const id=offset+index+1;
   return {id,source:{source_ref:'TEST-'+id,source_date:'2025-01-01',kind:'receipt_candidate',
    source_link:'https://example.invalid/'+id,hold_reason:'Check source'},ledger_state:'not_posted'};
  });
  return route.fulfill({json:{rows,total:100,ledger_state:'not_posted'}});
 });
 await page.goto('/account-setup');
 await page.getByRole('link',{name:'Review historical cash evidence'}).click();
 await page.getByRole('button',{name:'Next',exact:true}).click();
 const open=page.getByRole('button',{name:'Review source TEST-51',exact:true});
 await open.click();
 const heading=page.getByRole('heading',{name:'Review TEST-51',exact:true});
 await expect(heading).toBeInViewport();
 await expect(heading).toBeFocused();
 await page.getByLabel('Review reason').fill('Unsaved fixture');
 await open.click();
 await expect(page.getByLabel('Review reason')).toHaveValue('Unsaved fixture');
 await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
 await expect(heading).toHaveCount(0);
 await expect(open).toBeVisible();
 unavailable=true;
 await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
 const retry=page.getByRole('button',{name:'Retry evidence list'});
 await expect(retry).toBeVisible();
 await expect(page.getByText('No historical evidence staged yet.')).toHaveCount(0);
 await expect(page.getByRole('article')).toHaveCount(0);
 unavailable=false;
 await retry.click();
 await open.click();
 await expect(heading).toBeInViewport();
 await expect(page.getByLabel('Review reason')).toHaveValue('');
 await expect(page.getByRole('button',{name:'Save evidence review'})).toBeDisabled();
 expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
 await page.getByRole('button',{name:'Cancel',exact:true}).click();
 await expect(open).toBeFocused();
 expect(writes).toEqual([]);
});
