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