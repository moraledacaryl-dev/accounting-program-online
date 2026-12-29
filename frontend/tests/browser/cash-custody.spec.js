const {test,expect}=require('@playwright/test');
for(const [label,width,height,scale] of [['desktop',1920,1080,1],['scaled',1536,864,1.25],['tablet',768,1024,1]]){
 test.describe(label,()=>{
  test.use({viewport:{width,height},deviceScaleFactor:scale});
  test('named staff can count cash without expected balance',async({page},testInfo)=>{
   let actor=11,opened=false,closed=false,body=[];
   const row={id:1,account:'pool_money',label:'Pool Money',business_date:'2026-12-28',opening:'100.00',opened_at:'2026-12-28T09:00:00Z',closing:null,closed_at:null,status:'Open'};
   await page.route('**/api/**',async route=>{
    const req=route.request(),path=new URL(req.url()).pathname;
    if(path==='/api/auth/me')return route.fulfill({json:{id:actor,username:'fictional-front-desk',full_name:'Fictional Reception',role:'staff',permissions:[]}});
    if(path==='/api/auth/csrf')return route.fulfill({json:{csrf_token:'fixture'}});
    if(!path.startsWith('/api/cash-custody/'))return route.fulfill({status:404,json:{}});
    if(req.headers()['x-cash-custody-operator']!==String(actor))return route.fulfill({status:409,json:{}});
    if(path.endsWith('/today'))return route.fulfill({json:{mode:'staff',business_date:'2026-12-28',boxes:[{key:'pool_money',label:'Pool Money',state:opened&&!closed?'Open':'Ready',observation:opened&&!closed?row:null}],entries:closed?[{...row,closing:'250.00',closed_at:'2026-12-28T09:10:00Z',status:'Awaiting owner review'}]:opened?[row]:[]}});
    body.push(req.postDataJSON());
    if(path.endsWith('/open'))opened=true;else if(path.endsWith('/close'))closed=true;
    return route.fulfill({json:row});
   });
   await page.goto('/cash-custody');await expect(page.getByRole('heading',{name:'My cash boxes'})).toBeVisible();
   await page.getByRole('button',{name:'Opening count: Pool Money'}).click();
   await page.getByLabel('Actual cash (PHP)').fill('100');
   await page.getByLabel('Opening note').fill('Counted actual cash');
   await page.screenshot({path:testInfo.outputPath('cash-custody-opening-'+label+'.png'),fullPage:true});
   await page.getByRole('button',{name:'Save count'}).click();
   await expect(page.getByRole('button',{name:'Sign out'})).toBeDisabled();
   await page.getByRole('button',{name:'Closing count: Pool Money'}).click();
   await page.getByLabel('Actual cash (PHP)').fill('250');
   await page.getByLabel('Handover / discrepancy note').fill('None');
   await page.getByRole('button',{name:'Save count'}).click();
   await expect(page.getByText('Pool Money · Awaiting owner review')).toBeVisible();
   await expect(page.getByRole('button',{name:'Sign out'})).toBeEnabled();
   expect(body[0]).toMatchObject({account:'pool_money',amount:'100',business_date:'2026-12-28'});
   expect(body[1]).toEqual({amount:'250',business_date:'2026-12-28',note:'None'});
   expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
   actor=12;await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
   await expect(page.getByText('Account changed. Reopen cash counts.')).toBeVisible();
   await expect(page.getByRole('button',{name:'Opening count: Pool Money'})).toHaveCount(0);
  });
 });
}

