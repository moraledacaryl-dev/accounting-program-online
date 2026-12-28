const {test,expect}=require('@playwright/test');
for(const [label,width,height] of [['desktop',1536,864],['tablet',768,1024]]){
 test.describe(label,()=>{
  test.use({viewport:{width,height}});
  test('owner can compare identities and create only an inactive draft',async({page},testInfo)=>{
   let actor=1,writes=[],rows=[{id:21,name:'Fictional Cafe',code:'DRW-CAFE-FICT',type:'cash_drawer',active:true,currency:'PHP',decision:'Not reviewed'}];
   const identities=[{key:'pool_money',label:'Pool Money',types:['cash_drawer'],assigned:false}];
   await page.route('**/api/**',async route=>{
    const req=route.request(),path=new URL(req.url()).pathname;
    if(path==='/api/auth/me')return route.fulfill({json:{id:actor,role:'owner',username:'fictional-owner',permissions:['cashflow.transfers','cashflow.view']}});
    if(path==='/api/auth/csrf')return route.fulfill({json:{csrf_token:'fixture'}});
    if(!path.startsWith('/api/account-setup/'))return route.fulfill({status:404,json:{}});
    if(req.headers()['x-account-setup-operator']!==String(actor))return route.fulfill({status:409,json:{}});
    if(path.endsWith('/review'))return route.fulfill({json:{accounts:rows,identities}});
    if(path.endsWith('/draft')){
     const payload=req.postDataJSON();writes.push(payload);
     const row={id:22,name:payload.name,code:payload.code,type:payload.account_type,active:false,currency:'PHP',decision:'Draft — opening not established',identity_key:payload.key};
     rows=[...rows,row];identities[0].assigned=true;return route.fulfill({json:row});
    }
    return route.fulfill({status:404,json:{}});
   });
   await page.goto('/account-setup');await expect(page.getByRole('heading',{name:'Account identity setup'})).toBeVisible();
   await expect(page.getByText('Fictional Cafe · DRW-CAFE-FICT')).toBeVisible();
   await page.getByLabel('Decision',{exact:true}).selectOption('new');
   await page.getByLabel('Intended account').selectOption('pool_money');
   await page.getByLabel('Account type').selectOption('cash_drawer');
   await page.getByLabel('Display label').fill('Fictional Pool Money');
   await page.getByLabel('Unique internal code').fill('DRW-POOL-MONEY-FICT');
   await page.getByLabel('Review reason').fill('Verified separate fictional account');
   await expect(page.getByRole('button',{name:'Save identity review'})).toBeDisabled();
   await page.getByRole('checkbox',{name:'I verified this is separate from every existing account.'}).check();
   await page.screenshot({path:testInfo.outputPath('account-setup-'+label+'.png'),fullPage:true});
   await page.getByRole('button',{name:'Save identity review'}).click();
   await expect(page.getByText('Fictional Pool Money · DRW-POOL-MONEY-FICT')).toBeVisible();
   await expect(page.getByText('cash_drawer · Inactive · Draft — opening not established')).toBeVisible();
   expect(writes).toEqual([{key:'pool_money',name:'Fictional Pool Money',code:'DRW-POOL-MONEY-FICT',account_type:'cash_drawer',reason:'Verified separate fictional account',distinct_verified:true}]);
   expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
   actor=2;await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
   await expect(page.getByText('Account changed. Reopen owner setup.')).toBeVisible();
   await expect(page.getByRole('button',{name:'Save identity review'})).toHaveCount(0);
  });
 });
}
test('ordinary staff cannot see owner account setup',async({page})=>{
 let calls=[];
 await page.route('**/api/**',route=>{const path=new URL(route.request().url()).pathname;calls.push(path);
  if(path==='/api/auth/me')return route.fulfill({json:{id:2,role:'staff',username:'fictional-staff',permissions:[]}});
  return route.fulfill({status:404,json:{}});
 });
 await page.goto('/account-setup');await expect(page.getByText('Owner access only.')).toBeVisible();
 expect(calls.some(p=>p.startsWith('/api/account-setup/'))).toBe(false);
});
