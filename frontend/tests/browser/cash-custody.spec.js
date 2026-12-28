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
