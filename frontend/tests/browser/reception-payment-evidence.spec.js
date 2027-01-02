const {test,expect}=require('@playwright/test');

const path='/api/reception-payment-observations';
const demo={id:108,payment_date:'2026-12-26',method:'gcash',amount:'12345.67',
  issuer_receipt_no:'FICT-RECEIPT-108',online_reference:'FICT-VERY-LONG-ONLINE-REFERENCE-ONE-TWO-THREE',
  booking_reference:'FICT-BOOKING-123',folio_reference:'FICT-FOLIO-123',note:'Fictional note',
  has_photo:true,status:'unconfirmed',revision:1,actor_id:11,canonical_staff_id:'101',
  actor_display_name:'Fictional Reception Staff With a Very Long Display Name',review_history:[],
  has_candidate_duplicate:false,existing_payment_candidates:[]};
async function fixture(page,{role='front_desk',denied=false,failOnce=false,labels=false}={}){
  let calls=[],submitted=[];
  let actor=role==='owner'?12:11;
  let record={...demo};
  await page.route('**/api/**',async route=>{
    const req=route.request(),url=new URL(req.url()),p=url.pathname;
    let body=[];
    if(p==='/api/auth/me')body={id:actor,role,username:'fictional-user',full_name:'Fictional User',permissions:role==='owner'?['*']:[]};
    if(p==='/api/auth/csrf')body={csrf_token:'fixture-csrf'};
    if(p.startsWith(path)){
      calls.push({method:req.method(),p,query:url.search});
      if(req.headers()['x-payment-operator']!==String(actor))return route.fulfill({status:409,json:{detail:'Account changed. Reopen payment evidence.'}});
      if(denied)return route.fulfill({status:403,contentType:'application/json',body:JSON.stringify({detail:'Synthetic unavailable'})});
      if(p===path+'/own'||p===path+'/owner')body=[record];
      if(p===path+'/destinations')body={required:labels,destinations:labels?[{key:'owner_gcash',label:'Owner GCash',method:'gcash'},{key:'dad_gcash',label:"Dad's GCash",method:'gcash'},{key:'owner_bpi',label:'Owner BPI',method:'bank_transfer'},{key:'metrobank',label:'Metrobank',method:'bank_transfer'},{key:'pnb',label:'PNB',method:'bank_transfer'}]:[]};
      if(p===path+'/owner/108')body=record;
      if(p===path+'/owner/destinations')body=[{id:501,code:'DEMO-GCASH',name:'Fictional GCash destination',method:'gcash'},{id:502,code:'DEMO-BANK',name:'Fictional bank destination',method:'bank_transfer'}];
      if(p===path+'/submit'){
        submitted.push(req.postDataJSON());
        if(failOnce&&submitted.length===1)return route.fulfill({status:503,contentType:'application/json',body:'{"detail":"Synthetic retry needed"}'});
        body={...record,id:109};
      }
      if(p===path+'/owner/108/review'){
        submitted.push(req.postDataJSON());
        record={...record,status:submitted.at(-1).action==='flag'?'discrepancy':'received_pending_posting',revision:2,
          review_history:[{revision:2,reviewer_id:12,action:submitted.at(-1).action,reason:submitted.at(-1).reason}]};
        body=record;
      }
    }
    return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(body)});
  });
  return {calls,submitted,switchActor:()=>{actor=14;}};
}

for(const viewport of [{width:1920,height:1080},{width:1536,height:864},{width:820,height:1180},{width:390,height:844}]){
  test('named staff payment evidence form uses existing drawer at '+viewport.width,async({page})=>{
    const f=await fixture(page);
    await page.setViewportSize(viewport);
    await page.goto('/reception-payments');
    await expect(page.getByRole('heading',{name:'My payment evidence'})).toBeVisible();
    await expect(page.getByText('₱12,345.67',{exact:true})).toBeVisible();
    await expect(page.getByRole('heading',{name:'Pending Confirmation'})).toHaveCount(0);
    await expect(page.locator('.app-shell,.sidebar,.section-navigation,.topbar,.profile-menu-wrap')).toHaveCount(0);
    await expect(page.getByRole('searchbox')).toHaveCount(0);
    await page.getByRole('button',{name:'Record payment',exact:true}).click();
    const drawer=page.getByRole('dialog',{name:'Record payment'});
    await expect(drawer.getByLabel('Receipt number',{exact:true})).toBeVisible();
    await expect(drawer.getByLabel('Online reference',{exact:true})).toBeVisible();
    const cashOption=drawer.getByRole('option',{name:'Cash (not available yet)'});
    await expect(cashOption).toHaveAttribute('disabled','');
    expect(await cashOption.evaluate(option=>option.disabled)).toBe(true);
    await drawer.getByLabel('Payment source',{exact:true}).selectOption('pos');
    await expect(drawer.getByRole('link',{name:'Open POS'})).toBeVisible();
    await expect(drawer.getByRole('button',{name:'Save for review'})).toBeDisabled();
    await drawer.getByLabel('Payment source',{exact:true}).selectOption('manual');
    await expect(drawer.getByLabel('Receipt photo',{exact:true})).toBeVisible();
    await expect(drawer.getByLabel('Missing reference reason',{exact:true})).toBeVisible();
    await drawer.getByLabel('Online reference',{exact:true}).fill('FICT-ONLINE-NEW');
    await expect(drawer.getByLabel('Missing reference reason',{exact:true})).toHaveCount(0);
    await expect(drawer.getByLabel('Booking reference',{exact:true})).toBeVisible();
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
    expect(f.submitted).toHaveLength(0);
    expect(f.calls.some(x=>x.p===path+'/owner/destinations')).toBe(false);
  });
}