test('opening and closing use exact Philippine piece totals without changing review or custody', async({page},testInfo)=>{
  let opened=false,closed=false,posted=[];
  let row={id:1,account:'pool_money',label:'Pool Money',business_date:'2026-12-28',opening:'100.27',opened_at:'2026-12-28T09:00:00Z',closing:null,closed_at:null,status:'Open'};
  await page.setViewportSize({width:768,height:1024});
  await page.route('**/api/**',async route=>{
    const req=route.request(),path=new URL(req.url()).pathname;
    if(path==='/api/auth/me')return route.fulfill({json:{id:11,username:'fictional-front-desk',role:'staff',permissions:[]}});
    if(path==='/api/auth/csrf')return route.fulfill({json:{csrf_token:'fixture'}});
    if(path.endsWith('/cash-custody/today'))return route.fulfill({json:{mode:'staff',business_date:'2026-12-28',boxes:[{key:'pool_money',label:'Pool Money',state:opened&&!closed?'Open':'Ready',observation:opened&&!closed?row:null}],entries:opened?[row]:[]}});
    if(path.endsWith('/cash-custody/open')){posted.push(req.postDataJSON());opened=true;row={...row,opening_denominations:posted[0].denomination_counts};return route.fulfill({json:row});}
    if(path.endsWith('/close')){posted.push(req.postDataJSON());closed=true;row={...row,closing:posted[1].amount,closing_denominations:posted[1].denomination_counts,closed_at:'2026-12-28T09:10:00Z',status:'Awaiting owner review'};return route.fulfill({json:row});}
    return route.fulfill({status:404,json:{}});
  });
  await page.goto('/cash-custody');
  await page.getByRole('button',{name:'Opening count: Pool Money'}).click();
  await page.getByLabel('Count method').selectOption('pieces');
  await expect(page.getByRole('button',{name:'Save count'})).toBeDisabled();
  await page.getByLabel('₱100 bills pieces',{exact:true}).fill('1');
  await page.getByLabel('25¢ coins pieces',{exact:true}).fill('1');
  await page.getByLabel('1¢ coins pieces',{exact:true}).fill('2');
  await expect(page.getByLabel('Actual cash (PHP)')).toHaveValue('100.27');
  await page.screenshot({path:testInfo.outputPath('opening-denominations-tablet.png'),fullPage:true});
  await page.getByLabel('Opening note').fill('Actual count');
  await page.getByRole('button',{name:'Save count'}).click();
  await page.getByRole('button',{name:'Closing count: Pool Money'}).click();
  await page.getByLabel('Count method').selectOption('pieces');
  await page.getByLabel('₱20 bills pieces',{exact:true}).fill('1');
  await page.getByLabel('₱20 coins pieces',{exact:true}).fill('1');
  await expect(page.getByLabel('Actual cash (PHP)')).toHaveValue('40.00');
  await page.screenshot({path:testInfo.outputPath('closing-denominations-tablet.png'),fullPage:true});
  await page.getByLabel('Handover / discrepancy note').fill('No issue');
  await page.getByRole('button',{name:'Save count'}).click();
  await expect(page.getByText('Pool Money · Awaiting owner review')).toBeVisible();
  expect(posted[0]).toMatchObject({amount:'100.27',denomination_counts:{bill_100:1,coin_025:1,coin_001:2}});
  expect(posted[1]).toMatchObject({amount:'40.00',denomination_counts:{bill_20:1,coin_20:1}});
  await expect(page.getByText('Closing denomination breakdown')).toBeVisible();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
});

test('cash count draft is retained on same-day focus only, never moved to a new Manila day or custody record',async({page})=>{
  let day='2026-12-29',observation=null,posted=[];
  await page.route('**/api/**',async route=>{
    const req=route.request(),path=new URL(req.url()).pathname;
    if(path==='/api/auth/me')return route.fulfill({json:{id:11,username:'fictional-reception',role:'staff',permissions:[]}});
    if(path==='/api/auth/csrf')return route.fulfill({json:{csrf_token:'fixture'}});
    if(path.endsWith('/cash-custody/today'))return route.fulfill({json:{mode:'staff',business_date:day,boxes:[{key:'pool_money',label:'Pool Money',state:observation?'Open':'Ready',observation}],entries:observation?[observation]:[]}});
    if(path.startsWith('/api/cash-custody/')){posted.push(req.postDataJSON());return route.fulfill({json:{}});}
    return route.fulfill({status:404,json:{}});
  });
  await page.goto('/cash-custody');
  await page.getByRole('button',{name:'Opening count: Pool Money'}).click();
  await page.getByLabel('Actual cash (PHP)').fill('123.45');
  await page.getByLabel('Opening note').fill('Yesterday only');
  // An unchanged recovery is not destructive.
  let response=page.waitForResponse('**/api/cash-custody/today');
  await page.evaluate(()=>window.dispatchEvent(new Event('focus')));await response;
  await expect(page.getByLabel('Actual cash (PHP)')).toHaveValue('123.45');
  await expect(page.getByLabel('Opening note')).toHaveValue('Yesterday only');
  day='2026-12-30';await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
  await expect(page.getByText('Cash count details changed. Start a fresh count or review.')).toBeVisible();
  await expect(page.getByRole('button',{name:'Save count'})).toHaveCount(0);
  await page.getByRole('button',{name:'Opening count: Pool Money'}).click();
  await expect(page.getByLabel('Actual cash (PHP)')).toHaveValue('');
  await expect(page.getByLabel('Opening note')).toHaveValue('');
  expect(posted).toHaveLength(0);
  // A subsequently opened custody record is a different action.
  observation={id:21,account:'pool_money',label:'Pool Money',business_date:day,opening:'10.00',opened_at:'2026-12-29T17:00:00Z',status:'Open'};
  await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
  await expect(page.getByRole('button',{name:'Closing count: Pool Money'})).toBeVisible();
  await page.getByRole('button',{name:'Closing count: Pool Money'}).click();
  await page.getByLabel('Actual cash (PHP)').fill('56.78');
  await page.getByLabel('Handover / discrepancy note').fill('First custody record only');
  observation={...observation,id:22};await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
  await expect(page.getByText('Cash count details changed. Start a fresh count or review.')).toBeVisible();
  await expect(page.getByRole('button',{name:'Save count'})).toHaveCount(0);
  await page.getByRole('button',{name:'Closing count: Pool Money'}).click();
  await expect(page.getByLabel('Actual cash (PHP)')).toHaveValue('');
  expect(posted).toHaveLength(0);
});

