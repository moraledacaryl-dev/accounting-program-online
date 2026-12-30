const {test,expect}=require('@playwright/test');

for(const [label,width,height,scale] of [['desktop',1536,864,1.25],['tablet',768,1024,1]]){
 test.describe(label,()=>{
  test.use({viewport:{width,height},deviceScaleFactor:scale});
  test('records a pool receipt once for review, not another POS sale',async({page})=>{
   let active=11,submitted=[],receipts=[];
   await page.route('**/api/**',async route=>{
    const req=route.request(),path=new URL(req.url()).pathname;
    if(path==='/api/auth/me')return route.fulfill({json:{id:active,username:'fictional-reception',full_name:'Fictional Reception',role:'staff',permissions:[]}});
    if(path==='/api/auth/csrf')return route.fulfill({json:{csrf_token:'fixture'}});
    if(!path.startsWith('/api/daily-cash-entry/'))return route.fulfill({status:404,json:{}});
    if(req.headers()['x-daily-cash-operator']!==String(active))return route.fulfill({status:409,json:{detail:'Account changed. Reopen daily cash.'}});
    if(path.endsWith('/today'))return route.fulfill({json:{mode:'staff',business_date:'2026-12-28',
      accounts:[{key:'pool_money',label:'Pool Money',categories:[{key:'pool_sales',label:'Sales (Pool)',type:'Intake'}]}],
      entries:receipts,close_status:'Opening and closing counts held.',online_status:'Online evidence held.',transfer_status:'Use canonical transfer.'}});
    if(path.endsWith('/submit')){
      const body=req.postDataJSON();submitted.push(body);
      const result={id:1,date:body.business_date,account:'pool_money',category:'pool_sales',account_label:'Pool Money',
        category_label:'Sales (Pool)',type:'Intake',amount:'450.00',receipt_no:body.receipt_no,note:body.note,
        pool_adults:body.pool_adults,pool_children:body.pool_children,status:'pending_approval'};
      receipts=[result];return route.fulfill({json:result});
    }
    return route.fulfill({status:404,json:{}});
   });
   await page.goto('/daily-cash-entry');
   await expect(page.getByRole('heading',{name:'Record cash receipt'})).toBeVisible();
   await expect(page.getByText('Fictional Reception',{exact:false})).toBeVisible();
   await expect(page.locator('.sidebar,.section-navigation')).toHaveCount(0);
   await page.getByLabel('Cash account').selectOption('pool_money');
   await page.getByLabel('Category').selectOption('pool_sales');
   await page.getByLabel('Receipt / voucher number').fill('FICT-1');
   await page.getByLabel('Cash received (PHP)').fill('450');
   await page.getByLabel('Paid adults').fill('3');
   await page.getByLabel('Paid children').fill('0');
   await page.getByLabel('Short note').fill('Fictional three adult entries');
   await page.getByRole('button',{name:'Save for owner review'}).click();
   await expect(page.getByText('Awaiting owner review',{exact:true})).toBeVisible();
   expect(submitted).toEqual([{business_date:'2026-12-28',account:'pool_money',category:'pool_sales',amount:'450',receipt_no:'FICT-1',
     note:'Fictional three adult entries',pool_adults:3,pool_children:0}]);
   expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
   active=12;
   await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
   await expect(page.getByText('Account changed. Reopen daily cash.',{exact:true})).toBeVisible();
   await expect(page.getByRole('button',{name:'Save for owner review'})).toHaveCount(0);
   expect(submitted).toHaveLength(1);
  });
 });
}
test('owner proof inputs start blank and independent review is explicit',async({page})=>{
 let writes=[],entries=[{id:1,date:'2026-12-28',account:'pool_money',category:'pool_sales',account_label:'Pool Money',
        category_label:'Sales (Pool)',type:'Intake',amount:'450.00',receipt_no:'FICT-1',note:'Fictional entries',staff:'fictional-reception',
        pool_adults:3,pool_children:0,status:'pending_approval'}];
 await page.route('**/api/**',route=>{
   const req=route.request(),path=new URL(req.url()).pathname;
   if(path==='/api/auth/me')return route.fulfill({json:{id:1,username:'fictional-owner',role:'owner',permissions:[]}});
   if(path==='/api/auth/csrf')return route.fulfill({json:{csrf_token:'fixture'}});
   if(path.endsWith('/daily-cash-entry/today'))return route.fulfill({json:{mode:'owner',business_date:'2026-12-28',entries,categories:[]}});
   if(path.endsWith('/daily-cash-entry/owner/1/review')){
     writes.push(req.postDataJSON());entries=[];return route.fulfill({json:{status:'approved'}});
   }
   return route.fulfill({status:404,json:{}});
 });
 await page.goto('/daily-cash-entry');
 await expect(page.getByRole('heading',{name:'Pending confirmation'})).toBeVisible();
 await page.getByRole('button',{name:'Review',exact:true}).click();
 await page.getByLabel('Decision',{exact:true}).selectOption('approve');
 await expect(page.getByLabel('Actual receipt number')).toHaveValue('');
 await expect(page.getByLabel('Actual amount (PHP)')).toHaveValue('');
 await expect(page.getByLabel('Verified paid adults')).toHaveValue('');
 await expect(page.getByLabel('Verified paid children')).toHaveValue('');
 await page.getByLabel('Actual receipt number').fill('FICT-1');
 await page.getByLabel('Actual amount (PHP)').fill('450');
 await page.getByLabel('Verified paid adults').fill('3');
 await page.getByLabel('Verified paid children').fill('0');
 await page.getByLabel('Review reason').fill('Compared fictional physical receipt');
 await page.getByRole('button',{name:'Save review'}).click();
 await expect(page.getByText('No receipts awaiting review.')).toBeVisible();
 expect(writes).toEqual([{decision:'approve',receipt_no:'FICT-1',amount:'450',reason:'Compared fictional physical receipt',pool_adults:3,pool_children:0}]);
});