test('staff retry retains request key and never invents receipt or posts funds',async({page})=>{
  const f=await fixture(page,{failOnce:true});
  await page.goto('/reception-payments');
  await page.getByRole('button',{name:'Record payment',exact:true}).click();
  const drawer=page.getByRole('dialog',{name:'Record payment'});
  await drawer.getByLabel('Amount (PHP)',{exact:true}).fill('250.23');
  await drawer.getByLabel('Online reference',{exact:true}).fill('FICT-RETRY-01');
  await drawer.getByLabel('Booking reference',{exact:true}).fill('FICT-BOOK-123');
  await drawer.getByRole('button',{name:'Save for review'}).click();
  await expect(drawer.getByText('Synthetic retry needed',{exact:true})).toBeVisible();
  await drawer.getByRole('button',{name:'Save for review'}).click();
  await expect(page.getByText('Saved for owner review. Not yet confirmed.',{exact:true})).toBeVisible();
  expect(f.submitted).toHaveLength(2);
  expect(f.submitted[0]).toEqual(f.submitted[1]);
  expect(f.submitted[0]).toMatchObject({method:'gcash',amount:'250.23',issuer_receipt_no:null,online_reference:'FICT-RETRY-01',booking_reference:'FICT-BOOK-123',source:'manual'});
  expect(Object.keys(f.submitted[0])).not.toContain('actor_id');
  expect(Object.keys(f.submitted[0])).not.toContain('auto_post_accounting');
});

test('exact owner confirmation uses independent credit evidence, not staff amount autofill',async({page})=>{
  const f=await fixture(page,{role:'owner'});
  await page.setViewportSize({width:390,height:844});
  await page.goto('/reception-payments');
  await expect(page.getByRole('heading',{name:'Pending Confirmation'})).toBeVisible();
  await expect(page.locator('.app-shell .sidebar')).toHaveCount(1);
  await expect(page.getByText(demo.actor_display_name,{exact:true})).toBeVisible();
  await page.getByLabel('Method filter',{exact:true}).selectOption('gcash');
  await expect.poll(()=>f.calls.some(x=>x.query.includes('method=gcash'))).toBe(true);
  await page.getByRole('button',{name:'Review',exact:true}).click();
  const drawer=page.getByRole('dialog',{name:'Payment confirmation'});
  await expect(drawer.getByRole('link',{name:'Open receipt photo'})).toBeVisible();
  await expect(drawer.getByLabel('Actual credit reference',{exact:true})).toHaveValue('');
  const accounts=drawer.getByLabel('Receiving account',{exact:true});
  await expect(accounts).toHaveValue('');
  await expect(accounts.getByRole('option',{name:'Fictional bank destination · DEMO-BANK'})).toHaveCount(0);
  await accounts.selectOption('501');
  await expect(drawer.getByLabel('Actual credit date',{exact:true})).toHaveValue('');
  await expect(drawer.getByLabel('Actual credit amount',{exact:true})).toHaveValue('');
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
  await drawer.getByLabel('Actual credit reference',{exact:true}).fill(demo.online_reference);
  await drawer.getByLabel('Actual credit amount',{exact:true}).fill(demo.amount);
  await drawer.getByLabel('Actual credit date',{exact:true}).fill(demo.payment_date);
  await drawer.getByLabel('Review reason',{exact:true}).fill('Fictional bank evidence independently checked');
  await drawer.getByRole('button',{name:'Save review',exact:true}).click();
  await expect(page.getByText('Credit confirmed; accounting posting is still pending.',{exact:true})).toBeVisible();
  await expect(page.locator('tbody').getByText('Received • posting pending',{exact:true})).toBeVisible();
  expect(f.submitted[0]).toEqual({expected_revision:1,action:'confirm_online_credit',reason:'Fictional bank evidence independently checked',credit_date:demo.payment_date,credit_amount:demo.amount,credit_reference:demo.online_reference,receiving_account_id:501,existing_transaction_id:null});
});

