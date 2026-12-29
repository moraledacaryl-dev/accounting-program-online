const {test,expect}=require('@playwright/test');
test('owner reviews exact named staff and explicitly selected boxes, no activation',async({page})=>{
 let actor=1,writes=[],drafts=[];
 const data={profiles:[{key:'reception',label:'Reception',account_keys:['reception_drawer','pool_money'],online_receipts_allowed:true}],
 users:[{id:11,username:'fictional-reception',full_name:'Fictional Reception',password_change_required:true,zero_generic_roles:true,reviewed:false}],
 canonical:[{staff_id:'101',employee_code:'EMP-F1',name:'Fictional Reception',profiles:['reception'],reviewed:false}],
 accounts:{reception_drawer:{ready:true}},flags_enabled:{manual_cash:false,custody:false,online_receipts:false}};
 await page.route('**/api/**',async route=>{
  const req=route.request(),path=new URL(req.url()).pathname;
  if(path==='/api/auth/me')return route.fulfill({json:{id:actor,username:'fictional-owner',role:'owner',permissions:['cashflow.view']}});
  if(path==='/api/auth/csrf')return route.fulfill({json:{csrf_token:'fixture'}});
  if(!path.startsWith('/api/staff-scope-setup/'))return route.fulfill({status:404,json:{}});
  if(req.headers()['x-staff-scope-operator']!==String(actor))return route.fulfill({status:409,json:{}});
  if(path.endsWith('/readiness'))return route.fulfill({json:{...data,drafts}});
  const p=req.postDataJSON();writes.push(p);drafts=[{id:1,username:'fictional-reception',employee_code:'EMP-F1',profile:'reception',canonical_staff_id:'101',online_receipts:true,current_identity:'Matches Accounting and imported Staff record',online_link:'Named link missing',state:'Review only — no access granted',blockers:['Staff first-login password change required.']}];return route.fulfill({json:drafts[0]});
 });
 await page.goto('/staff-scope-setup');await expect(page.getByRole('heading',{name:'Named staff readiness'})).toBeVisible();
 await page.getByLabel('Accounting login').selectOption('11');
 await page.getByLabel('Canonical Staff').selectOption('101');
 await page.getByLabel('Department duties').selectOption('reception');
 await expect(page.getByRole('checkbox',{name:'pool money · Not ready'})).not.toBeChecked();
 await page.getByRole('checkbox',{name:'reception drawer · Ready mapping'}).check();
 await page.getByRole('checkbox',{name:'Request online receipt evidence'}).check();
 await page.getByLabel('Review reason').fill('Matched fictional employee');
 await expect(page.getByRole('button',{name:'Save scope review'})).toBeDisabled();
 await page.getByRole('checkbox',{name:'I verified these are the same named employee and approved duties.'}).check();
 await page.getByRole('checkbox',{name:'pool money · Not ready'}).check();
 await expect(page.getByRole('checkbox',{name:'I verified these are the same named employee and approved duties.'})).not.toBeChecked();
 await expect(page.getByRole('button',{name:'Save scope review'})).toBeDisabled();
 await page.getByRole('checkbox',{name:'pool money · Not ready'}).uncheck();
 await page.getByRole('checkbox',{name:'I verified these are the same named employee and approved duties.'}).check();
 await page.getByRole('checkbox',{name:'Request physical cash counts'}).check();
 await expect(page.getByRole('checkbox',{name:'I verified these are the same named employee and approved duties.'})).not.toBeChecked();
 await page.getByRole('checkbox',{name:'Request physical cash counts'}).uncheck();
 await page.getByRole('checkbox',{name:'reception drawer · Ready mapping'}).uncheck();
 await expect(page.getByRole('checkbox',{name:'I verified these are the same named employee and approved duties.'})).toBeDisabled();
 await page.getByRole('checkbox',{name:'reception drawer · Ready mapping'}).check();
 await page.getByRole('checkbox',{name:'I verified these are the same named employee and approved duties.'}).check();
 await page.getByLabel('Review reason').fill('Updated evidence');
 await expect(page.getByRole('checkbox',{name:'I verified these are the same named employee and approved duties.'})).not.toBeChecked();
 await page.getByLabel('Review reason').fill('Matched fictional employee');
 await page.getByRole('checkbox',{name:'I verified these are the same named employee and approved duties.'}).check();
 expect(writes).toHaveLength(0);
 await page.getByRole('button',{name:'Save scope review'}).click();
 await expect(page.getByText('fictional-reception · Review only — no access granted')).toBeVisible();
 expect(writes).toEqual([{local_user_id:11,canonical_staff_id:'101',profile:'reception',account_keys:['reception_drawer'],manual_cash:false,custody:false,online_receipts:true,reason:'Matched fictional employee',identity_verified:true}]);
 await expect(page.getByText('Online receipts · Named link missing')).toBeVisible();
 await expect(page.getByText('Staff first-login password change required.')).toBeHidden();
 await page.setViewportSize({width:390,height:844});
 await page.getByText('At the time of review').click();
 await expect(page.getByText('Staff first-login password change required.')).toBeVisible();
 await expect(page.getByText('Identity · Matches Accounting and imported Staff record')).toBeVisible();
 expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
 expect(writes).toHaveLength(1);
 actor=2;await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
 await expect(page.getByText('Account changed. Reopen staff scope review.')).toBeVisible();
 await expect(page.getByRole('button',{name:'Save scope review'})).toHaveCount(0);
 await expect(page.getByText('Online receipts · Named link missing')).toHaveCount(0);
});
