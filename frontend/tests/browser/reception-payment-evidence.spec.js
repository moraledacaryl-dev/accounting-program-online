const {test,expect}=require('@playwright/test');

const path='/api/reception-payment-observations';
const demo={id:108,payment_date:'2026-12-26',method:'gcash',amount:'12345.67',
  issuer_receipt_no:'FICT-RECEIPT-108',online_reference:'FICT-VERY-LONG-ONLINE-REFERENCE-ONE-TWO-THREE',
  booking_reference:'FICT-BOOKING-123',folio_reference:'FICT-FOLIO-123',note:'Fictional note',
  has_photo:true,status:'unconfirmed',revision:1,actor_id:11,canonical_staff_id:'101',
  actor_display_name:'Fictional Reception Staff With a Very Long Display Name',review_history:[],
  has_candidate_duplicate:false,existing_payment_candidates:[]};
async function fixture(page,{role='front_desk',denied=false,failOnce=false}={}){
  let calls=[],submitted=[];
  let record={...demo};
  await page.route('**/api/**',async route=>{
    const req=route.request(),url=new URL(req.url()),p=url.pathname;
    let body=[];
    if(p==='/api/auth/me')body={id:role==='owner'?12:11,role,username:'fictional-user',full_name:'Fictional User',permissions:role==='owner'?['*']:['dashboard.view']};
    if(p==='/api/auth/csrf')body={csrf_token:'fixture-csrf'};
    if(p.startsWith(path)){
      calls.push({method:req.method(),p,query:url.search});
      if(denied)return route.fulfill({status:403,contentType:'application/json',body:JSON.stringify({detail:'Synthetic unavailable'})});
      if(p===path+'/own'||p===path+'/owner')body=[record];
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
  return {calls,submitted};
}

for(const viewport of [{width:1920,height:1080},{width:1536,height:864},{width:820,height:1180},{width:390,height:844}]){
  test('named staff payment evidence form uses existing drawer at '+viewport.width,async({page})=>{
    const f=await fixture(page);
    await page.setViewportSize(viewport);
    await page.goto('/reception-payments');
    await expect(page.getByRole('heading',{name:'My payment evidence'})).toBeVisible();
    await expect(page.getByText('₱12,345.67',{exact:true})).toBeVisible();
    await expect(page.getByRole('heading',{name:'Pending Confirmation'})).toHaveCount(0);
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