for(const role of ['front_desk','owner','admin']){
  test('unavailable scope does not expose payment evidence to '+role,async({page})=>{
    const f=await fixture(page,{role,denied:true});
    await page.goto('/reception-payments');
    await expect(page.getByText('This work area is unavailable for your account.',{exact:true})).toBeVisible();
    await expect(page.getByRole('button',{name:'Record payment'})).toHaveCount(0);
    await expect(page.getByRole('button',{name:'Review',exact:true})).toHaveCount(0);
    await expect(page.locator('.sidebar a[href="/reception-payments"]')).toHaveCount(0);
    await expect(page.getByText(demo.online_reference,{exact:true})).toHaveCount(0);
    expect(f.submitted).toEqual([]);
  });
}

const drawerFixture = { business_date:'2026-12-27',currency:'PHP',opening_ledger:'100.0000',
  money_in:'25.0000',money_out:'3.0000',transfer_in:'0.0000',transfer_out:'0.0000',expected_cash:'122.0000',
  counted_cash:null,variance:null,reconciliation_status:'open',source_updated_at:null,retrieved_at:'2026-12-27T01:00:00Z' };
for(const target of ['/reception-transactions','/reception-payments']){
  for(const signedInInitially of [false,true]){
    test('mandatory first password preserves exact direct route '+target+' signed in='+signedInInitially,async({page})=>{
      let authenticated=signedInInitially,required=true;
      const calls=[];
      const destination=target==='/reception-transactions'?'/api/reception-transactions/daily-drawer-summary':path+'/own';
      const user=()=>({id:11,username:'fictional-reception',role:'staff',permissions:[],must_change_password:required});
      await page.route('**/api/**',async route=>{
        const req=route.request(), p=new URL(req.url()).pathname;
        calls.push([req.method(),p,required]);
        if(p==='/api/auth/me')return route.fulfill({status:authenticated?200:401,json:authenticated?user():{detail:'Authentication required'}});
        if(p==='/api/auth/login'){authenticated=true;return route.fulfill({json:{user:user()}});}
        if(p==='/api/auth/csrf')return route.fulfill({json:{csrf_token:'synthetic-testid'}});
        if(p==='/api/auth/change-password'){required=false;return route.fulfill({json:{ok:true}});}
        if(p===path+'/destinations'&&authenticated&&!required)return route.fulfill({json:{required:false,destinations:[]}});
        if(p===destination && authenticated && !required)return route.fulfill({json:target==='/reception-transactions'?drawerFixture:[demo]});
        return route.fulfill({status:403,json:{detail:'Unexpected or unauthorized request'}});
      });
      await page.goto(target);
      if(!signedInInitially){
        await expect(page).toHaveURL(/\/login\?next=/);
        await page.getByLabel('Username',{exact:true}).fill('fictional-reception');
        await page.locator('input[autocomplete="current-password"]').fill('fixture-temporary-password');
        await page.getByRole('button',{name:'Sign in',exact:true}).click();
      }
      await expect(page).toHaveURL(/\/change-password\?next=/);
      expect(new URL(page.url()).searchParams.get('next')).toBe(target);
      await expect(page.getByRole('heading',{name:'Choose your password'})).toBeVisible();
      expect(calls.some(([,p])=>p===destination)).toBe(false);
      await page.locator('input[autocomplete="current-password"]').fill('fixture-temporary-password');
      await page.locator('input[autocomplete="new-password"]').nth(0).fill('fixture-personal-password');
      await page.locator('input[autocomplete="new-password"]').nth(1).fill('fixture-personal-password');
      await page.getByRole('button',{name:'Save password & continue'}).click();
      await expect(page).toHaveURL(new RegExp(target+'$'));
      await expect(page.getByRole('heading',{name:target==='/reception-transactions'?'Reception Transactions':'My payment evidence'})).toBeVisible();
      await expect(page.locator('.app-shell,.sidebar,.section-navigation,.topbar,.profile-menu-wrap')).toHaveCount(0);
      expect(calls.filter(([,p])=>p===destination).every(([method,,wasRequired])=>method==='GET'&&!wasRequired)).toBe(true);
      expect(calls.some(([,p])=>p===path+'/owner/destinations')).toBe(false);
      expect(calls.filter(([method])=>method==='POST').map(([,p])=>p)).toEqual(signedInInitially?['/api/auth/change-password']:['/api/auth/login','/api/auth/change-password']);
    });
  }
}
for(const invalid of ['/reception-payments?booking=123','/reception-payments#review','//example.invalid','https://example.invalid','/login?next=/reception-payments','/change-password?next=/reception-payments','/\\example.invalid']){
  test('invalid next does not survive first-login gate '+invalid,async({page})=>{
    let signedIn=false,required=true;
    await page.route('**/api/**',route=>{
      const p=new URL(route.request().url()).pathname;
      if(p==='/api/auth/me')return route.fulfill({status:signedIn?200:401,json:signedIn?{id:11,username:'fictional',role:'staff',permissions:required?[]:['dashboard.view'],must_change_password:required}:{detail:'Not signed in'}});
      if(p==='/api/auth/login'){signedIn=true;return route.fulfill({json:{user:{must_change_password:true}}});}
      if(p==='/api/auth/csrf')return route.fulfill({json:{csrf_token:'synthetic'}});
      if(p==='/api/auth/change-password'){required=false;return route.fulfill({json:{ok:true}});}
      return route.fulfill({json:[]});
    });
    await page.goto('/login?next='+encodeURIComponent(invalid));
    await page.getByLabel('Username',{exact:true}).fill('fictional');
    await page.locator('input[autocomplete="current-password"]').fill('fixture-temporary-password');
    await page.getByRole('button',{name:'Sign in',exact:true}).click();
    await expect(page).toHaveURL(/\/change-password$/);
    await page.locator('input[autocomplete="current-password"]').fill('fixture-temporary-password');
    await page.locator('input[autocomplete="new-password"]').nth(0).fill('fixture-personal-password');
    await page.locator('input[autocomplete="new-password"]').nth(1).fill('fixture-personal-password');
    await page.getByRole('button',{name:'Save password & continue'}).click();
    await expect(page).toHaveURL(/\/dashboard$/);
  });
}

