const {test,expect}=require('@playwright/test');
const path='/api/reception-payment-observations';
for (const rated of [false,true]) test('Reception reports Pool purpose and owner checks credit, tariff '+(rated?'on':'off'),async({page})=>{
  let role='front_desk',id=11,writes=[],record=null;
  const today=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Manila'}).format(new Date());
  const current={effective_from:today,revision:9,adult_centavos:15000,child_centavos:10000};
  const options=[{key:'owner_gcash',label:'Owner GCash',method:'gcash'},{key:'dad_gcash',label:"Dad's GCash",method:'gcash'},{key:'owner_bpi',label:'Owner BPI',method:'bank_transfer'},{key:'metrobank',label:'Metrobank',method:'bank_transfer'},{key:'pnb',label:'PNB',method:'bank_transfer'}];
  await page.route('**/api/**',route=>{
    const req=route.request(),p=new URL(req.url()).pathname;
    if(p==='/api/auth/me')return route.fulfill({json:{id,role,username:'fictional-user',full_name:'Fictional user',permissions:role==='owner'?['*']:[]}});
    if(p==='/api/auth/csrf')return route.fulfill({json:{csrf_token:'fixture'}});
    if(!p.startsWith(path))return route.fulfill({status:404,json:{}});
    if(req.headers()['x-payment-operator']!==String(id))return route.fulfill({status:409,json:{detail:'Account changed'}});
    if(p===path+'/destinations')return route.fulfill({json:{required:true,destinations:options,pool_purpose_enabled:true,pool_tariff:rated?{day:today,current}:undefined}});
    if(p===path+'/owner/destinations')return route.fulfill({json:[{id:501,code:'FICT-GCASH',name:'Fictional Wallet',method:'gcash',friendly_label:'Owner GCash'}]});
    if(p===path+'/own'||p===path+'/owner')return route.fulfill({json:record?[record]:[]});
    if(p===path+'/submit'){const b=req.postDataJSON();writes.push(b);record={...b,id:7,status:'unconfirmed',revision:1,reported_destination_label:'Owner GCash',actor_display_name:'Fictional Reception',reported_destination_account_id:501,reported_destination_account_code:'FICT-GCASH',has_photo:false,review_history:[],existing_payment_candidates:[]};return route.fulfill({json:record});}
    if(p===path+'/owner/7')return route.fulfill({json:{...record,pool_tariff:rated?
      {...current,expected_centavos:45000,received_centavos:45000,kind:'standard'}:undefined}});
    if(p===path+'/owner/7/review'){writes.push(req.postDataJSON());record={...record,status:'received_pending_posting',pool_evidence_status:'received_pending_canonical',revision:2};return route.fulfill({json:record});}
    return route.fulfill({status:404,json:{}});
  });
  await page.setViewportSize(rated?{width:390,height:844}:{width:820,height:1180});
  await page.goto('/reception-payments');
  await page.getByRole('button',{name:'Record payment',exact:true}).click();
  const form=page.getByRole('dialog',{name:'Record payment'});
  await form.getByLabel('Amount (PHP)',{exact:true}).fill('450');
  await form.getByLabel('Reported receiving account').selectOption('owner_gcash');
  await form.getByLabel('Payment purpose').selectOption('pool');
  const day=await form.getByLabel('Payment date',{exact:true}).inputValue();
  await form.getByLabel('Paid adults',{exact:true}).fill('3');
  await form.getByLabel('Paid children',{exact:true}).fill('0');
  await form.getByLabel('Receipt number',{exact:true}).fill('FICT-POOL-7');
  await form.getByLabel('Online reference',{exact:true}).fill('FICT-GCASH-7');
  await expect(form.getByLabel('Booking reference',{exact:true})).toHaveCount(0);
  if(rated){
    await expect(form.getByText('Standard total ₱450.00')).toBeVisible();
    await form.getByLabel('Amount (PHP)',{exact:true}).fill('400');
    await expect(form.getByLabel('Reason for difference')).toBeVisible();
    await form.getByLabel('Amount (PHP)',{exact:true}).fill('450');
    expect(await form.evaluate(node=>node.scrollWidth<=node.clientWidth+1)).toBe(true);
  }
  await form.getByRole('button',{name:'Save for review'}).click();
  await expect(page.getByText('Saved for owner review. Not yet confirmed.')).toBeVisible();
  expect(writes[0]).toMatchObject({payment_purpose:'pool',pool_adults:3,pool_children:0,pool_service_date:day,amount:'450',method:'gcash'});
  if(rated){
    expect(writes[0]).toMatchObject({tariff_revision:9,tariff_exception:null});
    await page.setViewportSize({width:1920,height:1080});
  }
  role='owner';id=12;await page.goto('/reception-payments?pool_day='+day);
  await expect(page.getByLabel('From date')).toHaveValue(day);
  await expect(page.getByLabel('To date')).toHaveValue(day);
  await page.getByRole('button',{name:'Review',exact:true}).click();
  const owner=page.getByRole('dialog',{name:'Payment confirmation'});
  if(rated)await expect(owner.getByText(/Standard ₱450.00 · Rate matches/)).toBeVisible();
  await expect(owner.getByLabel('Verified paid adults')).toHaveValue('');
  await expect(owner.getByLabel('Verified paid children')).toHaveValue('');
  await expect(owner.getByLabel('Original Pool receipt number')).toHaveValue('');
  await owner.getByLabel('Actual credit date').fill(day);
  await owner.getByLabel('Actual credit amount').fill('450');
  await owner.getByLabel('Receiving account',{exact:true}).selectOption('501');
  await owner.getByLabel('Actual credit reference').fill('FICT-GCASH-7');
  await owner.getByLabel('Original Pool receipt number').fill('FICT-POOL-7');
  await owner.getByLabel('Verified paid adults').fill('3');
  await owner.getByLabel('Verified paid children').fill('0');
  await owner.getByLabel('Actual first entry (Manila)').fill(day+'T10:00');
  await owner.getByLabel('Original Pool receipt photo').setInputFiles({name:'fictional.png',mimeType:'image/png',buffer:Buffer.from('fictional')});
  await owner.getByLabel('Review reason').fill('Fictional receipt and credit independently checked');
  await owner.getByRole('button',{name:'Save review'}).click();
  await expect(page.getByText('Credit confirmed; accounting posting is still pending.')).toBeVisible();
  expect(writes[1]).toMatchObject({pool_verified_adults:3,pool_verified_children:0,pool_original_receipt_no:'FICT-POOL-7',pool_first_entry_at:day+'T10:00:00+08:00',pool_receipt_photo_mime:'image/png'});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
});
