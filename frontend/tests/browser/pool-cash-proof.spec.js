const {test,expect}=require('@playwright/test');
test('owner reviews actual pool receipt then cash close; other tenders never appear confirmed',async({page})=>{
  await page.setViewportSize({width:1024,height:768});
  let actor=1,day='',recorded=false,closed=false,writes=[];
  await page.route('**/api/**',route=>{
    const req=route.request(),path=new URL(req.url()).pathname;
    if(path==='/api/auth/me')return route.fulfill({json:{id:actor,username:actor===1?'fictional-owner':'fictional-reception',role:actor===1?'owner':'staff',permissions:[]}});
    if(path==='/api/auth/csrf')return route.fulfill({json:{csrf_token:'fixture'}});
    if(!path.startsWith('/api/pool-cash-certification/'))return route.fulfill({status:404,json:{}});
    if(req.headers()['x-pool-cash-operator']!==String(actor)||actor!==1)return route.fulfill({status:403,json:{detail:'Owner review only'}});
    if(path.endsWith('/owner/receipt/7')){writes.push(req.postDataJSON());recorded=true;return route.fulfill({json:{id:3,transaction_id:7,status:'Cash receipt evidence recorded'}});}
    if(path.endsWith('/owner/close')){writes.push(req.postDataJSON());closed=true;return route.fulfill({json:{id:4,complete:false}});}
    day=path.split('/').at(-1);
    return route.fulfill({json:{business_date:day,window:[day+':pool',day+'T08:00:00+08:00',day+'T20:00:00+08:00'],receipts:[{id:7,receipt_no:'FICT-7',amount:'450',adults:3,children:0,status:'approved',proof_id:recorded?3:null,proof_valid:recorded}],custody:{id:9,opening:'100',closing:'550',reviewed:true},cash_close:closed?{id:4,revision:1,cash_centavos:45000,adults:3,children:0,receipt_count:1,verified_at:day+'T20:15:00+08:00',complete:false,other_tenders:'Unavailable'}:null,latest_close_id:closed?4:null,hold_reason:'Cash close proof not yet recorded.',payment_reconciliation:'Unavailable'}});
  });
  await page.goto('/pool-cash-proof?pool_day=2026-01-03');
  await expect(page.getByLabel('Business date')).toHaveValue('2026-01-03');
  await expect(page.getByRole('heading',{name:'Pool cash proof'})).toBeVisible();
  await expect(page.getByText('Full pool reconciliation remains unavailable.',{exact:false})).toBeVisible();
  await page.getByRole('button',{name:'Check receipt'}).click();
  await expect(page.getByLabel('Receipt number',{exact:true})).toHaveValue('');
  await expect(page.getByLabel('Cash amount (PHP)',{exact:true})).toHaveValue('');
  await expect(page.getByLabel('Paid adults',{exact:true})).toHaveValue('');
  await expect(page.getByLabel('Paid children',{exact:true})).toHaveValue('');
  await page.getByLabel('Receipt number',{exact:true}).fill('FICT-7');
  await page.getByLabel('Cash amount (PHP)',{exact:true}).fill('450');
  await page.getByLabel('Paid adults',{exact:true}).fill('3');
  await page.getByLabel('Paid children',{exact:true}).fill('0');
  await page.getByLabel('Actual first entry (Manila)').fill(day+'T09:30');
  await page.getByLabel('Original receipt photo').setInputFiles({name:'fictional.png',mimeType:'image/png',buffer:Buffer.from('fictional')});
  await page.getByLabel('What confirms this first entry?').fill('Original fictional proof inspected');
  await page.getByRole('button',{name:'Record proof'}).click();
  await expect(page.getByText('Recorded',{exact:true})).toBeVisible();
  expect(writes[0]).toMatchObject({receipt_no:'FICT-7',amount:'450',adults:3,children:0,first_entry_at:day+'T09:30:00+08:00',photo_mime:'image/png'});
  expect(writes[0].request_key).toMatch(/^[0-9a-f-]{36}$/);
  await page.getByLabel('Independently checked receipt count').fill('1');
  await page.getByLabel('Independently checked cash total (PHP)').fill('450');
  await page.getByLabel('Receipt register checked').fill('Independent fictional register checked');
  await page.getByRole('button',{name:'Record cash close proof'}).click();
  await expect(page.getByText('3 adults · 0 children · 1 receipts')).toBeVisible();
  await expect(page.getByText('Full pool reconciliation remains unavailable.',{exact:false})).toBeVisible();
  expect(writes[1]).toMatchObject({custody_id:9,expected_receipt_count:1,expected_cash:'450',prior_id:null});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
  actor=12;await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
  await expect(page.getByText('3 adults · 0 children · 1 receipts')).toHaveCount(0);
  expect(writes).toHaveLength(2);
});

test('owner sees held transfer source and cannot submit impossible Pool close',async({page})=>{
  const writes=[];
  await page.setViewportSize({width:390,height:844});
  await page.route('**/api/**',route=>{
    const req=route.request(),url=new URL(req.url()),path=url.pathname;
    if(path==='/api/auth/me')return route.fulfill({json:{id:1,username:'fictional-owner',role:'owner',permissions:[]}});
    if(!path.startsWith('/api/pool-cash-certification/'))return route.fulfill({status:404,json:{}});
    if(req.method()!=='GET'){writes.push(path);return route.fulfill({status:409,json:{detail:'Transfer held'}});}
    const day=path.split('/').at(-1);
    return route.fulfill({json:{business_date:day,window:[day+':pool',day+'T08:00:00+08:00',day+'T20:00:00+08:00'],
      receipts:[],custody:{id:9,opening:'100',closing:'550',reviewed:true},cash_close:null,latest_close_id:4,
      hold_reason:'Pool Money transfer evidence requires independent review. Close remains held.',
      transfer_review:{state:'held',truncated:false,records:[{id:12,reference_no:'FICT-TRANSFER-1',from_account_id:21,to_account_id:22,
        amount_reported:'50.0',movement_time_reported:day+'T09:10',status_reported:'posted',reversed:false,distinct_ledger_actors:false}]}}});
  });
  await page.goto('/pool-cash-proof?pool_day=2026-01-03');
  await expect(page.getByRole('heading',{name:'Transfers need separate review'})).toBeVisible();
  await expect(page.getByText('#12 · FICT-TRANSFER-1')).toBeVisible();
  await expect(page.getByText('Independent actors not shown')).toBeVisible();
  const links=page.getByRole('navigation',{name:'Resolve Pool transfers'});
  await expect(links.getByRole('link',{name:'Open transfer ledger'})).toHaveAttribute('href','/cashflow/transfers');
  await expect(links.getByRole('link',{name:'Open cash reconciliation'})).toHaveAttribute('href','/cashflow/reconciliation');
  await expect(links.getByRole('link',{name:'Check physical custody'})).toHaveAttribute('href','/cash-custody');
  await expect(page.getByRole('button',{name:'Record cash close proof'})).toHaveCount(0);
  expect(writes).toHaveLength(0);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
});