test('tablet keeps cash direction clear when switching accounts and reviewing receipts',async({page})=>{
  await page.setViewportSize({width:820,height:1024});
  const accounts=[
    {key:'reception_drawer',label:'Reception Drawer',categories:[{key:'donations',label:'Donations',type:'Intake'}]},
    {key:'vault',label:'Vault',categories:[{key:'utilities',label:'Utilities',type:'Expense'}]},
  ];
  const entries=accounts.map(({label,categories:[c]},id)=>({id:id+1,account_label:label,category_label:c.label,
    type:c.type,receipt_no:'TEST-'+id,amount:'125.00',status:'pending_approval'}));
  const writes=[];
  await page.route('**/api/**',route=>{
    const req=route.request(),path=new URL(req.url()).pathname;
    if(req.method()!=='GET'){writes.push(path);return route.abort();}
    if(path==='/api/auth/me')return route.fulfill({json:{id:11,username:'fictional',role:'staff',permissions:[]}});
    if(path==='/api/daily-cash-entry/today')return route.fulfill({json:{mode:'staff',business_date:'2026-12-28',accounts,entries}});
    return route.fulfill({status:404,json:{}});
  });
  await page.goto('/daily-cash-entry');
  await page.getByLabel('Cash account').selectOption('vault');
  await page.getByLabel('Category').selectOption('utilities');
  await page.getByLabel('Cash paid (PHP)').fill('125');
  await page.getByLabel('Cash account').selectOption('reception_drawer');
  await expect(page.getByLabel('Category')).toHaveValue('');
  await expect.soft(page.getByLabel('Cash amount (PHP)')).toHaveValue('125',{timeout:2000});
  await page.getByLabel('Category').selectOption('donations');
  await expect(page.getByLabel('Cash received (PHP)')).toHaveValue('125');
  await expect.soft(page.getByRole('article').filter({hasText:'TEST-0'})).toContainText('Cash received',{timeout:2000});
  await expect.soft(page.getByRole('article').filter({hasText:'TEST-1'})).toContainText('Cash paid',{timeout:2000});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  expect(writes).toEqual([]);
});