test('shared tab hides portal and old payment data when the named account changes',async({page})=>{
  const f=await fixture(page);
  await page.goto('/reception-payments');
  await page.getByRole('button',{name:'Record payment',exact:true}).click();
  const drawer=page.getByRole('dialog',{name:'Record payment'});
  await drawer.getByLabel('Amount (PHP)',{exact:true}).fill('250.23');
  await drawer.getByLabel('Online reference',{exact:true}).fill('FICT-PRIVATE-DRAFT');
  f.switchActor();
  await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
  await expect(page.getByText('Account changed. Reopen payment evidence.',{exact:true})).toBeVisible();
  await expect(drawer).toHaveCount(0);
  await expect(page.getByText(demo.online_reference,{exact:true})).toHaveCount(0);
  expect(f.submitted).toHaveLength(0);
});
test('stale mutation cannot save under a different shared-device account',async({page})=>{
  const f=await fixture(page);
  await page.goto('/reception-payments');
  await page.getByRole('button',{name:'Record payment',exact:true}).click();
  const drawer=page.getByRole('dialog',{name:'Record payment'});
  await drawer.getByLabel('Amount (PHP)',{exact:true}).fill('250.23');
  await drawer.getByLabel('Online reference',{exact:true}).fill('FICT-PRIVATE-DRAFT');
  f.switchActor();
  await drawer.getByRole('button',{name:'Save for review'}).click();
  await expect(page.getByText('Account changed. Reopen payment evidence.',{exact:true})).toBeVisible();
  await expect(drawer).toHaveCount(0);
  expect(f.submitted).toHaveLength(0);
});