test('owner count review retains both notes and rollover date, discards externally resolved draft',async({page})=>{
  let status='Awaiting owner review',posted=[];
  await page.setViewportSize({width:390,height:844});
  await page.route('**/api/**',async route=>{
    const req=route.request(),path=new URL(req.url()).pathname;
    if(path==='/api/auth/me')return route.fulfill({json:{id:1,username:'fictional-owner',role:'owner',permissions:[]}});
    if(path==='/api/auth/csrf')return route.fulfill({json:{csrf_token:'fixture'}});
    if(path.endsWith('/cash-custody/today'))return route.fulfill({json:{mode:'owner',business_date:'2026-12-30',entries:[{id:25,account:'pool_money',label:'Pool Money',business_date:'2026-12-29',closing_business_date:'2026-12-30',opening:'10.00',opened_at:'2026-12-29T09:00:00Z',closing:'25.00',closed_at:'2026-12-29T17:00:00Z',opening_note:'Opening envelope counted',closing_note:'Handover discrepancy noted',actor:'fictional-reception',status}]}});
    if(path.startsWith('/api/cash-custody/')){posted.push(req.postDataJSON());return route.fulfill({json:{}});}
    return route.fulfill({status:404,json:{}});
  });
  await page.goto('/cash-custody');
  await expect(page.getByText('Opening note: Opening envelope counted',{exact:true})).toBeVisible();
  await expect(page.getByText('Handover note: Handover discrepancy noted',{exact:true})).toBeVisible();
  await expect(page.getByText('Closing business date: 2026-12-30')).toBeVisible();
  await page.getByRole('button',{name:'Review: Pool Money'}).click();
  await page.getByLabel('Decision').selectOption('held');await page.getByLabel('Review reason').fill('Independent review');
  status='Verified';await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
  await expect(page.getByText('Cash count details changed. Start a fresh count or review.')).toBeVisible();
  await expect(page.getByRole('button',{name:'Save review'})).toHaveCount(0);
  expect(posted).toHaveLength(0);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
});

for(const scenario of ['held','other box','duplicate','unchanged','lost response']){
 test('overnight owner review readback: '+scenario,async({page})=>{
  const row={id:25,account:'pool_money',label:'Pool Money',business_date:'2026-12-27',closing_business_date:'2026-12-28',
    opening:'100.00',opened_at:'2026-12-27T15:50:00+00:00',closing:'250.00',closed_at:'2026-12-27T16:10:00+00:00',
    opening_denominations:{bill_100:1},closing_denominations:{bill_200:1,bill_50:1},
    actor:'fictional-rec',staff_id:'11',status:'Awaiting owner review'};
  const saved={...row,status:'Needs review',review_reason:'Check envelope',reviewer:'fictional-owner',reviewed_at:'2026-12-28T16:05:00+00:00'};
  const posted=[];
  let entries=[row];
  await page.setViewportSize({width:scenario==='held'?390:768,height:900});
  await page.route('**/api/**',async route=>{
    const req=route.request(),path=new URL(req.url()).pathname;
    if(path==='/api/auth/me')return route.fulfill({json:{id:1,username:'fictional-owner',role:'owner',permissions:[]}});
    if(path==='/api/auth/csrf')return route.fulfill({json:{csrf_token:'fixture'}});
    if(path.endsWith('/cash-custody/today'))return route.fulfill({json:{mode:'owner',business_date:'2026-12-29',entries}});
    if(path.endsWith('/cash-custody/25/review')){
      posted.push(req.postDataJSON());
      entries=scenario==='duplicate'?[saved,saved]:scenario==='unchanged'?[row]:[saved];
      if(scenario==='lost response')return route.abort('failed');
      return route.fulfill({json:scenario==='other box'?{...saved,account:'vault'}:saved});
    }
    return route.fulfill({status:404,json:{}});
  });
  await page.goto('/cash-custody');
  await page.getByRole('button',{name:'Review: Pool Money'}).click();
  await page.getByLabel('Decision').selectOption('held');
  await page.getByLabel('Review reason').fill('Check envelope');
  await page.getByRole('button',{name:'Save review'}).click();
  if(scenario==='held'){
    await expect(page.getByText('Review saved. No ledger change.')).toBeVisible();
  }else{
    await expect(page.getByText(/Review not confirmed/)).toBeVisible();
    await expect(page.getByText(/Review saved/)).toHaveCount(0);
    entries=[saved];
    await page.getByRole('button',{name:'Check access'}).click();
  }
  await expect(page.getByText('Pool Money · Needs review')).toBeVisible();
  await expect(page.getByRole('button',{name:'Save review'})).toHaveCount(0);
  expect(posted).toEqual([{decision:'held',opening:null,closing:null,reason:'Check envelope',snapshot:{
    account:row.account,business_date:row.business_date,closing_business_date:row.closing_business_date,
    closed_at:row.closed_at,review_date:'2026-12-29'}}]);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
 });
}