test('staff selects only the friendly reported account, never a private account ID or code',async({page})=>{
  const f=await fixture(page,{labels:true});
  await page.goto('/reception-payments');
  await page.getByRole('button',{name:'Record payment',exact:true}).click();
  const drawer=page.getByRole('dialog',{name:'Record payment'});
  const options=drawer.getByLabel('Reported receiving account');
  await expect(options).toHaveValue('');
  await expect(options.getByRole('option')).toHaveCount(6);
  await expect(drawer.getByLabel('Payment method')).toHaveCount(0);
  await expect(drawer.getByRole('button',{name:'Save for review'})).toBeDisabled();
  await options.selectOption('dad_gcash');
  await drawer.getByLabel('Amount (PHP)',{exact:true}).fill('250.23');
  await drawer.getByLabel('Online reference',{exact:true}).fill('FICT-RETRY-01');
  await drawer.getByRole('button',{name:'Save for review'}).click();
  await expect(page.getByText('Saved for owner review. Not yet confirmed.',{exact:true})).toBeVisible();
  expect(f.submitted[0]).toMatchObject({reported_destination_key:'dad_gcash',method:'gcash'});
  expect(Object.keys(f.submitted[0])).not.toContain('receiving_account_id');
  expect(Object.keys(f.submitted[0])).not.toContain('reported_destination_account_code');
});

test('Reception drawer exposes only approved local destinations and clears on account switch', async ({page}, testInfo)=>{
  let changed=false;
  await page.route('**/api/**', route=>{
    const req=route.request(), p=new URL(req.url()).pathname;
    if(p==='/api/auth/me')return route.fulfill({json:{id:11,username:'fictional',role:'staff',permissions:[]}});
    if(p==='/api/reception-transactions/daily-drawer-summary'){
      expect(req.headers()['x-reception-operator']).toBe('11');
      return changed ? route.fulfill({status:409,json:{detail:'Changed'}}) :
        route.fulfill({json:{...drawerFixture,workflows:['counts','cash','online','https://invalid.example']}});
    }
    return route.fulfill({status:403,json:{}});
  });
  await page.setViewportSize({width:390,height:844});
  await page.goto('/reception-transactions');
  const links=page.getByRole('navigation',{name:'Reception tasks'}).getByRole('link');
  await expect(links).toHaveCount(3);
  expect(await links.evaluateAll(items=>items.map(a=>a.getAttribute('href'))))
    .toEqual(['/cash-custody','/daily-cash-entry','/reception-payments']);
  for (const [width,height] of [[390,844],[820,1180],[1536,864],[1920,1080]]) {
    await page.setViewportSize({width,height});
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await page.screenshot({path:testInfo.outputPath('fictional-drawer-'+width+'.png'),fullPage:true});
  }
  changed=true;
  await page.getByRole('button',{name:'Refresh drawer'}).click();
  await expect(page.getByText('Account changed. Reopen Reception Transactions.')).toBeVisible();
  await expect(links).toHaveCount(0);
  await expect(page.getByText('Opening ledger balance')).toHaveCount(0);
});


test('Reception drawer holds internally inconsistent ledger or physical count and preserves verified zero', async ({page})=>{
  let summary={...drawerFixture};
  await page.route('**/api/**',route=>{
    const p=new URL(route.request().url()).pathname;
    if(p==='/api/auth/me')return route.fulfill({json:{id:11,username:'fictional',role:'staff',permissions:[]}});
    if(p==='/api/reception-transactions/daily-drawer-summary')return route.fulfill({json:summary});
    return route.fulfill({status:403,json:{}});
  });
  await page.goto('/reception-transactions');
  await expect(page.getByText('Current ledger summary')).toBeVisible();
  await expect(page.getByText('Opening ledger balance')).toBeVisible();
  async function refresh(value){
    summary=value;
    await page.getByRole('button',{name:'Refresh drawer'}).click();
  }
  for(const contradictory of [
    {...drawerFixture,expected_cash:'123.0000'},
    {...drawerFixture,money_out:'-3.0000',expected_cash:'128.0000'},
    {...drawerFixture,counted_cash:'120.0000',variance:'-2.0000'},
    {...drawerFixture,reconciliation_status:'closed'},
    {...drawerFixture,reconciliation_status:'closed',counted_cash:'120.0000',variance:'0.0000',
      source_updated_at:'2026-12-27T01:00:00Z'},
  ]){
    await refresh(contradictory);
    await expect(page.getByRole('status').filter({hasText:'Unavailable'})).toBeVisible();
    await expect(page.getByText('Opening ledger balance')).toHaveCount(0);
  }
  const zero={...drawerFixture,opening_ledger:'0.0000',money_in:'0.0000',money_out:'0.0000',
    expected_cash:'0.0000',counted_cash:'0.0000',variance:'0.0000',reconciliation_status:'closed',
    source_updated_at:'2026-12-27T01:00:00Z'};
  await refresh(zero);
  await expect(page.getByText('Current ledger summary')).toBeVisible();
  await expect(page.locator('dt').filter({hasText:'Closed physical cash count'}).locator('..').locator('dd')).toHaveText('PHP 0.0000');
});
